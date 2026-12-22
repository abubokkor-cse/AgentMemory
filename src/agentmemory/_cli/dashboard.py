import sqlite3
import webbrowser
from pathlib import Path

import typer

from ..dashboard.data import Dashboard
from ..dashboard.server import LocalServer
from ..dashboard.schedule import backup_worker
from ..project import default_database_path
from .cleanup import run_cleanup
from .context import DatabaseOption, ProjectOption, _project_scope


def dashboard(
    db: DatabaseOption = None,
    project: ProjectOption = None,
    port: int = typer.Option(0, min=0, max=65535, help="Local port. Zero chooses a free port."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the dashboard in your browser."),
    auto_archive_days: int | None = typer.Option(
        None, min=1, max=36500, help="Archive eligible decisions once on startup after this many days.",
    ),
):
    """Explore project memory on this computer. Press Ctrl+C to stop."""
    memory = Dashboard(
        Path.cwd().resolve(strict=True), _project_scope(project), (db or default_database_path()).resolve(), db is None
    )
    try:
        server = LocalServer(memory, port)
    except OSError as error:
        typer.echo(f"Could not start the dashboard: {error}", err=True)
        raise typer.Exit(1) from error
    with server, backup_worker(memory):
        if auto_archive_days is None:
            try:
                saved = memory.settings()
                if saved.auto_archive:
                    auto_archive_days = saved.archive_days
            except (OSError, sqlite3.Error, ValueError):
                typer.echo("Project settings unavailable. Automatic archiving skipped.", err=True)
        if auto_archive_days is not None:
            memory.check_binding()
            run_cleanup(memory.database, memory.scope, auto_archive_days, apply=True)
        url = f"http://{server.host}/#{server.token}"
        typer.echo(f"Private dashboard link: {url}")
        typer.echo("Press Ctrl+C to stop.")
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
