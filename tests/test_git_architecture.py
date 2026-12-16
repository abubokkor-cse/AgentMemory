import asyncio
import json
import os
import subprocess
import sys

from mcp import Client, StdioServerParameters
import pytest
from test_git_discovery import commit, git
from test_git_discovery import project as project
from typer.testing import CliRunner

from agentmemory._mcp.launch import server_args
from agentmemory.cli import app
from agentmemory.dashboard.data import Dashboard
from agentmemory.git_intelligence.architecture.graph import MAX_CYCLE_VISITS, _latest_commits, find_cycles
from agentmemory.git_intelligence.architecture.service import analyze
from agentmemory.git_intelligence.reader import ScanError
from agentmemory.git_intelligence.service import report as raw_report, scan
from agentmemory.project import resolve_git_project


def put(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def commit_at(root, message, timestamp):
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = f"@{timestamp} +0000"
    env["GIT_COMMITTER_DATE"] = f"@{timestamp} +0000"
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
            "add",
            "-A",
        ],
        env=env,
    )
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
            "commit",
            "-qm",
            message,
        ],
        env=env,
    )
    return git(root, "rev-parse", "HEAD")


def by_kind(report, kind):
    return [row for row in report["items"] if row["kind"] == kind]


def test_single_package_layers_entry_points_isolated_and_cli(project, monkeypatch):
    root = project.directory
    put(
        root,
        "pyproject.toml",
        '[project]\nname="demo"\ndependencies=["redis"]\n[project.scripts]\ndemo="cli:main"\n',
    )
    put(root, "cli.py", "import service\nimport json\nimport redis\n")
    put(root, "service.py", "import store\n")
    put(root, "store.py", "VALUE = 1\n")
    # Directory name intentionally resembles an architecture layer to verify names are never trusted.
    put(root, "services/orphan.py", "x = 42\n")
    put(root, "tests/test_service.py", "import service\n")
    oid = commit(root, "feat: add layered demo")
    scan(project)

    report = analyze(project)
    assert report["state"] == "current"
    assert report["summary"]["level"] == "module"
    assert report["summary"]["packages"] == 1
    assert report["summary"]["modules"] == 4
    assert report["summary"]["isolated_modules"] == 1
    assert report["summary"]["has_cycles"] is False
    assert report["summary"]["cycles"] == 0
    assert report["summary"]["cycles_incomplete"] is False

    modules = {m["path"]: m for m in by_kind(report, "module")}
    assert set(modules) == {"cli.py", "service.py", "store.py", "services/orphan.py"}
    assert modules["cli.py"]["layer"] == "entry"
    assert modules["service.py"]["layer"] == "intermediate"
    assert modules["store.py"]["layer"] == "foundation"
    assert modules["services/orphan.py"]["isolated"] is True
    assert modules["services/orphan.py"]["layer"] == "unclassified"
    assert all(m["layer_basis"] == "inferred" and m["commit"] == oid for m in modules.values())

    edges = {(e["source"], e["target"]) for e in by_kind(report, "module_edge")}
    assert edges == {("cli.py", "service.py"), ("service.py", "store.py")}

    entries = by_kind(report, "entry_point")
    assert any(
        e["path"] == "cli.py" and e["via"] == "manifest" and e["basis"] == "observed" and e["target"] == "cli:main"
        for e in entries
    )
    assert not by_kind(report, "unresolved")

    monkeypatch.chdir(root)
    cli = CliRunner().invoke(app, ["git", "architecture", "--db", str(project.database), "--json"])
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli.stdout) == report


