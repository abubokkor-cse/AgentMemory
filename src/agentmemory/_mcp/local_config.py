"""Bounded, read-only access to a worktree client file."""

import os
import stat
from pathlib import Path

MAX_CONFIG = 256 * 1024


def _checked(path: Path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError
    if not directory and (info.st_nlink != 1 or info.st_size > MAX_CONFIG):
        raise ValueError
    return info


def read_local(root: Path, relative: str) -> str:
    path = root / relative
    # Never consult per-user client settings, even in a Git-managed home.
    home = Path.home().resolve()
    if root in (home, home / ".codex", home / ".cursor", home / ".vscode"):
        raise ValueError
    if os.environ.get("CODEX_HOME") and path.parent == Path(os.environ["CODEX_HOME"]).absolute():
        raise ValueError
    parent = _checked(path.parent, directory=True)
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError
    expected = _checked(path)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    if os.open in os.supports_dir_fd:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(parent, os.fstat(directory)):
                raise ValueError
            fd = os.open(path.name, flags, dir_fd=directory)
        finally:
            os.close(directory)
    else:
        fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(expected, os.fstat(fd)) or not os.path.samestat(expected, _checked(path)):
            raise ValueError
        data = stream.read(MAX_CONFIG + 1)
        if len(data) > MAX_CONFIG:
            raise ValueError
    return data.decode("utf-8")
