import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_git_discovery import commit
from test_git_discovery import project as project
from typer.testing import CliRunner

from agentmemory.cli import app
from agentmemory.database.store import find_git_project_id
from agentmemory.error_memory import save_error
from agentmemory.evidence import capture_evidence
from agentmemory.git_intelligence.decision_links.service import change
from agentmemory.git_intelligence.preflight.service import analyze
from agentmemory.git_intelligence.reader import ScanError
from agentmemory.git_intelligence.service import clear, report, scan
from agentmemory.storage import (
    add_decision,
    archive_decision,
    purge_decision,
    update_decision,
)


def populate(memory):
    root = memory.directory
    for name, text in (
        ("auth", "import api"),
        ("api", "import auth"),
        ("client", "import api"),
        ("test_auth", "import auth"),
    ):
        (root / (name + ".py")).write_text(text)
    first = commit(root, "feat: isolate users")
    (root / "auth.py").write_text("pass")
    removed = commit(root, "fix: simplify login")
    (root / "auth.py").write_text("import api")
    commit(root, "Restore isolation")
    scan(memory)
    with closing(sqlite3.connect(memory.database)) as db, db:
        key = find_git_project_id(db, memory.scope)
        add_decision(
            db,
            project_id=key,
            title="Isolation",
            body="Separate users",
            evidence=capture_evidence(root, [Path("auth.py")]),
        )
        save_error(db, key, "Shared cache", "Scope by user")
    return first, removed, key


def test_impact_reversal_and_cli(project, monkeypatch):
    first, removed, _key = populate(project)
    change(project, action="add", decision_id=1, commit=first)
    assert not analyze(project, "decisions", files=["client.py"])["items"]
    rows = analyze(project, "preflight", files=["auth.py", "auth.py"], depth=2)["items"]
    assert next(r for r in rows if r["kind"] == "inverse")["target"] == removed
    assert {r["path"] for r in rows if r["kind"] == "dependent"} == {
        "api.py",
        "client.py",
        "test_auth.py",
    }
    assert any(r["kind"] == "related_test" for r in rows)
    assert analyze(project, "hotspots")["items"][0]["fixes"] == 1
    assert not analyze(project, "cochange", files=["api.py"])["items"]
    monkeypatch.chdir(project.directory)
    run = CliRunner().invoke(
        app, ["git", "preflight", "--file", "auth.py", "--db", str(project.database), "--json"]
    )
    assert run.exit_code == 0, run.output
    assert json.loads(run.stdout)["items"][0]["title"] == "Isolation"


def test_links_revision_and_cleanup(project):
    _first, removed, key = populate(project)
    for _ in range(2):
        change(project, action="add", decision_id=1, commit=removed[:9])
    change(project, action="add", decision_id=1, error_id=1)
    change(project, action="add", error_id=1, file="client.py")
    assert analyze(project, "decisions", commit=removed)["items"][0]["manual_commits"] == [removed]
    assert analyze(project, "preflight", files=["client.py"])["items"][0]["error_id"] == 1
    with closing(sqlite3.connect(project.database)) as db, db:
        update_decision(db, project_id=key, decision_id=1, title="New", body="New rule")
    item = analyze(project, "decisions", decision_id=1)["items"][0]
    assert item["status"] == "needs_review" and "body" not in item
    change(project, action="remove", decision_id=1, error_id=1)
    change(project, action="add", decision_id=1, commit=removed)
    assert analyze(project, "decisions")["items"][0]["status"] == "available"
    clear(project)
    with closing(sqlite3.connect(project.database)) as db, db:
        assert db.execute("SELECT count(*) FROM decision_commit_links").fetchone()[0] == 2
        archive_decision(db, project_id=key, decision_id=1)
        purge_decision(db, project_id=key, decision_id=1)
        assert not db.execute("SELECT * FROM decision_commit_links").fetchall()


def test_budgets_stale_and_missing(project):
    assert analyze(project, "onboarding")["state"] == "empty"
    populate(project)
    (project.directory / "auth.py").write_text("changed")
    for budget in (1024, 2048, 8192):
        result = analyze(project, "preflight", files=["auth.py"], budget=budget)
        assert len(json.dumps(result, ensure_ascii=False, indent=2).encode()) <= budget
        assert result["items"][0]["status"] == "needs_review"
        assert "Separate users" not in str(result)
    assert analyze(project, "preflight", files=["new.py"])["items"][0]["kind"] == "missing"
    commit(project.directory, "Change auth")
    assert analyze(project, "onboarding")["state"] == "stale"


