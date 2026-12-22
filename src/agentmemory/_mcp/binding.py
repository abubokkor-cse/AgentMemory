"""Shared checks for local settings. Never execute commands supplied by a project."""

import re
from pathlib import Path

from packaging.version import Version

from .launch import PACKAGE_NAME, installed_package_version, uvx_server_args


def entry_problem(entry: dict) -> str | None:
    if entry.get("enabled") is False or entry.get("disabled") is True:
        return "disabled"
    if (entry.keys() - {"command", "args", "enabled", "disabled", "type"}
            or entry.get("enabled", True) is not True or entry.get("disabled", False) is not False
            or entry.get("type", "stdio") != "stdio"):
        return "custom"
    return None


def older_uvx_pin(args: list[str], root: Path) -> bool:
    if len(args) not in (9, 11):
        return False
    pin = args[2].removeprefix(PACKAGE_NAME + "==")
    if not re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,6}){2}(?:rc[0-9]{1,6})?", pin):
        return False
    return (args[:8] == uvx_server_args(root, version=pin)[:8]
            and Version(pin) < Version(installed_package_version()))