def test_multi_package_js_ts_and_python_with_package_drilldown(project, monkeypatch):
    root = project.directory
    put(root, "package.json", '{"name":"web-root","workspaces":["apps/*","libs/*"]}')
    put(
        root,
        "apps/web/package.json",
        '{"name":"web","main":"src/index.ts","dependencies":{"@org/ui":"workspace:*"}}',
    )
    put(root, "apps/web/src/index.ts", "export const app = 1;\n")
    put(root, "libs/ui/package.json", '{"name":"@org/ui","main":"src/button.js"}')
    put(root, "libs/ui/src/button.js", "export const button = 2;\n")
    put(
        root,
        "pyproject.toml",
        '[project]\nname="py-root"\ndependencies=["core-lib"]\n'
        '[tool.uv.workspace]\nmembers=["py/*"]\n'
        '[tool.uv.sources]\ncore-lib={workspace=true}\n',
    )
    put(root, "py/core/pyproject.toml", '[project]\nname="core-lib"\n')
    put(root, "py/core/runner.py", "import helper\n")
    put(root, "py/core/helper.py", "OK = True\n")
    commit(root, "feat: add mixed workspace")
    scan(project)

    full = analyze(project)
    assert full["summary"]["packages"] == 4
    pkg_edges = {(e["source"], e["target"]): e for e in by_kind(full, "package_edge")}
    assert ("apps/web", "libs/ui") in pkg_edges
    assert pkg_edges[("apps/web", "libs/ui")]["basis"] == "observed"
    assert (".", "py/core") in pkg_edges
    assert any("JavaScript/TypeScript" in note for note in full.get("notes", []))

    # Large-graph progressive zoom starts at package level and drills into a package.
    zoomed = analyze(project, module_limit=2)
    assert zoomed["summary"]["level"] == "package"
    assert not by_kind(zoomed, "module")
    assert not by_kind(zoomed, "module_edge")
    assert by_kind(zoomed, "package") and by_kind(zoomed, "package_edge")

    drilled = analyze(project, package="py/core", module_limit=2)
    assert drilled["summary"]["level"] == "module"
    assert drilled["scope"]["package"] == "py/core"
    assert {m["path"] for m in by_kind(drilled, "module")} == {"py/core/runner.py", "py/core/helper.py"}
    assert {(e["source"], e["target"]) for e in by_kind(drilled, "module_edge")} == {
        ("py/core/runner.py", "py/core/helper.py")
    }

    monkeypatch.chdir(root)
    cli = CliRunner().invoke(
        app, ["git", "architecture", "--package", "apps/web", "--db", str(project.database), "--json"]
    )
    assert cli.exit_code == 0, cli.output
    web = json.loads(cli.stdout)
    assert web["scope"]["package"] == "apps/web"
    assert web["summary"]["packages"] == 1
    assert web["summary"]["modules"] == 1
    assert [p["package"] for p in by_kind(web, "package")] == ["apps/web"]
    assert by_kind(web, "package")[0]["selected"] is True
    ctx = by_kind(web, "package_context")
    assert len(ctx) == 1 and ctx[0]["package"] == "libs/ui" and ctx[0]["context"] is True
    assert any(e["source"] == "apps/web" and e["target"] == "libs/ui" for e in by_kind(web, "package_edge"))
    assert any(e["path"] == "apps/web/src/index.ts" and e["via"] == "manifest" for e in by_kind(web, "entry_point"))
    assert by_kind(web, "module")[0]["layer"] == "unclassified"


def test_cycles_same_named_modules_and_missing_imports(project):
    root = project.directory
    put(root, "package.json", '{"name":"ws","workspaces":["pkg/*"]}')
    put(root, "pkg/a/package.json", '{"name":"pkg-a","dependencies":{"pkg-b":"workspace:*"}}')
    put(root, "pkg/b/package.json", '{"name":"pkg-b","dependencies":{"pkg-a":"workspace:*"}}')
    put(root, "a.py", "import b\nimport missing_lib\n")
    put(root, "b.py", "import a\n")
    put(root, "alpha/utils.py", "X = 1\n")
    put(root, "beta/utils.py", "Y = 2\n")
    put(root, "ambiguous.py", "import utils\n")
    put(root, "qualified.py", "import alpha.utils\n")
    commit(root, "feat: add cycle, duplicate stems and missing import")
    scan(project)

    report = analyze(project)
    assert report["summary"]["has_cycles"] is True
    assert report["summary"]["cyclic_components"] == 2
    assert report["summary"]["cyclic_nodes"] == 4
    cycles = by_kind(report, "cycle")
    pkg_cycle = next(c for c in cycles if c["scope"] == "package")
    mod_cycle = next(c for c in cycles if c["scope"] == "module")
    assert pkg_cycle["nodes"] == ["pkg/a", "pkg/b", "pkg/a"]
    assert pkg_cycle["basis"] == "observed"
    assert mod_cycle["nodes"] == ["a.py", "b.py", "a.py"]
    assert mod_cycle["basis"] == "inferred"
    assert len(mod_cycle["edges"]) == 2

    modules = {m["path"]: m for m in by_kind(report, "module")}
    assert modules["a.py"]["in_cycle"] is True and modules["a.py"]["layer"] == "unclassified"
    assert modules["b.py"]["in_cycle"] is True and modules["b.py"]["layer"] == "unclassified"

    mod_edges = {(e["source"], e["target"]): e for e in by_kind(report, "module_edge")}
    assert ("qualified.py", "alpha/utils.py") in mod_edges
    assert mod_edges[("qualified.py", "alpha/utils.py")]["via"] == "qualified_import"
    assert not any(src == "ambiguous.py" for src, _ in mod_edges)

    unresolved = by_kind(report, "unresolved")
    ambiguous = next(u for u in unresolved if u["path"] == "ambiguous.py" and u["target"] == "utils")
    assert ambiguous["candidates"] == ["alpha/utils.py", "beta/utils.py"]
    missing = next(u for u in unresolved if u["path"] == "a.py" and u["target"] == "missing_lib")
    assert missing["scope"] == "module" and missing["basis"] == "inferred"


