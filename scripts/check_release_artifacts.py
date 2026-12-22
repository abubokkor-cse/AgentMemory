"""Install and smoke-test the built wheel and source archive outside the checkout."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from mcp_contract import EXPECTED_TOOLS, verify_mcp_doctor


MCP_PROBE = """
import asyncio
import os
import platform
import sys
from threading import Thread
from urllib.request import urlopen
from importlib.metadata import version
from pathlib import Path

import agentmemory
from agentmemory.dashboard.data import Dashboard
from agentmemory.dashboard.server import LocalServer
from mcp import Client, StdioServerParameters

assert Path(agentmemory.__file__).is_relative_to(sys.prefix), agentmemory.__file__

with LocalServer(Dashboard(Path.cwd(), "package-probe", Path(os.environ["AGENTMEMORY_DB"])), 0) as http:
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        for route in ("/", "/architecture.js", "/preflight.js", "/git-decisions.js", "/git-analysis.js", "/git-analysis.css", "/packages.js", "/file-history.js", "/git-comparison.js", "/session-changes.js", "/package-graph.js", "/plugins.js", "/health.js", "/dashboard.css"):
            with urlopen(f"http://{http.host}{route}", timeout=5) as response:
                assert response.status == 200 and response.read()
    finally:
        http.shutdown()
        thread.join()

async def verify():
    parameters = StdioServerParameters(
        command=sys.argv[1], args=["--worktree", str(Path.cwd()), "--db", os.environ["AGENTMEMORY_DB"]],
        cwd=Path.cwd(), env={"AGENTMEMORY_USAGE": "0", **{key: os.environ[key] for key in
                          ("HOME", "LOCALAPPDATA", "XDG_DATA_HOME") if key in os.environ}},
    )
    async with Client(parameters, read_timeout_seconds=20) as client:
        tools = {item.name for item in (await client.list_tools()).tools}
        assert tools == set(sys.argv[2:]), tools

        async def call(tool, **request):
            result = await client.call_tool(tool, {"request": request})
            assert not result.is_error and result.structured_content is not None, result
            return result.structured_content

        for tool, args in (
            ("git_overview", {}),
            ("git_onboarding", {}),
            ("git_architecture", {}),
            ("git_preflight", {"files":["pyproject.toml"]}),
            ("git_findings", {"kind": "manifest"}),
            ("git_explain", {"file": "pyproject.toml"}),
        ):
            result = await client.call_tool(tool, args)
            assert not result.is_error and result.structured_content["items"], result
            assert "pending.py" not in str(result.structured_content), result
        diff_res = await client.call_tool("git_diff_preflight", {"target": "staged"})
        assert not diff_res.is_error and diff_res.structured_content["diff"]["target"] == "staged", diff_res
        history = await client.call_tool("git_dependency_history", {"dependency": "redis"})
        assert not history.is_error and history.structured_content["items"], history
        comparison = await client.call_tool("git_architecture_diff", {})
        assert not comparison.is_error and comparison.structured_content["state"] == "no_baseline", comparison
        print("PASS: Git tools verified against saved scan, dependency history and staged diff")

        decision = await call("memory_get", decision_id=1)
        assert decision["title"] == "Preview SQLite" and decision["status"] == "available", decision
        assert decision["body"] == "Keep package test memory local.", decision
        matches = await call("memory_search", query="SQLite")
        assert [item["decision_id"] for item in matches["decisions"]] == [1], matches
        await call("error_store", error="Database busy", solution="Close the second writer")
        errors = await call("error_search", query="busy")
        assert errors["errors"][0]["solution"] == "Close the second writer", errors
        receipt = await call("session_checkpoint", request_key="preview-artifact", objective="Verify installed package",
                             remaining=["Review release evidence"], decision_ids=[1])
        resumed = await call("session_resume", checkpoint_id=receipt["checkpoint_id"])
        assert "changes" not in resumed
        delta = await call("session_resume", checkpoint_id=receipt["checkpoint_id"], include_changes=True)
        assert delta["changes"]["commit_count"] == 0, delta
        assert resumed["checkpoint"]["remaining"] == ["Review release evidence"], resumed
        assert [item["decision_id"] for item in resumed["decisions"]] == [1], resumed
        print(f"{platform.system()} {platform.release()}, Python {platform.python_version()}, "
              f"AgentMemory {version('agentmemory-local')}, MCP {version('mcp')}, protocol {client.protocol_version}")

