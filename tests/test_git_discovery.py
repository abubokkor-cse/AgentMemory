import json
import sqlite3
import subprocess
from contextlib import closing
from threading import Event

import pytest
from typer.testing import CliRunner

from agentmemory.cli import app
from agentmemory.dashboard.data import Dashboard
from agentmemory.git_intelligence.reader import ScanError
from agentmemory.git_intelligence.service import clear, report, review, scan, status
from agentmemory.project import resolve_git_project
from agentmemory.storage import purge_decision


def git(root, *args):
    return (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Example",
                "-c",
                "user.email=user@example.org",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.autocrlf=false",
                *args,
            ]
        )
        .decode()
        .strip()
    )


def commit(root, message):
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "demo app"
    root.mkdir()
    git(root, "init", "-q")
    return Dashboard(root, resolve_git_project(root), tmp_path / "demo.db")


def seed(project):
    root = project.directory
    (root / "cache.py").write_text("import sqlite3\n")
    (root / "test_cache.py").write_text("import cache\n")
    manifest = root / "pyproject.toml"
    manifest.write_text('[project.scripts]\napp="cache:main"\n')
    commit(root, "feat: SQLite")
    manifest.write_text(manifest.read_text() + '[project]\ndependencies=["redis>=5"]\n')
    added = commit(root, "feat: add Redis")
    git(root, "revert", "--no-edit", added)
    return added


def test_script_aliases_in_manifest_and_summary(project, monkeypatch):
    from agentmemory.git_intelligence import snapshots
    from agentmemory.git_intelligence.summary import summary

    root = project.directory
    secret = "ghp_" + "A" * 32
    (root / "pyproject.toml").write_text(
        '[project.scripts]\napp="demo.cli:main"\napp-dev="demo.cli:main"\n'
        'other="demo:App.run"\ninvalid=42\n"bad name"="demo.cli:main"\n'
        'shell="echo hello"\nmissing="demo:"\n'
        f'{secret}="demo.cli:main"\nprivate="demo:{secret}"\n'
    )
    (root / "demo.py").write_text('raise RuntimeError("must never import")\n')
    commit(root, "Add command aliases")
    with monkeypatch.context() as legacy:
        legacy.setattr(snapshots, "FORMAT", 8)
        scan(project)
    assert status(project)["state"] == "stale"
    scan(project)
    row = report(project, kind="manifest")["items"][0]
    assert row["commands"] == {"app": "demo.cli:main", "app-dev": "demo.cli:main", "other": "demo:App.run"}
    assert row["entries"].count("demo.cli:main") == 1
    assert secret not in json.dumps(row)
    assert secret.encode() not in project.database.read_bytes()
    payload = summary(project, kind="manifest", budget=8192)
    assert payload["items"][0]["commands"] == row["commands"]


def test_script_map_preserves_manifest_when_malformed_or_truncated():
    from agentmemory.git_intelligence.source import analyze

    base = b'[project]\ndependencies=["redis"]\n'
    malformed = analyze("pyproject.toml", base + b'scripts="wrong"\n')
    assert malformed["dependencies"] == ["redis"] and not malformed.get("commands")
    aliases = [f'cmd{i:04}="demo:main"\n' for i in range(1000)]

    def parse(lines):
        return analyze("pyproject.toml", base + b"[project.scripts]\n" + "".join(lines).encode())

    result = parse(aliases)
    assert result["dependencies"] == ["redis"] and result["entries"] == ["demo:main"]
    assert 0 < result["omitted_commands"] == len(aliases) - len(result["commands"])
    assert result["commands"] == parse(reversed(aliases))["commands"]


