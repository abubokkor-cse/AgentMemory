import typer

from ._cli.backup import backup, restore
from ._cli.cleanup import cleanup
from ._cli.dashboard import dashboard
from ._cli.decisions import add, get, history, update
from ._cli.demo import demo
from ._cli.doctor import doctor
from ._cli.status import status
from ._cli.export import export, import_memory
from ._cli.health import health
from ._cli.git_analysis import git
from ._cli.lifecycle import archive, purge, unarchive
from ._cli.plugins import plugin
from ._cli.recall import error_add, error_delete, error_search, error_update, similar
from ._cli.search import conflicts, search, semantic_setup
from ._cli.session import session
from ._cli.setup import setup

app = typer.Typer()
app.add_typer(plugin, name="plugin")
app.add_typer(session, name="session")
app.add_typer(git, name="git")


@app.callback()
def main() -> None:
    """Manage local project memory."""


for command in (
    add, get, update, history, archive, unarchive, purge,
    backup, restore, conflicts, semantic_setup, search, doctor, demo, status, setup, dashboard,
    error_add, error_search, error_update, error_delete, similar, export, cleanup, health,
):
    app.command()(command)
app.command("import")(import_memory)
