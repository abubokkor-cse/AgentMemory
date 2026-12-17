import json

from test_git_discovery import commit, project as project
from test_preflight import populate
from typer.testing import CliRunner

from agentmemory.cli import app
from agentmemory.git_intelligence.decision_links.service import change
from agentmemory.git_intelligence.preflight.service import analyze
from agentmemory.git_intelligence.service import scan


def ratings(report):
    return {row["path"]: row for row in report["items"] if row["kind"] == "risk"}


def test_cli_evidence_and_independent_ratings(project, monkeypatch):
    _, removed, _ = populate(project)
    files = ["auth.py", "client.py", "auth.py"]
    assert not ratings(analyze(project, "preflight", files=files))
    before = ratings(analyze(project, "risk", files=files))
    assert before["auth.py"]["level"] == "medium"
    assert before["client.py"]["level"] == "unknown"
    change(project, action="add", error_id=1, file="auth.py")
    monkeypatch.chdir(project.directory)
    result = CliRunner().invoke(app, [
        "git", "risk", "--file", "auth.py", "--file", "client.py",
        "--db", str(project.database), "--json",
    ])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    auth = ratings(report)["auth.py"]
    assert auth["level"] == "high" and auth["changes"] == 3
    assert auth["fixes"] == auth["errors"] == auth["decisions"] == auth["reversals"] == 1
    assert ratings(report)["client.py"]["errors"] == 0
    assert any(row.get("target") == removed for row in report["items"])
    assert any(row["kind"] == "related_test" for row in report["items"])
    assert any(row["kind"] == "dependent" for row in report["items"])
    small = analyze(project, "risk", files=files, budget=1024)
    assert len(json.dumps(small, ensure_ascii=False, indent=2).encode()) <= 1024
    assert small["omitted"] > 0 and ratings(small)["auth.py"] == auth


def test_coverage_and_staleness(project):
    files = ["demo.py"]
    path = project.directory / files[0]
    path.write_text("x = 1")
    commit(project.directory, "First")
    assert ratings(analyze(project, "risk", files=files))["demo.py"]["level"] == "unknown"
    path.write_text("x = 2")
    commit(project.directory, "Second")
    scan(project)
    assert ratings(analyze(project, "risk", files=files))["demo.py"]["level"] == "low"
    assert ratings(analyze(project, "risk", files=["absent"]))["absent"]["level"] == "unknown"
    scan(project, quick=True)
    assert ratings(analyze(project, "risk", files=files))["demo.py"]["level"] == "unknown"
    scan(project, limit=1)
    assert ratings(analyze(project, "risk", files=files))["demo.py"]["level"] == "unknown"
    path.write_text("x = 3")
    commit(project.directory, "Third")
    result = analyze(project, "risk", files=files)
    assert result["state"] == "stale" and ratings(result)["demo.py"]["level"] == "unknown"


def test_rename_evidence_and_reused_path(project):
    populate(project)
    root = project.directory
    (root / "auth.py").rename(root / "login.py")
    commit(root, "Move")
    scan(project)
    report = analyze(project, "risk", files=["login.py"])
    moved = ratings(report)["login.py"]
    assert moved["level"] == "high" and moved["changes"] == 4
    assert "Separate users" not in json.dumps(report)
    assert "Recheck decision" in moved["reason"]
    (root / "auth.py").write_text("unrelated = True")
    commit(root, "Reuse")
    scan(project)
    report = analyze(project, "risk", files=["auth.py"])
    new = ratings(report)["auth.py"]
    assert new["changes"] == 1 and new["reversals"] == 0
    assert not any(row["kind"] == "inverse" for row in report["items"])


def test_review_thresholds_and_partial_history():
    from agentmemory.git_intelligence.preflight.risk import assess

    def rate(count, fixes, state="current"):
        data = {"state": state, "scope": {"quick": False, "narrowed": False}}
        rows = [
            dict(path="a", action="M" if i else "A", commit=f"{i:040x}",
                 kind="fix" if i < fixes else "change")
            for i in reversed(range(count))
        ]
        chain = dict(complete=True, stop="creation", created="0" * 40, lineage=[])
        return next(assess(data, rows, {"a": chain}, {"a": {"a"}}, [], []))

    assert rate(9, 1)["level"] == "low"
    assert rate(10, 1)["level"] == "medium"
    assert rate(9, 2)["level"] == "medium"
    assert rate(10, 2)["level"] == "high"
    assert rate(10, 2, "partial")["level"] == "unknown"


def test_isolated_clone_does_not_inherit_risk(project, tmp_path):
    from test_git_discovery import git

    from agentmemory.dashboard.data import Dashboard
    from agentmemory.project import resolve_git_project

    populate(project)
    change(project, action="add", error_id=1, file="auth.py")
    clone = tmp_path / "other"
    git(project.directory, "clone", "-q", ".", str(clone))
    other = Dashboard(clone, resolve_git_project(clone), project.database)
    scan(other)
    result = analyze(other, "risk", files=["auth.py"])
    assert ratings(result)["auth.py"]["level"] == "medium"
    assert not any(row["kind"] in {"decision", "error"} for row in result["items"])