def test_js_dependency_groups_move_workspace_and_privacy(project, monkeypatch):
    from agentmemory.git_intelligence import snapshots

    root = project.directory
    private_url = "git+https://internal.example.test/team/private-lib.git"
    tarball_url = "https://artifacts.internal.example.test/helper-1.0.0.tgz"
    raw_script = "echo NEVER_STORE_RAW_SCRIPT_COMMAND"

    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "demo-root",
                "private": True,
                "workspaces": ["packages/*"],
                "scripts": {"build": raw_script},
                "dependencies": {"react": "^19.0.0", "private-lib": private_url},
                "devDependencies": {"vitest": "^2.0.0"},
                "peerDependencies": {"react-dom": "^19.0.0"},
                "optionalDependencies": {"fsevents": "^2.3.0"},
            }
        )
        + "\n"
    )
    (root / "packages" / "web").mkdir(parents=True)
    (root / "packages" / "ui").mkdir(parents=True)
    (root / "packages" / "web" / "package.json").write_text(
        json.dumps(
            {
                "name": "@demo/web",
                "scripts": {"dev": raw_script},
                "dependencies": {"@demo/ui": "1.0.0", "helper-pkg": tarball_url},
                "devDependencies": {"eslint": "^9.0.0"},
            }
        )
        + "\n"
    )
    (root / "packages" / "ui" / "package.json").write_text(
        json.dumps(
            {
                "name": "@demo/ui",
                "peerDependencies": {"react": "^19.0.0"},
                "optionalDependencies": {"canvas": "^3.0.0"},
            }
        )
        + "\n"
    )
    commit(root, "feat: add npm workspace manifests")

    # Move vitest from devDependencies to dependencies without removing it.
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "demo-root",
                "private": True,
                "workspaces": ["packages/*"],
                "scripts": {"build": raw_script},
                "dependencies": {"react": "^19.0.0", "private-lib": private_url, "vitest": "^2.0.0"},
                "devDependencies": {},
                "peerDependencies": {"react-dom": "^19.0.0"},
                "optionalDependencies": {"fsevents": "^2.3.0"},
            }
        )
        + "\n"
    )
    commit(root, "chore: move vitest to runtime dependencies")

    # Verify legacy FORMAT=9 snapshot is flagged stale and refreshed.
    with monkeypatch.context() as legacy:
        legacy.setattr(snapshots, "FORMAT", 9)
        scan(project)
    assert status(project)["state"] == "stale"
    scan(project)

    manifests = {item["path"]: item for item in report(project, kind="manifest")["items"]}
    assert set(manifests) == {"package.json", "packages/web/package.json", "packages/ui/package.json"}

    root_manifest = manifests["package.json"]
    assert root_manifest["dependencies"] == ["fsevents", "private-lib", "react", "react-dom", "vitest"]
    assert root_manifest["dependency_groups"] == {
        "dependencies": ["private-lib", "react", "vitest"],
        "peerDependencies": ["react-dom"],
        "optionalDependencies": ["fsevents"],
    }

    web_manifest = manifests["packages/web/package.json"]
    assert web_manifest["dependency_groups"] == {
        "dependencies": ["@demo/ui", "helper-pkg"],
        "devDependencies": ["eslint"],
    }

    ui_manifest = manifests["packages/ui/package.json"]
    assert ui_manifest["dependency_groups"] == {
        "peerDependencies": ["react"],
        "optionalDependencies": ["canvas"],
    }

    # Verify private URL version specifiers are omitted in parsed dependency details.
    from agentmemory.git_intelligence.source import analyze

    parsed_root = analyze("package.json", (root / "package.json").read_bytes())
    assert parsed_root["dependency_details"]["private-lib"] == {"constraint": "", "group": "runtime"}
    assert parsed_root["dependency_details"]["react-dom"] == {"constraint": "^19.0.0", "group": "peer"}
    assert parsed_root["dependency_details"]["fsevents"] == {"constraint": "^2.3.0", "group": "optional"}
    parsed_web = analyze("packages/web/package.json", (root / "packages" / "web" / "package.json").read_bytes())
    assert parsed_web["dependency_details"]["helper-pkg"] == {"constraint": "", "group": "runtime"}

    # Group move must not be described as a removal.
    dep_findings = [
        item for item in report(project, kind="dependency")["items"] if item.get("dependency") == "vitest"
    ]
    assert any(
        item.get("action") == "group_changed"
        and item.get("old_group") == "dev"
        and item.get("new_group") == "runtime"
        and item.get("in_head_manifest") is True
        for item in dep_findings
    )
    assert not any(
        item.get("action") == "removed" or "Removed" in item.get("title", "")
        for item in dep_findings
    )

    # Private URLs and raw scripts must not appear in findings or SQLite storage.
    serialized = json.dumps(report(project)["items"])
    db_bytes = project.database.read_bytes()
    for forbidden in (private_url, tarball_url, raw_script):
        assert forbidden not in serialized
        assert forbidden.encode() not in db_bytes