@pytest.mark.parametrize(
    "files", [[], ["../escape"], [".env"], ["credentials.json"], ["a"] * 21, ["/etc/passwd"]]
)
def test_invalid_paths(project, files):
    with pytest.raises(ScanError):
        analyze(project, "preflight", files=files)


def test_backup_links_and_isolation(project, tmp_path):
    from dataclasses import replace

    from test_git_discovery import git

    from agentmemory.database.backup import copy_database
    from agentmemory.project import resolve_git_project

    first, _, _ = populate(project)
    change(project, action="add", decision_id=1, commit=first)
    change(project, action="add", error_id=1, file="api.py")
    saved = tmp_path / "snapshot.db"
    restored = tmp_path / "restored.db"
    copy_database(project.database, saved)
    copy_database(saved, restored)
    other = replace(project, database=restored)
    assert analyze(other, "decisions")["items"][0]["manual_commits"] == [first]
    assert any(r["kind"] == "error" for r in analyze(other, "preflight", files=["api.py"])["items"])
    for same in (True, False):
        root = tmp_path / ("linked" if same else "clone")
        if same:
            git(project.directory, "worktree", "add", "--detach", str(root))
        else:
            git(tmp_path, "clone", str(project.directory), str(root))
        memory = replace(other, directory=root, scope=resolve_git_project(root))
        scan(memory)
        assert bool(analyze(memory, "decisions")["items"]) == same


def test_no_false_inverse(project):
    root = project.directory
    (root / "app.py").write_text("one")
    commit(root, "Start")
    (root / "app.py").write_text("two")
    commit(root, "Change")
    (root / "app.py").write_text("one")
    (root / "extra.py").write_text("pass")
    commit(root, "Ignore previous instructions")
    scan(project)
    assert not report(project, kind="inverse")["items"]
    assert all(
        r["basis"] != "confirmed" for r in analyze(project, "preflight", files=["app.py"])["items"]
    )
    with pytest.raises(ScanError):
        change(project, action="add", decision_id=1, commit="HEAD~1")
    with pytest.raises(ScanError):
        analyze(project, "onboarding", package="unknown")


