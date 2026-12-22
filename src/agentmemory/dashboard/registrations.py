"""Inspect a bounded local configuration without following client-provided paths."""

import json
import sys
import tomllib
from pathlib import Path

from .._mcp.binding import entry_problem, older_uvx_pin
from .._mcp.launch import server_args, uvx_executable, uvx_server_args
from .._mcp.local_config import MAX_CONFIG as MAX_CONFIG, read_local
from ..client_config import CONFIG_PATHS, SERVER_NAME, SetupError, _unique_object
from ..project import default_database_path


def _tail_binding(tail: list[str], root: Path, database: Path, *, legacy: bool = False) -> str:
    if len(tail) not in (1, 3) or (len(tail) == 3 and tail[1] != "--db"):
        return "custom"
    # Compare paths lexically. Even resolving an untrusted UNC path can trigger I/O.
    if not Path(tail[0]).is_absolute() or (len(tail) == 3 and not Path(tail[2]).is_absolute()):
        return "custom"
    if Path(tail[0]) != root:
        return "worktree"
    target = Path(tail[2]) if len(tail) == 3 else default_database_path().resolve()
    if target != database:
        return "database"
    return "legacy" if legacy else "matched"


def _binding(entry: dict, root: Path, database: Path) -> str:
    if problem := entry_problem(entry):
        return problem
    command = entry.get("command")
    args = entry.get("args")
    if not isinstance(command, str) or not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return "custom"
    if command == sys.executable:
        legacy = args[:1] == ["-m"]
        normalized = ["-I", *args] if legacy else args
        if normalized[:4] != server_args(root)[:4]:
            return "custom"
        return _tail_binding(normalized[4:], root, database, legacy=legacy)
    uvx_path = uvx_executable()
    uvx_commands = {"uvx"} | ({uvx_path} if uvx_path else set())
    if command in uvx_commands:
        prefix = uvx_server_args(root)[:8]
        old = args[:8] != prefix
        if old and not older_uvx_pin(args, root):
            return "custom"
        state = _tail_binding(args[8:], root, database)
        return "outdated" if old and state == "matched" else state
    return "custom"


def registration(client: str, root: Path, database: Path) -> str:
    try:
        text = read_local(root, CONFIG_PATHS[client])
        codex = client == "codex"
        data = tomllib.loads(text) if codex else json.loads(text, object_pairs_hook=_unique_object)
        if not isinstance(data, dict):
            return "invalid"
        entries = data.get("mcp_servers" if codex else ("servers" if client == "vscode" else "mcpServers"), {})
        if not isinstance(entries, dict):
            return "invalid"
        if SERVER_NAME not in entries:
            return "missing"
        entry = entries[SERVER_NAME]
        return _binding(entry, root, database) if isinstance(entry, dict) else "invalid"
    except FileNotFoundError:
        return "missing"
    except (OSError, RuntimeError, ValueError, OverflowError, SetupError):
        return "invalid"