def test_js_125_dependency_manifest_stays_under_max_fact_bytes(project):
    from agentmemory.git_intelligence.source import MAX_FACT_BYTES, analyze

    root = project.directory
    deps = {f"package-{i:03d}": "1.0.0" for i in range(125)}
    raw = (json.dumps({"name": "large-manifest", "dependencies": deps}) + "\n").encode()
    (root / "package.json").write_bytes(raw)
    commit(root, "feat: add 125-dependency manifest")

    parsed = analyze("package.json", raw)
    assert "limitation" not in parsed
    assert "dependency_groups" not in parsed
    assert len(json.dumps({k: v for k, v in parsed.items() if k != "sha256"})) <= MAX_FACT_BYTES
    assert len(parsed["dependencies"]) == 125

    scan(project)
    manifests = {item["path"]: item for item in report(project, kind="manifest")["items"]}
    assert manifests["package.json"]["dependency_groups"] == {"dependencies": sorted(deps)}


def test_js_multi_group_membership_and_strict_constraint_allowlist(project):
    from agentmemory.git_intelligence.dependency_history import analyze_dependency_history
    from agentmemory.git_intelligence.source import analyze

    root = project.directory
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "multi-group-demo",
                "dependencies": {
                    "react": "^19.0.0",
                    "rel-dot": "./packages/local",
                    "rel-parent": "../sibling-pkg",
                    "abs-path": "/opt/local/pkg",
                    "gh-short": "org/repo",
                    "file-ref": "file:../local-lib",
                    "ws-ref": "workspace:*",
                    "range-ok": ">=1.0.0 <2.0.0",
                    "or-range": "1.x || >=2.5.0",
                },
                "peerDependencies": {
                    "react": "^19.0.0",
                },
            }
        )
        + "\n"
    )
    commit(root, "feat: declare react in both dependencies and peerDependencies")

    # Verify strict constraint allowlist omits local paths and locators while preserving semver ranges.
    parsed = analyze("package.json", (root / "package.json").read_bytes())
    details = parsed["dependency_details"]
    for omitted in ("rel-dot", "rel-parent", "abs-path", "gh-short", "file-ref", "ws-ref"):
        assert details[omitted]["constraint"] == ""
    assert details["range-ok"]["constraint"] == ">=1.0.0 <2.0.0"
    assert details["or-range"]["constraint"] == "1.x || >=2.5.0"
    assert details["react"] == {"constraint": "^19.0.0", "group": "runtime", "groups": ["runtime", "peer"]}

    scan(project)
    manifests_before = {item["path"]: item for item in report(project, kind="manifest")["items"]}
    assert "react" in manifests_before["package.json"]["dependency_groups"]["dependencies"]
    assert "react" in manifests_before["package.json"]["dependency_groups"]["peerDependencies"]

    # Remove react from peerDependencies while keeping it in dependencies.
    (root / "package.json").write_text(
        json.dumps(
            {
                "name": "multi-group-demo",
                "dependencies": {
                    "react": "^19.0.0",
                    "range-ok": ">=1.0.0 <2.0.0",
                    "or-range": "1.x || >=2.5.0",
                },
                "peerDependencies": {},
            }
        )
        + "\n"
    )
    commit(root, "chore: drop react from peerDependencies")

    scan(project)
    manifests_after = {item["path"]: item for item in report(project, kind="manifest")["items"]}
    assert "react" in manifests_after["package.json"]["dependency_groups"]["dependencies"]
    assert "peerDependencies" not in manifests_after["package.json"]["dependency_groups"]

    react_findings = [
        item for item in report(project, kind="dependency")["items"] if item.get("dependency") == "react"
    ]
    assert any(
        item.get("action") == "group_changed"
        and item.get("old_group") == "runtime"
        and item.get("new_group") == "runtime"
        and item.get("old_groups") == ["runtime", "peer"]
        and item.get("new_groups") == ["runtime"]
        for item in react_findings
    )

    timeline = analyze_dependency_history(project, "react")
    assert any(
        item.get("event") == "group_changed"
        and item.get("old_group") == "runtime"
        and item.get("new_group") == "runtime"
        and item.get("old_groups") == ["runtime", "peer"]
        and item.get("new_groups") == ["runtime"]
        for item in timeline["items"]
    )


