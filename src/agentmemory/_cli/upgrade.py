"""Upgrade only the pinned package token in an isolated uvx registration."""

import json
import tomllib
from pathlib import Path

from .._mcp.binding import entry_problem, older_uvx_pin
from .._mcp.launch import uvx_executable, uvx_server_args
from .._mcp.local_config import read_local
from ..client_config import (
    CONFIG_PATHS, SERVER_NAME, SetupError, _git_status, _save_config, _unique_object,
)


def upgrade_uvx(client: str, root: Path, database: Path | None, *, preview: bool) -> str:
    relative = CONFIG_PATHS[client]
    path = root / relative
    if _git_status(root, "ls-files", "--error-unmatch", "--", relative) == 0:
        raise SetupError("Refusing to upgrade a tracked configuration.")
    try:
        original = read_local(root, relative)
    except FileNotFoundError as error:
        raise SetupError("No local uvx registration. Run setup --uvx first.") from error

    def parse(text):
        if client == "codex":
            return tomllib.loads(text)
        return json.loads(text, object_pairs_hook=_unique_object)

    config = parse(original)
    key = {"codex": "mcp_servers", "vscode": "servers"}.get(client, "mcpServers")
    servers = config.get(key) if isinstance(config, dict) else None
    entry = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
    refused = "Expected a matching, enabled uvx registration. Custom settings were left unchanged."
    if not isinstance(entry, dict) or entry_problem(entry):
        raise SetupError(refused)
    command, args = entry.get("command"), entry.get("args")
    if (not isinstance(command, str) or command not in ("uvx", uvx_executable())
            or not isinstance(args, list) or len(args) not in (9, 11)
            or not all(isinstance(a, str) for a in args)):
        raise SetupError(refused)
    # Never resolve or open a database path supplied by the configuration.
    stored = None
    if len(args) == 11:
        stored = Path(args[-1])
        if not stored.is_absolute():
            raise SetupError(refused)
    if database is not None and database.resolve() != stored:
        raise SetupError("Database differs from the registered --db. No upgrade applied.")
    expected = uvx_server_args(root, stored)
    if args == expected:
        return "Already pinned to " + args[2]
    if not older_uvx_pin(args, root) or args[3:] != expected[3:]:
        raise SetupError(refused)

    old, new = args[2], expected[2]
    if original.count(old) != 1:
        raise SetupError("Ambiguous package pin. Review the local configuration.")
    updated = original.replace(old, new)
    entry["args"] = expected
    if parse(updated) != config:
        raise SetupError("Cannot safely update this registration.")
    if not preview:
        _save_config(path, original.encode(), updated.encode())
    return ("Would upgrade " if preview else "Upgraded ") + f"{old} to {new}"