def test_full_dotted_import_validation_prevents_false_edges_and_cycles(project):
    root = project.directory
    put(root, "pyproject.toml", '[project]\nname="app"\ndependencies=["thirdparty"]\n')
    put(root, "local/utils.py", "import app\n")
    put(root, "app.py", "import thirdparty.utils\n")
    put(root, "consumer.py", "import local.utils\n")
    put(root, "missing_user.py", "import unknownpkg.utils\n")
    commit(root, "feat: dotted import validation fixture")
    scan(project)

    # Confirm the saved scan itself still contains source.py's stem-only import candidate.
    raw_imports = raw_report(project, kind="import")["items"]
    assert any(r["path"] == "app.py" and r["other"] == "local/utils.py" and r["module"] == "thirdparty.utils" for r in raw_imports)

    report = analyze(project)
    edges = {(e["source"], e["target"]) for e in by_kind(report, "module_edge")}
    assert ("consumer.py", "local/utils.py") in edges
    assert ("local/utils.py", "app.py") in edges
    assert ("app.py", "local/utils.py") not in edges
    assert ("missing_user.py", "local/utils.py") not in edges
    assert report["summary"]["has_cycles"] is False
    assert not by_kind(report, "cycle")

    unresolved = by_kind(report, "unresolved")
    assert not any(u["path"] == "app.py" and u["target"] == "thirdparty.utils" for u in unresolved)
    assert any(u["path"] == "missing_user.py" and u["target"] == "unknownpkg.utils" for u in unresolved)


def test_cycle_presence_on_13_node_ring_and_13_layer_branching_graph(project):
    # 1. Real 13-node ring exceeding default MAX_CYCLE_LENGTH=12 must still report cycle presence.
    root = project.directory
    for idx in range(13):
        nxt = (idx + 1) % 13
        put(root, f"ring_{idx:02d}.py", f"import ring_{nxt:02d}\n")
    commit(root, "feat: 13-node cycle ring")
    scan(project)

    ring_report = analyze(project)
    summary = ring_report["summary"]
    assert summary["has_cycles"] is True
    assert summary["cyclic_components"] == 1
    assert summary["cyclic_nodes"] == 13
    assert summary["cycle_examples"] == 0
    assert summary["cycles_incomplete"] is True
    assert "length_limit" in summary["cycle_truncation_reasons"]
    assert all(m["in_cycle"] is True and m["layer"] == "unclassified" for m in by_kind(ring_report, "module"))

    # 2. 13-layer branching graph (2^13 paths inside one 26-node SCC) must stay bounded by DFS visit cap.
    nodes = [f"L{layer:02d}_{branch}" for layer in range(13) for branch in (0, 1)]
    edges = []
    for layer in range(13):
        nxt_layer = (layer + 1) % 13
        for b1 in (0, 1):
            for b2 in (0, 1):
                edges.append({"source": f"L{layer:02d}_{b1}", "target": f"L{nxt_layer:02d}_{b2}"})

    first = find_cycles(nodes, edges)
    second = find_cycles(nodes, edges)
    assert first == second
    assert first["has_cycles"] is True
    assert first["cyclic_components"] == 1
    assert len(first["cyclic_nodes"]) == 26
    assert first["incomplete"] is True
    assert first["visits"] <= MAX_CYCLE_VISITS
    assert "visit_limit" in first["reasons"] or "length_limit" in first["reasons"]

    # Also verify visit_limit directly on a 6-layer branching SCC (length 6 < 12) with bounded visits.
    short_nodes = [f"S{layer}_{branch}" for layer in range(6) for branch in (0, 1)]
    short_edges = [
        {"source": f"S{layer}_{b1}", "target": f"S{(layer + 1) % 6}_{b2}"}
        for layer in range(6)
        for b1 in (0, 1)
        for b2 in (0, 1)
    ]
    bounded = find_cycles(short_nodes, short_edges, max_cycles=200, max_length=12, max_visits=60)
    assert bounded["has_cycles"] is True
    assert bounded["cyclic_components"] == 1
    assert len(bounded["cyclic_nodes"]) == 12
    assert bounded["visits"] == 60
    assert bounded["incomplete"] is True
    assert "visit_limit" in bounded["reasons"]


