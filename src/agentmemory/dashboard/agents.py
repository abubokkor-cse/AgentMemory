"""Project-only registration summaries and a trusted, explicit local probe."""

import os
import shlex
from pathlib import Path

from ..client_config import CONFIG_PATHS, SetupError, worktree_root
from ..diagnostics import check_mcp
from ..project import ProjectResolutionError, default_database_path, resolve_git_project
from .data import Dashboard
from .registrations import registration


def _root(memory: Dashboard) -> Path:
    memory.check_binding()
    try:
        root = worktree_root(memory.directory)
    except SetupError as error:
        raise ProjectResolutionError from error
    directory = memory.directory.absolute()
    if directory.resolve() != directory or not directory.is_relative_to(root):
        raise ProjectResolutionError
    if resolve_git_project(root) != memory.scope:
        raise ProjectResolutionError
    return root


def _quote(path: Path) -> str:
    text = str(path)
    if any(ord(c) < 32 for c in text):
        raise ValueError
    if os.name == "nt":
        if any(c in text for c in "‘’‚‛"):
            raise ValueError
        return "'" + text.replace("'", "''") + "'"
    return shlex.quote(text)


def agent_summary(memory: Dashboard) -> dict:
    named = isinstance(memory.scope, str)
    default = memory.database == default_database_path().resolve()
    result = dict(database=str(memory.database), default=default, worktree=None,
                  project=memory.scope if named else None, clients=[],
                  shell="PowerShell" if os.name == "nt" else "POSIX shell")
    if named:
        return result
    root = _root(memory)
    result.update(worktree=str(root), project=Path(memory.scope.common_dir).parent.name)
    for client in CONFIG_PATHS:
        state = registration(client, root, memory.database)
        command = f"agentmemory setup --client {client} --worktree {_quote(root)}"
        if not default or (not memory.create_parent and state != "outdated"):
            command += " --db " + _quote(memory.database)
        if state == "outdated":
            command += " --uvx --upgrade --dry-run"
        result["clients"].append(dict(client=client, state=state, command=command))
    return result


def probe(memory: Dashboard) -> dict:
    if isinstance(memory.scope, str):
        raise ValueError
    result = check_mcp(_root(memory), memory.database)
    return dict(ok=result.status == "PASS", detail=result.detail)
