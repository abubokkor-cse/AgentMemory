import json
import subprocess
import sys
from contextlib import closing
from http.client import HTTPConnection
from threading import Thread

import pytest

from agentmemory._mcp.launch import server_args
from agentmemory.client_config import CONFIG_PATHS, register_client
from agentmemory.dashboard.agents import agent_summary, probe
from agentmemory.dashboard.data import Dashboard
from agentmemory.dashboard.registrations import MAX_CONFIG
from agentmemory.dashboard.schedule import configure, status
from agentmemory.dashboard.server import LocalServer
from agentmemory.project import default_database_path, resolve_git_project


@pytest.fixture
def memory(tmp_path, monkeypatch):
    for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    root = tmp_path / "demo project"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return Dashboard(root, resolve_git_project(root), tmp_path / "work store.db")


def states(memory):
    return {x["client"]: x["state"] for x in agent_summary(memory)["clients"]}


def test_local_only_and_custom_store(memory, tmp_path):
    root = memory.directory
    for client, relative in CONFIG_PATHS.items():
        global_path = tmp_path / relative
        global_path.parent.mkdir(exist_ok=True)
        global_path.write_text("broken")
        assert states(memory)[client] == "missing"
        register_client(client, root, sys.executable, server_args(root, memory.database))
    assert states(memory) == dict.fromkeys(CONFIG_PATHS, "matched")
    for row in agent_summary(memory)["clients"]:
        assert "--db " in row["command"] and str(memory.database) in row["command"]
    default = Dashboard(root, memory.scope, default_database_path().resolve(), True)
    assert states(default) == dict.fromkeys(CONFIG_PATHS, "database")
    assert all("--db" not in x["command"] for x in agent_summary(default)["clients"])


def test_unverified_and_legacy(memory):
    root = memory.directory
    config = root / ".mcp.json"
    for invalid in ("{", '{"mcpServers":[]}', '{"mcpServers":{}, "mcpServers":{}}', " " * (MAX_CONFIG + 1)):
        config.write_text(invalid)
        assert states(memory)["claude"] == "invalid"
    args = server_args(root, memory.database)
    for state, changes in [
        ("disabled", {"disabled": True}), ("disabled", {"enabled": False}),
        ("legacy", {"args": args[1:]}), ("custom", {"env": {"TOKEN": "PRIVATE"}}),
        ("custom", {"url": "https://PRIVATE.invalid"}),
        ("worktree", {"args": server_args(root.parent, memory.database)}),
        ("database", {"args": server_args(root)}),
    ]:
        entry = dict(command=sys.executable, args=args) | changes
        config.write_text(json.dumps({"mcpServers": {"agentmemory": entry}}))
        assert states(memory)["claude"] == state
        assert "PRIVATE" not in json.dumps(agent_summary(memory))


@pytest.mark.parametrize("client", ["codex", "cursor"])
def test_codex_and_cursor_disabled_and_legacy(memory, client):
    root = memory.directory
    config = root / CONFIG_PATHS[client]
    config.parent.mkdir(parents=True, exist_ok=True)
    args = server_args(root, memory.database)
    assert args[0] == "-I"

    def write_config(entry_args, *, disabled=False):
        if client == "codex":
            lines = [
                "[mcp_servers.agentmemory]",
                f"command = {json.dumps(sys.executable, ensure_ascii=False)}",
                f"args = {json.dumps(entry_args, ensure_ascii=False)}",
            ]
            if disabled:
                lines.append("enabled = false")
            text = "\n".join(lines) + "\n"
        else:
            entry = {"command": sys.executable, "args": entry_args}
            if disabled:
                entry["disabled"] = True
            text = json.dumps({"mcpServers": {"agentmemory": entry}}, indent=2) + "\n"
        config.write_text(text, encoding="utf-8")
        return config.read_bytes()

    for expected, entry_args, disabled in (
        ("disabled", args, True),
        ("legacy", args[1:], False),
        ("matched", args, False),
    ):
        before = write_config(entry_args, disabled=disabled)
        assert states(memory)[client] == expected
        assert config.read_bytes() == before
    assert not memory.database.exists()


def test_redirected_config(memory, tmp_path):
    target = tmp_path / "outside"
    target.write_text("{}")
    (memory.directory / ".mcp.json").hardlink_to(target)
    assert states(memory)["claude"] == "invalid"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    try:
        (memory.directory / ".cursor").symlink_to(outside, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(memory.directory / ".cursor"), str(outside)], check=True)
    assert states(memory)["cursor"] == "invalid"


def test_subdirectory_and_global_config_overlap(memory, monkeypatch):
    root = memory.directory
    subdirectory = root / "src"
    subdirectory.mkdir()
    register_client("codex", root, sys.executable, server_args(root))
    nested = Dashboard(subdirectory, memory.scope, default_database_path().resolve(), True)
    assert states(nested)["codex"] == "matched"
    assert agent_summary(nested)["worktree"] == str(root)
    monkeypatch.setenv("CODEX_HOME", str(root / ".codex"))
    assert states(nested)["codex"] == "invalid"


def test_named_project(memory):
    named = Dashboard(memory.directory, "notes", memory.database)
    data = agent_summary(named)
    assert data["project"] == "notes" and not data["clients"] and data["worktree"] is None
    with pytest.raises(ValueError):
        probe(named)


def test_authenticated_probe_ignores_client_command(memory, tmp_path):
    marker = tmp_path / "PRIVATE"
    entry = dict(command=sys.executable, args=["-c", f"open({str(marker)!r}, 'w').close()"])
    config = memory.directory / ".mcp.json"
    config.write_text(json.dumps({"mcpServers": {"agentmemory": entry}}))
    original = config.read_bytes()
    configure(memory, 24)
    before = status(memory)
    with LocalServer(memory, 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(body=None, *, token=server.token, origin="http://" + server.host):
            with closing(HTTPConnection(server.host, timeout=45)) as connection:
                headers = {"X-AgentMemory": token, "Origin": origin, "Content-Type": "application/json"}
                if body is None:
                    connection.request("GET", "/api/agents", headers=headers)
                else:
                    connection.request("POST", "/api/agents/check", json.dumps(body), headers)
                response = connection.getresponse()
                return response.status, json.loads(response.read())

        try:
            assert request(token="bad")[0] == 403
            assert request({}, origin="https://invalid.example")[0] == 403
            assert request(entry)[0] == 400
            code, report = request()
            assert code == 200 and "PRIVATE" not in json.dumps(report)
            assert states(memory)["claude"] == "custom"
            code, result = request({})
            assert code == 200 and result["ok"], result
            assert not marker.exists() and config.read_bytes() == original
            assert status(memory) == before and not memory.database.exists()
        finally:
            server.shutdown()
            thread.join()
