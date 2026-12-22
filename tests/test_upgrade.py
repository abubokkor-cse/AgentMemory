import json
import subprocess

import pytest
from typer.testing import CliRunner

from agentmemory._cli import upgrade
from agentmemory._mcp.launch import uvx_server_args
from agentmemory.cli import app
from agentmemory.client_config import CONFIG_PATHS, _server_config, SetupError
from agentmemory.dashboard.registrations import registration


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    return tmp_path.resolve()


@pytest.mark.parametrize("client", CONFIG_PATHS)
def test_preview_upgrade_is_surgical_and_repeatable(repo, client):
    db = repo / "separate memory.sqlite3"
    path = repo / CONFIG_PATHS[client]
    path.parent.mkdir(exist_ok=True)
    key = "servers" if client == "vscode" else "mcpServers"
    sibling = (b'# preserve this comment\n[mcp_servers.other]\ncommand = "keep"\n'
               if client == "codex" else json.dumps({key: {"other": {"command": "keep"}}}).encode())
    args = uvx_server_args(repo, db, version="0.3.1")
    before = _server_config(client, sibling, "uvx", args)
    path.write_bytes(before)
    assert registration(client, repo, db) == "outdated"
    runner = CliRunner()
    command = ["setup", "--client", client, "--worktree", str(repo), "--uvx", "--upgrade"]
    assert runner.invoke(app, command + ["--dry-run"]).exit_code == 0
    assert runner.invoke(app, command + ["--db", str(repo / "other.db")]).exit_code == 1
    assert path.read_bytes() == before
    result = runner.invoke(app, command)
    assert result.exit_code == 0, result.output
    expected = before.replace(args[2].encode(), uvx_server_args(repo, db)[2].encode())
    assert path.read_bytes() == expected
    assert registration(client, repo, db) == "matched"
    assert "Already pinned" in runner.invoke(app, command).output
    assert path.read_bytes() == expected
    assert not db.exists()


@pytest.mark.parametrize("extra,state", [
    ({"disabled": True}, "disabled"), ({"enabled": False}, "disabled"),
    ({"env": {"EXAMPLE": "sensitive-value"}}, "custom"), ({"url": "custom"}, "custom"),
])
def test_setup_and_dashboard_agree_on_nonstandard_entries(repo, extra, state):
    db = repo / "test.db"
    args = uvx_server_args(repo, db)
    data = json.dumps({"mcpServers": {"agentmemory": {"command": "uvx", "args": args, **extra}}}).encode()
    path = repo / ".mcp.json"
    path.write_bytes(data)
    assert registration("claude", repo, db) == state
    with pytest.raises(SetupError):
        _server_config("claude", data, "uvx", args)
    with pytest.raises(SetupError):
        upgrade.upgrade_uvx("claude", repo, db, preview=False)
    assert path.read_bytes() == data


def test_upgrade_refuses_untrusted_or_tracked_entries(repo):
    path = repo / ".mcp.json"
    old = uvx_server_args(repo, version="0.3.1")
    for args in [old[1:], uvx_server_args(repo.parent, version="0.3.1"),
                 uvx_server_args(repo, version="999.0.0"), [*old, "--db", "relative"]]:
        before = _server_config("claude", None, "uvx", args)
        path.write_bytes(before)
        with pytest.raises(SetupError):
            upgrade.upgrade_uvx("claude", repo, None, preview=False)
        assert path.read_bytes() == before
    before = _server_config("claude", None, "uvx", old)
    path.write_bytes(before)
    subprocess.run(["git", "add", "-f", ".mcp.json"], cwd=repo, check=True)
    with pytest.raises(SetupError, match="tracked"):
        upgrade.upgrade_uvx("claude", repo, None, preview=False)
    assert path.read_bytes() == before


def test_upgrade_does_not_overwrite_a_concurrent_edit(repo, monkeypatch):
    from agentmemory import client_config

    path = repo / ".mcp.json"
    args = uvx_server_args(repo, version="0.3.1")
    before = _server_config("claude", None, "uvx", args)
    path.write_bytes(before)
    edited = before + b" "
    original_read = client_config._read_config

    def concurrent_edit(target):
        target.write_bytes(edited)
        return original_read(target)

    monkeypatch.setattr(client_config, "_read_config", concurrent_edit)
    with pytest.raises(SetupError, match="changed"):
        upgrade.upgrade_uvx("claude", repo, None, preview=False)
    assert path.read_bytes() == edited


def test_upgrade_does_not_create_a_registration(repo):
    runner = CliRunner()
    cmd = ["setup", "--client", "claude", "--worktree", str(repo), "--upgrade"]
    assert runner.invoke(app, cmd).exit_code == 2
    assert runner.invoke(app, cmd + ["--uvx", "--remove"]).exit_code == 2
    assert runner.invoke(app, cmd + ["--uvx"]).exit_code == 1
    assert not (repo / ".mcp.json").exists()