def test_lifecycle(project):
    assert status(project)["state"] == "empty"
    added = seed(project)
    assert not project.database.exists()
    assert scan(project)["commits"] == 3
    rows = report(project)["items"]
    assert any(x.get("target") == added for x in rows)
    assert len([x for x in rows if x["kind"] == "dependency"]) == 2
    assert scan(project)["cached"]
    item = next(x for x in rows if x["path"] == "cache.py" and x["freshness"] == "current")
    result = review(project, item["id"], "decision", "Cache", "Use SQLite")
    assert result["record"] == 1
    assert not report(project, file="unknown.py")["items"]
    (project.directory / "cache.py").write_text("import json")
    commit(project.directory, "fix: cache")
    assert status(project)["state"] == "stale"
    assert not report(project)["items"]
    scan(project)
    assert any(x["freshness"] == "needs_review" for x in report(project)["items"])
    clear(project)
    assert status(project)["state"] == "unscanned"
    assert project.read()["decisions"][0]["title"] == "Cache"


def test_cli_and_cancel(project, monkeypatch):
    seed(project)
    monkeypatch.chdir(project.directory)

    def run(*args):
        return CliRunner().invoke(app, ["git", *args, "--db", str(project.database), "--json"])

    assert json.loads(run("scan", "--dry-run").stdout)["limit"] == 200
    assert not project.database.exists()
    cancel = Event()
    cancel.set()
    with pytest.raises(ScanError):
        scan(project, cancel=cancel)
    assert run("scan").exit_code == 0
    for command in (["status"], ["overview"], ["explain", "--file", "cache.py"], ["refresh"]):
        assert run(*command).exit_code == 0
    assert len(json.loads(run("findings", "--kind", "dependency").stdout)["items"]) == 2
    assert run("explain", "--file", "../bad").exit_code != 0
    assert run("clear", "--yes").exit_code == 0


def test_reintroduction_links_and_purge(project):
    seed(project)
    root = project.directory
    scan(project)
    items = report(project)["items"]
    removed = next(x for x in items if x["title"] == "Removed redis")
    assert removed["in_head_manifest"] is False
    test = next(x for x in items if x["kind"] == "test")
    revert = next(x for x in items if x["kind"] == "revert")
    saved = review(project, removed["id"], "decision", "Use SQLite", "Approved for this version")
    review(project, test["id"], "link", record=saved["record"])
    review(project, revert["id"], "error", "Cache unavailable", "Revert tested in a fixture")
    git(root, "revert", "--no-edit", "HEAD")
    scan(project)
    row = next(x for x in report(project)["items"] if x["title"] == "Removed redis")
    assert row["in_head_manifest"] and row["freshness"] == "needs_review"
    assert "body" not in row["confirmed"]
    with closing(sqlite3.connect(project.database)) as db:
        identifier = db.execute("SELECT project_id FROM git_projects").fetchone()[0]
        purge_decision(db, project_id=identifier, decision_id=saved["record"])
        assert not db.execute("SELECT decision FROM git_review WHERE decision IS NOT NULL").fetchall()
    clear(project)
    assert len(project.read()["errors"]) == 1


def test_custom_scope_and_auto_refresh(project):
    from time import monotonic, sleep

    from agentmemory.dashboard.discovery import Discovery

    seed(project)
    root = project.directory
    (root / "web").mkdir()
    (root / "web/package.json").write_text(
        '{"engines":{"node":">=20"},"main":"index.js","workspaces":["apps/*"]}'
    )
    (root / "web/index.js").touch()
    commit(root, "feat: web")
    scan(project, prefix="web", auto=True, quick=True)
    row = report(project, kind="manifest")["items"][0]
    assert row["runtime"] == ">=20" and row["package"] == "web" and row["entries"] == ["index.js"]
    assert not report(project, file="cache.py")["items"]
    (root / "web/other.js").touch()
    commit(root, "fix: web")
    discovery = Discovery(project)
    end = monotonic() + 25
    while discovery.running and monotonic() < end:
        sleep(0.1)
    assert status(project)["head"] == git(root, "rev-parse", "HEAD")
    assert not report(project, kind="file")["items"]