def test_latest_commits_uses_topo_order_for_same_second_and_reversed_clocks(project):
    # Unit check: rowid/topo order wins over larger SHA, later timestamp, and derived events.
    rows = [
        {"freshness": "historical", "kind": "inverse", "path": "a.py", "commit": "a" * 40, "date": 9999},
        {"freshness": "historical", "kind": "dependency", "path": "pyproject.toml", "commit": "d" * 40, "date": 9999},
        {"freshness": "historical", "kind": "change", "action": "M", "path": "a.py", "commit": "0" * 40, "date": 100},
        {"freshness": "historical", "kind": "change", "action": "A", "path": "a.py", "commit": "f" * 40, "date": 999},
    ]
    assert _latest_commits(rows) == {"a.py": "0" * 40}

    # Integration check on a real Git repo with same-second AND reversed-clock commits.
    root = project.directory
    put(root, "pyproject.toml", '[project]\nname="clocktest"\ndependencies=[]\n')
    put(root, "b.py", "VAL = 1\n")
    put(root, "a.py", "VAL = 0\n")
    commit_at(root, "feat: seed", 1700000100)

    # Same second as seed commit.
    put(root, "b.py", "VAL = 2\n")
    put(root, "a.py", "import b\nVAL = 1\n")
    same_second_sha = commit_at(root, "feat: same second edit", 1700000100)

    # Reversed clock (earlier timestamp than both parent commits!).
    put(root, "a.py", "import b\nVAL = 2\n")
    reversed_clock_sha = commit_at(root, "fix: reversed clock edit", 1700000050)

    scan(project)
    report = analyze(project)
    modules = {m["path"]: m for m in by_kind(report, "module")}
    assert modules["a.py"]["commit"] == reversed_clock_sha
    assert modules["b.py"]["commit"] == same_second_sha

    edge = next(e for e in by_kind(report, "module_edge") if e["source"] == "a.py" and e["target"] == "b.py")
    assert edge["commit"] == reversed_clock_sha


def test_stale_missing_invalid_deterministic_and_readonly(project):
    root = project.directory
    # Empty repo before any commit — must not create SQLite database.
    empty = analyze(project)
    assert empty["state"] == "empty" and not empty["items"]
    assert not project.database.exists()

    put(root, "app.py", "import helper\n")
    put(root, "helper.py", "X = 1\n")
    commit(root, "feat: initial")

    # Unscanned repo — must not create SQLite database or run a scan.
    unscanned = analyze(project)
    assert unscanned["state"] == "unscanned" and not unscanned["items"]
    assert not project.database.exists()

    scan(project)

    def snapshot():
        return (
            project.database.read_bytes(),
            git(root, "rev-parse", "HEAD"),
            git(root, "ls-files", "--stage"),
            (root / ".git/config").read_bytes(),
        )

    before = snapshot()
    first = analyze(project)
    second = analyze(project)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert snapshot() == before

    with pytest.raises(ScanError):
        analyze(project, package="../escape")
    with pytest.raises(ScanError):
        analyze(project, package="missing-pkg")
    with pytest.raises(ScanError):
        analyze(project, budget=512)

    put(root, "helper.py", "X = 2\n")
    commit(root, "fix: bump helper")
    stale = analyze(project)
    assert stale["state"] == "stale" and not stale["items"]
    assert snapshot()[0] == before[0]