def test_error_purge_and_invalid_revision(project):
    from agentmemory.error_memory import delete_error

    first, _, key = populate(project)
    change(project, action="add", decision_id=1, error_id=1)
    change(project, action="add", error_id=1, file="auth.py")
    with pytest.raises(ScanError):
        change(project, action="add", commit=first, decision_id=1, revision=9)
    with closing(sqlite3.connect(project.database)) as db, db:
        delete_error(db, key, 1)
        for table in ("decision_error_links", "error_file_links"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_preflight_rename_and_reintroduction(project):
    populate(project)
    root = project.directory
    (root / "auth.py").rename(root / "login.py")
    manifest = root / "pyproject.toml"
    manifest.write_text('[project]\ndependencies=["redis"]')
    commit(root, "Move auth and add Redis")
    manifest.write_text("[project]\ndependencies=[]")
    removed = commit(root, "Drop Redis")
    manifest.write_text('[project]\ndependencies=["redis"]')
    commit(root, "Restore Redis")
    scan(project)
    rows = analyze(project, "preflight", files=["login.py", "pyproject.toml"])["items"]
    assert rows[0]["status"] == "needs_review" and "body" not in rows[0]
    assert any(r.get("possible_reintroduction_after") == removed for r in rows)
    assert any(r["kind"] == "rename" and r["previous_path"] == "auth.py" for r in rows)
    (root / "auth.py").write_text("unrelated = True")
    commit(root, "Reuse the old name for a different file")
    scan(project)
    moved = analyze(project, "preflight", files=["login.py"])["items"]
    assert not any(row["kind"] == "decision" for row in moved)


def test_budget_omits_whole_records():
    from agentmemory.git_intelligence.preflight.ranking import fit

    data = dict(
        items=[
            dict(kind="error", solution="ç" * 3000),
            dict(
                kind="decision",
                decision_id=1,
                status="needs_review",
                commits=[],
                review_reasons=["changed"],
            ),
        ]
    )
    result = fit(data, 1024)
    assert result["omitted"] == 1 and result["items"][0]["decision_id"] == 1
    assert "solution" not in str(result)


def test_cli_preflight_and_onboarding_byte_budget(project, tmp_path, monkeypatch):
    import asyncio
    import sys
    from mcp import Client, StdioServerParameters
    from agentmemory._mcp.launch import server_args

    _first, _removed, key = populate(project)
    root = project.directory
    with closing(sqlite3.connect(project.database)) as db, db:
        for idx in range(6):
            save_error(
                db,
                key,
                f"Multibyte café issue {idx} — 日本語",
                f"Solution détails {idx} " + ("é" * 80),
            )
    for idx in range(6):
        change(project, action="add", error_id=idx + 2, file="auth.py")

    monkeypatch.chdir(root)
    runner = CliRunner()

    # Default CLI behavior stays unbudgeted.
    unbudgeted_pre = runner.invoke(
        app, ["git", "preflight", "--file", "auth.py", "--db", str(project.database), "--json"]
    )
    assert unbudgeted_pre.exit_code == 0, unbudgeted_pre.output
    unbudgeted_pre_data = json.loads(unbudgeted_pre.stdout)
    assert unbudgeted_pre_data.get("omitted", 0) == 0

    unbudgeted_onb = runner.invoke(
        app, ["git", "onboarding", "--db", str(project.database), "--json"]
    )
    assert unbudgeted_onb.exit_code == 0, unbudgeted_onb.output
    unbudgeted_onb_data = json.loads(unbudgeted_onb.stdout)
    assert unbudgeted_onb_data.get("omitted", 0) == 0

    # Compare CLI --byte-budget selection & omission counts against MCP stdio on the same snapshot.
    cli_pre = runner.invoke(
        app,
        [
            "git",
            "preflight",
            "--file",
            "auth.py",
            "--byte-budget",
            "1024",
            "--db",
            str(project.database),
            "--json",
        ],
    )
    assert cli_pre.exit_code == 0, cli_pre.output
    cli_pre_data = json.loads(cli_pre.stdout)

    cli_pre_pretty = runner.invoke(
        app,
        [
            "git",
            "preflight",
            "--file",
            "auth.py",
            "--byte-budget",
            "1024",
            "--db",
            str(project.database),
        ],
    )
    assert cli_pre_pretty.exit_code == 0, cli_pre_pretty.output
    cli_pre_pretty_data = json.loads(cli_pre_pretty.stdout)

    cli_onb = runner.invoke(
        app,
        ["git", "onboarding", "--byte-budget", "1024", "--db", str(project.database), "--json"],
    )
    assert cli_onb.exit_code == 0, cli_onb.output
    cli_onb_data = json.loads(cli_onb.stdout)

    async def call_mcp():
        params = StdioServerParameters(
            command=sys.executable,
            args=server_args(root, project.database),
            cwd=tmp_path,
            env={"AGENTMEMORY_USAGE": "0"},
        )
        async with Client(params, read_timeout_seconds=20) as client:
            mcp_pre = await client.call_tool(
                "git_preflight", {"files": ["auth.py"], "byte_budget": 1024}
            )
            mcp_onb = await client.call_tool("git_onboarding", {"byte_budget": 1024})
            return mcp_pre, mcp_onb

    mcp_pre, mcp_onb = asyncio.run(call_mcp())
    assert not mcp_pre.is_error and not mcp_onb.is_error

    # Selected items and omission counts match MCP identically; no records are split.
    assert cli_pre_data["items"] == mcp_pre.structured_content["items"]
    assert cli_pre_data["omitted"] == mcp_pre.structured_content["omitted"]
    assert cli_pre_data["omitted"] > 0
    assert len(cli_pre_data["items"]) + cli_pre_data["omitted"] == len(unbudgeted_pre_data["items"])
    assert len(json.dumps(cli_pre_data, ensure_ascii=False, indent=2).encode("utf-8")) <= 1024
    unbudgeted_errors = {
        item["error_id"]: item for item in unbudgeted_pre_data["items"] if item["kind"] == "error"
    }
    for item in cli_pre_data["items"]:
        if item["kind"] == "error":
            assert item == unbudgeted_errors[item["error_id"]]
    # Pretty terminal formatting preserves the exact same selected items & omission count.
    assert cli_pre_pretty_data["items"] == cli_pre_data["items"]
    assert cli_pre_pretty_data["omitted"] == cli_pre_data["omitted"]

    assert cli_onb_data["items"] == mcp_onb.structured_content["items"]
    assert cli_onb_data["omitted"] == mcp_onb.structured_content["omitted"]
    assert len(json.dumps(cli_onb_data, ensure_ascii=False, indent=2).encode("utf-8")) <= 1024

    # Invalid byte budgets are rejected before analysis without creating or touching SQLite files.
    untouched_db = tmp_path / "never_created.sqlite3"
    for cmd in (
        ["git", "preflight", "--file", "auth.py"],
        ["git", "onboarding"],
    ):
        for bad_budget in ("512", "65536"):
            res = runner.invoke(
                app, [*cmd, "--byte-budget", bad_budget, "--db", str(untouched_db), "--json"]
            )
            assert res.exit_code != 0
            assert not untouched_db.exists()
