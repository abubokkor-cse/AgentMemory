"""Read-only, project-scoped summary without memory content or configuration paths."""

import json
import sqlite3
from pathlib import Path

import typer

from .._mcp.database import _read_database
from ..client_config import SetupError
from ..dashboard.agents import agent_summary
from ..dashboard.data import Dashboard
from ..database.store import find_git_project_id
from ..git_intelligence.service import status as scan_status
from ..health.analyzer import analyze
from ..project import GitProject, ProjectResolutionError, default_database_path
from .context import DatabaseOption, ProjectOption, _project_scope


def _counts(memory):
    counts = {"errors": 0, "checkpoints": 0}
    with _read_database(memory.database) as db:
        if db is None:
            return counts
        scope = memory.scope
        project = find_git_project_id(db, scope) if isinstance(scope, GitProject) else scope
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        for key, table in (("errors", "error_memory"), ("checkpoints", "session_checkpoints")):
            if project and table in tables:
                counts[key] = db.execute(
                    f"SELECT count(*) FROM {table} WHERE project_id=?", (project,)
                ).fetchone()[0]
    return counts


def summary(memory: Dashboard) -> dict:
    agents = agent_summary(memory)
    scan = scan_status(memory)
    health = analyze(memory)
    checks = {item["code"]: item.get("count") for item in health["checks"]}
    result = dict(
        project=agents["project"], scope="git" if agents["worktree"] else "named",
        database="default" if agents["default"] else "custom",
        decisions=health["active"], **_counts(memory),
        health=health["status"], conflicts=checks.get("conflicts", 0),
        evidence_reviews=checks.get("evidence", 0),
        scan=scan["state"], scanned_commits=scan.get("commits"),
        registrations={item["client"]: item["state"] for item in agents["clients"]},
    )
    memory.check_binding()
    return result


def status(db: DatabaseOption = None, project: ProjectOption = None,
           as_json: bool = typer.Option(False, "--json")):
    """Summarize local memory, saved Git coverage and registration settings."""
    try:
        directory = Path.cwd().resolve(strict=True)
        scope = _project_scope(project)
        memory = Dashboard(directory, scope, (db or default_database_path()).resolve(), db is None)
        report = summary(memory)
    except (SetupError, ProjectResolutionError, OSError, sqlite3.Error, ValueError, typer.Exit) as error:
        message = "Cannot read project status. Check the project and database with agentmemory doctor."
        typer.echo(json.dumps({"error": message}) if as_json else message, err=not as_json)
        raise typer.Exit(1) from error
    if as_json:
        typer.echo(json.dumps(report))
        return
    for key, value in report.items():
        if key != "registrations" and value is not None:
            typer.echo(f"{key.replace('_', ' ').capitalize():<19} {value}")
    if report["registrations"]:
        typer.echo("Project registrations (configuration only)")
        for name, state in report["registrations"].items():
            typer.echo(f"  {name:<17} {state}")
    if report["scan"] in ("stale", "unscanned"):
        typer.echo("Run agentmemory git scan with the same database to refresh Git evidence.")