def test_independent_clone_and_mcp_1024_8192_budgets(project, tmp_path):
    root = project.directory
    # 3-node cycle with longer paths so full edges exceed 1024B while compact cycle fits intact.
    put(root, "services/billing/invoice.py", "import services.billing.ledger\nimport missing_dep\n")
    put(root, "services/billing/ledger.py", "import services.billing.audit\n")
    put(root, "services/billing/audit.py", "import services.billing.invoice\n")
    put(root, "entry_app.py", "import services.billing.invoice\n")
    for idx in range(6):
        put(root, f"mod_{idx}.py", f"VAL = {idx}\n")
    oid = commit(root, "feat: 3-node billing cycle fixture")
    scan(project)

    clone = tmp_path / "independent-clone"
    git(tmp_path, "clone", "-q", str(root), str(clone))
    cloned_memory = Dashboard(clone, resolve_git_project(clone), project.database)
    assert analyze(cloned_memory)["state"] == "unscanned"
    assert analyze(project)["state"] == "current"

    db_before = project.database.read_bytes()

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=server_args(root, project.database),
            cwd=tmp_path,
            env={"AGENTMEMORY_USAGE": "0"},
        )
        async with Client(params, read_timeout_seconds=20) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert "git_architecture" in tools
            assert tools["git_architecture"].annotations.read_only_hint is True

            # 1,024-byte budget: compact cycle must fit at items[0] with nodes, scope, commit and abbreviation flag.
            small = await client.call_tool("git_architecture", {"byte_budget": 1024})
            assert not small.is_error
            small_text = small.content[0].text
            assert len(small_text.encode("utf-8")) <= 1024
            small_payload = json.loads(small_text)
            assert small_payload == small.structured_content
            assert small_payload["items"] and small_payload["omitted"] > 0
            first_cycle = small_payload["items"][0]
            assert first_cycle["kind"] == "cycle"
            assert first_cycle["scope"] == "module"
            assert first_cycle["commit"] == oid
            assert first_cycle["nodes"] == [
                "services/billing/audit.py",
                "services/billing/invoice.py",
                "services/billing/ledger.py",
                "services/billing/audit.py",
            ]
            assert first_cycle["details_abbreviated"] is True
            assert first_cycle["edge_count"] == 3
            assert "edges" not in first_cycle
            assert small_payload.get("cycles_incomplete") or small_payload.get("summary", {}).get("cycles_incomplete")

            # 8,192-byte budget: full cycle with edges precedes unresolved, entry_point, layer, package, module_edge, module.
            full = await client.call_tool("git_architecture", {"byte_budget": 8192})
            assert not full.is_error
            full_text = full.content[0].text
            assert len(full_text.encode("utf-8")) <= 8192
            full_payload = json.loads(full_text)
            assert full_payload == full.structured_content
            kinds = [i["kind"] for i in full_payload["items"]]
            assert kinds[0] == "cycle"
            assert len(full_payload["items"][0]["edges"]) == 3
            assert not full_payload["items"][0].get("details_abbreviated")
            order = ["cycle", "unresolved", "entry_point", "layer", "package", "module_edge", "module"]
            seen_positions = [order.index(k) for k in kinds if k in order]
            assert seen_positions == sorted(seen_positions)
            assert "unresolved" in kinds and "entry_point" in kinds

            invalid = await client.call_tool("git_architecture", {"package": "../bad"})
            assert invalid.is_error

    asyncio.run(exercise())
    assert project.database.read_bytes() == db_before