asyncio.run(verify())
"""


def run(args: list[str | Path], cwd: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if result.returncode:
        raise RuntimeError(f"{args[0]} exited with {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


def inspect_artifact(artifact: Path) -> str:
    if artifact.suffix == ".whl":
        with ZipFile(artifact) as archive:
            names = archive.namelist()
    else:
        with tarfile.open(artifact, "r:gz") as archive:
            names = archive.getnames()

    paths = [PurePosixPath(name) for name in names]
    for path in paths:
        if (
            path.is_absolute() or ".." in path.parts
            or set(path.parts) & {".git", ".codex", ".cursor", ".idea", ".venv", "__pycache__", ".hallmark"}
            or path.name in {".env", ".mcp.json", "auth.json"}
            or path.name.startswith(".env") or path.suffix in {".db", ".sqlite", ".sqlite3", ".onnx", ".key", ".pem"}
            or path.name.endswith(("-wal", "-shm", "-journal"))
        ):
            raise RuntimeError(f"Unexpected path inside {artifact.name}: {path}")
    if not any(path.parts[-3:] == ("agentmemory", "_mcp", "stdio_probe.py") for path in paths):
        raise RuntimeError(f"Windows MCP diagnostics are missing from {artifact.name}.")
    for asset in ("index.html", "dashboard.css", "health.js", "plugins.js", "settings.js"):
        if not any(path.parts[-3:] == ("agentmemory", "dashboard", asset) for path in paths):
            raise RuntimeError(f"Missing dashboard file: {asset}")
    if artifact.suffix != ".whl":
        for name in ("decision-summary", "long-decisions", "require-evidence"):
            if not any(path.parts[-3:] == ("examples", "plugins", name + ".toml") for path in paths):
                raise RuntimeError(f"Missing example plugin: {name}")
    with artifact.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def check_install(uv: str, artifact: Path, python: str) -> None:
    print(f"Checking {artifact.name} (SHA-256 {inspect_artifact(artifact)})", flush=True)
    with TemporaryDirectory(prefix="agentmemory-release-") as directory:
        root = Path(directory)
        project = root / "synthetic project"
        project.mkdir()
        environment = root / "venv"
        database = root / "memory.sqlite3"
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") and key not in {"PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"}
        }
        env.update(AGENTMEMORY_DB=str(database), PYTHONIOENCODING="utf-8")
        run([uv, "venv", "--python", python, environment], project, env)
        programs = environment / ("Scripts" if os.name == "nt" else "bin")
        suffix = ".exe" if os.name == "nt" else ""
        interpreter = programs / f"python{suffix}"
        cli = programs / f"agentmemory{suffix}"
        server = programs / f"agentmemory-mcp{suffix}"
        run([uv, "pip", "install", "--python", interpreter, artifact], project, env)
        run([uv, "pip", "check", "--python", interpreter], project, env)
        env.update(LOCALAPPDATA=str(root), XDG_DATA_HOME=str(root), HOME=str(root))
        run(["git", "init", "--quiet"], project, env)
        (project / "pyproject.toml").write_bytes(b'[project]\ndependencies=["redis"]\n')
        run(["git", "add", "pyproject.toml"], project, env)
        run(["git", "-c", "user.name=AgentMemory Check", "-c", "user.email=check@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=missing-hooks", "commit", "-qm", "Package test",
             ], project, env)
        run([cli, "--help"], project, env)
        run([server, "--help"], project, env)
        doctor = run([cli, "doctor", "--mcp"], project, env)
        verify_mcp_doctor(doctor)
        assert not database.exists(), doctor
        saved = run([cli, "add", "--title", "Preview SQLite", "--body", "Keep package test memory local."], project, env)
        assert saved == "Saved decision 1", saved
        retrieved = run([cli, "get", "--id", "1"], project, env)
        assert "Preview SQLite" in retrieved and "Keep package test memory local." in retrieved, retrieved
        (project / "pending.py").write_bytes(b"import redis")
        run(["git", "add", "pending.py"], project, env)
        (project / "pending.py").write_bytes(b"import sqlite3")
        run([cli, "git", "scan", "--json"], project, env)
        assert json.loads(run([cli, "git", "packages", "--json"], project, env))["packages"]
        assert json.loads(run([cli, "git", "compare", "--json"], project, env))["state"] == "no_baseline"
        preview = json.loads(run([cli, "git", "scan", "--uncommitted", "--json"], project, env))
        staged = [item for item in preview["items"] if item["path"] == "pending.py"]
        assert len(staged) == 1 and staged[0]["change"] == "Staged addition", preview
        assert staged[0]["imports"] == ["redis"], preview
        print("PASS: staged preview uses the index after a working copy edit", flush=True)
        summary = json.loads(run([cli, "status", "--json"], project, env))
        assert summary["decisions"] == 1 and summary["scanned_commits"] == 1, summary
        assert "reintroduced dependency" in run([cli, "demo"], project, env)
        assert json.loads(run([cli, "status", "--json"], project, env)) == summary
        print("PASS: status and disposable Redis demo", flush=True)
        rule = project / "rule.toml"
        rule.write_text('''version=2
name="review"
type="health-rule"
description="Verify evidence"
[rule]
field="has_evidence"
operator="equals"
value=false
severity="warning"
message="Review evidence"
''', encoding="utf-8")
        for command in ("validate", "install"):
            run([cli, "plugin", command, rule], project, env)
        run([cli, "plugin", "enable", "review"], project, env)
        report = json.loads(run([cli, "health", "--json"], project, env))
        assert any(c["code"] == "rule:review" and c["count"] == 1 for c in report["checks"]), report
        print("PASS: dashboard assets, plugin install, validation and health JSON", flush=True)
        print(run([interpreter, "-c", MCP_PROBE, server, *sorted(EXPECTED_TOOLS)], project, env), flush=True)
        print("PASS: both entry points, CLI add/get, doctor, MCP get/search and checkpoint/resume", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--python", default="3.12", help="Python interpreter version for each clean environment.")
    args = parser.parse_args()
    uv = shutil.which("uv")
    if not uv:
        parser.error("uv is required on PATH.")
    if args.wheel.suffix != ".whl" or not args.source.name.endswith(".tar.gz"):
        parser.error("Specify a .whl followed by a .tar.gz source archive.")
    for artifact in (args.wheel, args.source):
        check_install(uv, artifact.resolve(strict=True), args.python)


if __name__ == "__main__":
    main()