def test_cli_risk_byte_budget_matches_mcp_and_preserves_unknown(project, tmp_path, monkeypatch):
    import asyncio
    import sqlite3
    import sys
    from contextlib import closing

    from mcp import Client, StdioServerParameters

    from agentmemory._mcp.launch import server_args
    from agentmemory.error_memory import save_error

    _, _, key = populate(project)
    root = project.directory
    with closing(sqlite3.connect(project.database)) as db, db:
        for idx in range(6):
            save_error(
                db,
                key,
                f"Multibyte café risk issue {idx} — 日本語",
                f"Solution détails {idx} " + ("é" * 80),
            )
    for idx in range(6):
        change(project, action="add", error_id=idx + 2, file="auth.py")

    files = ["auth.py", "client.py"]
    monkeypatch.chdir(root)
    runner = CliRunner()

    # Default CLI risk remains unbudgeted.
    default_res = runner.invoke(
        app,
        [
            "git",
            "risk",
            "--file",
            "auth.py",
            "--file",
            "client.py",
            "--depth",
            "2",
            "--db",
            str(project.database),
            "--json",
        ],
    )
    assert default_res.exit_code == 0, default_res.output
    default_data = json.loads(default_res.stdout)
    assert default_data.get("omitted", 0) == 0
    assert ratings(default_data)["auth.py"]["level"] == "high"
    assert ratings(default_data)["client.py"]["level"] == "unknown"

    # Compare CLI --byte-budget 1024 and 32768 against MCP git_preflight(include_risk=True).
    cli_by_budget = {}
    for budget in (1024, 32768):
        res = runner.invoke(
            app,
            [
                "git",
                "risk",
                "--file",
                "auth.py",
                "--file",
                "client.py",
                "--depth",
                "2",
                "--byte-budget",
                str(budget),
                "--db",
                str(project.database),
                "--json",
            ],
        )
        assert res.exit_code == 0, res.output
        cli_by_budget[budget] = json.loads(res.stdout)

    # Pretty terminal output preserves the exact same selected items & omission count as --json.
    pretty_1024 = runner.invoke(
        app,
        [
            "git",
            "risk",
            "--file",
            "auth.py",
            "--file",
            "client.py",
            "--depth",
            "2",
            "--byte-budget",
            "1024",
            "--db",
            str(project.database),
        ],
    )
    assert pretty_1024.exit_code == 0, pretty_1024.output
    pretty_1024_data = json.loads(pretty_1024.stdout)
    assert pretty_1024_data["items"] == cli_by_budget[1024]["items"]
    assert pretty_1024_data["omitted"] == cli_by_budget[1024]["omitted"]

    async def call_mcp():
        params = StdioServerParameters(
            command=sys.executable,
            args=server_args(root, project.database),
            cwd=tmp_path,
            env={"AGENTMEMORY_USAGE": "0"},
        )
        async with Client(params, read_timeout_seconds=20) as client:
            mcp_1024 = await client.call_tool(
                "git_preflight",
                {"files": files, "depth": 2, "include_risk": True, "byte_budget": 1024},
            )
            mcp_32768 = await client.call_tool(
                "git_preflight",
                {"files": files, "depth": 2, "include_risk": True, "byte_budget": 32768},
            )
            return mcp_1024, mcp_32768

    mcp_1024, mcp_32768 = asyncio.run(call_mcp())
    assert not mcp_1024.is_error and not mcp_32768.is_error

    for budget, mcp_reply in ((1024, mcp_1024), (32768, mcp_32768)):
        cli_data = cli_by_budget[budget]
        assert cli_data["items"] == mcp_reply.structured_content["items"]
        assert cli_data["omitted"] == mcp_reply.structured_content["omitted"]
        assert len(json.dumps(cli_data, ensure_ascii=False, indent=2).encode("utf-8")) <= budget
        assert len(cli_data["items"]) + cli_data["omitted"] == len(default_data["items"])
        assert ratings(cli_data)["client.py"]["level"] == "unknown"

    assert cli_by_budget[1024]["omitted"] > 0
    assert cli_by_budget[32768]["omitted"] == 0

    # Incomplete coverage stays unknown even under tight byte budgets.
    scan(project, quick=True)
    quick_res = runner.invoke(
        app,
        [
            "git",
            "risk",
            "--file",
            "auth.py",
            "--file",
            "client.py",
            "--depth",
            "2",
            "--byte-budget",
            "1024",
            "--db",
            str(project.database),
            "--json",
        ],
    )
    assert quick_res.exit_code == 0, quick_res.output
    quick_data = json.loads(quick_res.stdout)
    assert ratings(quick_data)["auth.py"]["level"] == "unknown"
    assert ratings(quick_data)["client.py"]["level"] == "unknown"

    # Out-of-range byte budgets fail validation before opening or creating a database.
    untouched_db = tmp_path / "never_created.sqlite3"
    for bad_budget in ("1023", "32769"):
        bad_res = runner.invoke(
            app,
            [
                "git",
                "risk",
                "--file",
                "auth.py",
                "--byte-budget",
                bad_budget,
                "--db",
                str(untouched_db),
                "--json",
            ],
        )
        assert bad_res.exit_code != 0
        assert not untouched_db.exists()