def test_oversized_cycle_omitted_at_1024_without_false_negative(project, tmp_path):
    root = project.directory
    # 10-node cycle with deep realistic paths (>70 chars each, short segments <40 chars) so even
    # the abbreviated cycle cannot fit in 1,024 bytes.
    prefix = "packages/billing/domain/accounting/ledger/workflows/steps"
    for idx in range(10):
        nxt = (idx + 1) % 10
        put(root, f"{prefix}/stage_{idx:02d}/handler_{idx:02d}.py", f"import handler_{nxt:02d}\n")
    commit(root, "feat: oversized cycle")
    scan(project)
    unbudgeted = analyze(project)
    assert unbudgeted["summary"]["has_cycles"] is True
    assert unbudgeted["summary"]["cycle_examples"] == 1

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=server_args(root, project.database),
            cwd=tmp_path,
            env={"AGENTMEMORY_USAGE": "0"},
        )
        async with Client(params, read_timeout_seconds=20) as client:
            small = await client.call_tool("git_architecture", {"byte_budget": 1024})
            assert not small.is_error
            text = small.content[0].text
            assert len(text.encode("utf-8")) <= 1024
            payload = json.loads(text)
            assert not any(i["kind"] == "cycle" for i in payload["items"])
            assert payload["omitted"] > 0
            assert payload.get("has_cycles") is True
            assert payload.get("omitted_cycles", 0) >= 1
            assert payload.get("cycles_incomplete") is True
            assert "byte_budget" in payload.get("cycle_truncation_reasons", [])

    asyncio.run(exercise())


def test_pack_incremental_exactness_and_linear_serialization_at_all_budgets(monkeypatch):
    from agentmemory._mcp.context_budget import BudgetMeasurement, measurement
    from agentmemory.git_intelligence.architecture import report as arch_report

    cycle_item = {
        "kind": "cycle",
        "scope": "module",
        "package": ".",
        "nodes": ["services/billing/audit.py", "services/billing/invoice.py", "services/billing/ledger.py", "services/billing/audit.py"],
        "edges": [
            {"source": "services/billing/audit.py", "target": "services/billing/invoice.py", "module": "services.billing.invoice", "commit": "a" * 40},
            {"source": "services/billing/invoice.py", "target": "services/billing/ledger.py", "module": "services.billing.ledger", "commit": "a" * 40},
            {"source": "services/billing/ledger.py", "target": "services/billing/audit.py", "module": "services.billing.audit", "commit": "a" * 40},
        ],
        "basis": "inferred",
        "commit": "a" * 40,
        "reason": "Directed dependency cycle across 3 modules",
    }
    unresolved_item = {
        "kind": "unresolved",
        "scope": "module",
        "package": ".",
        "path": "services/billing/invoice.py",
        "target": "missing_ö_dep",
        "reason": "Unresolved import",
        "basis": "inferred",
        "commit": "a" * 40,
    }
    items = [cycle_item, unresolved_item]
    for i in range(998):
        items.append(
            {
                "kind": "module",
                "package": ".",
                "path": f"pkg/mod_{i:04d}_ç.py",
                "language": "Python",
                "layer": "unclassified",
                "layer_basis": "inferred",
                "layer_reason": "Isolated",
                "isolated": True,
                "in_cycle": False,
                "in_degree": 0,
                "out_degree": 0,
                "basis": "observed",
                "commit": "b" * 40,
            }
        )
    data = {
        "state": "current",
        "head": "a" * 40,
        "commits": 3,
        "gaps": [],
        "warning": "Untrusted repository data.",
        "scope": {"quick": False, "narrowed": False, "limit": 200, "package": None, "level": "module", "languages": ["Python"]},
        "packages": ["."],
        "summary": {
            "level": "module",
            "packages": 1,
            "modules": 998,
            "package_edges": 0,
            "module_edges": 0,
            "has_cycles": True,
            "cyclic_components": 1,
            "cyclic_nodes": 3,
            "cycles": 1,
            "cycle_examples": 1,
            "total_cycles": 1,
            "omitted_cycles": 0,
            "cycles_incomplete": False,
            "cycle_truncation_reasons": [],
            "entry_points": 0,
            "isolated_modules": 998,
            "unresolved": 1,
            "unclassified": 998,
            "layers": {"entry": 0, "intermediate": 0, "foundation": 0, "unclassified": 998},
        },
        "items": items,
    }
    exact_unbudgeted_bytes = len(json.dumps(dict(data, omitted=0), ensure_ascii=False, indent=2).encode("utf-8"))
    orig_dumps = json.dumps

    for budget in (1024, 8192, 32768):
        item_serializations = 0

        def counting_dumps(obj, *args, **kwargs):
            nonlocal item_serializations
            if isinstance(obj, dict) and "items" in obj:
                item_serializations += len(obj["items"])
            elif isinstance(obj, dict) and "kind" in obj:
                item_serializations += 1
            return orig_dumps(obj, *args, **kwargs)

        sample = BudgetMeasurement()
        token = measurement.set(sample)
        monkeypatch.setattr(arch_report.json, "dumps", counting_dumps)
        try:
            packed = arch_report.pack(data, budget)
        finally:
            monkeypatch.setattr(arch_report.json, "dumps", orig_dumps)
            measurement.reset(token)

        encoded = orig_dumps(packed, ensure_ascii=False, indent=2).encode("utf-8")
        assert len(encoded) <= budget
        assert sample.before_bytes == exact_unbudgeted_bytes
        assert packed["items"][0]["kind"] == "cycle"
        assert packed["omitted"] == len(items) - len(packed["items"])
        # Linear bound: each record is serialized at most once (plus at most a few compact-cycle checks).
        assert item_serializations <= len(items) + 5
        if budget == 1024:
            assert packed["items"][0].get("details_abbreviated") is True
            assert packed["items"][0]["nodes"] == cycle_item["nodes"]
        else:
            assert not packed["items"][0].get("details_abbreviated")
            assert packed["items"][0]["edges"] == cycle_item["edges"]
            assert packed["items"][1]["kind"] == "unresolved"
            assert len(packed["items"]) > 10


def test_cli_git_architecture_budget_option(project, tmp_path, monkeypatch):
    root = project.directory
    put(root, "pkg/a.py", "import pkg.b\n")
    put(root, "pkg/b.py", "import pkg.a\n")
    for idx in range(15):
        put(root, f"pkg/mod_{idx:02d}.py", f"VALUE = {idx}\n")
    commit(root, "feat: add cycle and modules for CLI budget test")
    scan(project)

    monkeypatch.chdir(root)
    runner = CliRunner()

    # Default (no --budget) remains unbudgeted with omitted == 0.
    unbudgeted = runner.invoke(
        app, ["git", "architecture", "--db", str(project.database), "--json"]
    )
    assert unbudgeted.exit_code == 0, unbudgeted.output
    unbudgeted_data = json.loads(unbudgeted.stdout)
    assert unbudgeted_data["omitted"] == 0

    # --budget 1024 produces valid JSON whose pretty-printed UTF-8 size fits within 1024 bytes.
    tight = runner.invoke(
        app, ["git", "architecture", "--budget", "1024", "--db", str(project.database), "--json"]
    )
    assert tight.exit_code == 0, tight.output
    tight_data = json.loads(tight.stdout)
    pretty_tight = json.dumps(tight_data, ensure_ascii=False, indent=2).encode("utf-8")
    assert len(pretty_tight) <= 1024
    assert tight_data["omitted"] > 0
    assert tight_data.get("has_cycles") is True or tight_data.get("summary", {}).get("has_cycles") is True

    # --budget 8192 produces valid JSON whose pretty-printed UTF-8 size fits within 8192 bytes.
    medium = runner.invoke(
        app, ["git", "architecture", "--budget", "8192", "--db", str(project.database), "--json"]
    )
    assert medium.exit_code == 0, medium.output
    medium_data = json.loads(medium.stdout)
    pretty_medium = json.dumps(medium_data, ensure_ascii=False, indent=2).encode("utf-8")
    assert len(pretty_medium) <= 8192
    assert len(medium_data["items"]) >= len(tight_data["items"])

    # Out-of-range budgets exit non-zero with a clear message and never create or touch SQLite files.
    untouched_db = tmp_path / "never_created.sqlite3"
    existing_bytes = project.database.read_bytes()
    for bad_budget in ("512", "65536"):
        bad = runner.invoke(
            app, ["git", "architecture", "--budget", bad_budget, "--db", str(untouched_db), "--json"]
        )
        assert bad.exit_code != 0
        assert "1024" in bad.output or "budget" in bad.output.lower()
        assert not untouched_db.exists()

        bad_existing = runner.invoke(
            app,
            ["git", "architecture", "--budget", bad_budget, "--db", str(project.database), "--json"],
        )
        assert bad_existing.exit_code != 0
        assert project.database.read_bytes() == existing_bytes
