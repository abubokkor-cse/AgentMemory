from typing import Annotated

import typer

from ..git_intelligence.architecture.service import analyze as analyze_architecture
from ..git_intelligence.decision_links.service import change
from ..git_intelligence.preflight.service import analyze
from .context import DatabaseOption
from .git import Json, run
from .git_packages import git

ByteBudget = Annotated[int | None, typer.Option("--byte-budget", min=1024, max=32768)]
Files = Annotated[list[str], typer.Option("--file")]
Depth = Annotated[int, typer.Option(min=1, max=2)]
Budget = Annotated[int | None, typer.Option("--budget", min=1024, max=32768)]


@git.command()
def architecture(
    db: DatabaseOption = None,
    package: str = "",
    budget: Budget = None,
    as_json: Json = False,
):
    """Inspect package, module and inferred layer relationships from the saved scan."""
    run(db, as_json, lambda m: analyze_architecture(m, package=package, budget=budget))


@git.command()
def preflight(
    file: Files,
    db: DatabaseOption = None,
    depth: Depth = 1,
    byte_budget: ByteBudget = None,
    as_json: Json = False,
):
    """Review decisions, historical evidence and tests before editing."""
    run(db, as_json, lambda m: analyze(m, "preflight", files=file, depth=depth, budget=byte_budget))


@git.command()
def risk(
    file: Files,
    db: DatabaseOption = None,
    depth: Depth = 1,
    byte_budget: ByteBudget = None,
    as_json: Json = False,
):
    """Estimate historical review priority per file and show the supporting evidence."""
    run(db, as_json, lambda m: analyze(m, "risk", files=file, depth=depth, budget=byte_budget))


@git.command()
def impact(file: Files, db: DatabaseOption = None, depth: Depth = 1, as_json: Json = False):
    """Inspect potential dependents, test hints and historical co-changes."""
    run(db, as_json, lambda m: analyze(m, "impact", files=file, depth=depth))


@git.command()
def onboarding(
    db: DatabaseOption = None,
    package: str = "",
    byte_budget: ByteBudget = None,
    as_json: Json = False,
):
    """Read project or workspace context for a new session."""
    run(db, as_json, lambda m: analyze(m, "onboarding", package=package, budget=byte_budget))


@git.command()
def hotspots(db: DatabaseOption = None, as_json: Json = False):
    """Rank files by change count in the saved window."""
    run(db, as_json, lambda m: analyze(m, "hotspots"))


@git.command()
def cochange(file: Files, db: DatabaseOption = None, as_json: Json = False):
    """Show frequently co-edited paths."""
    run(db, as_json, lambda m: analyze(m, "cochange", files=file))


@git.command()
def decisions(
    db: DatabaseOption = None,
    file: str | None = None,
    commit: str | None = None,
    decision_id: int | None = None,
    as_json: Json = False,
):
    """Filter active decision evidence by path, commit or ID."""
    run(
        db,
        as_json,
        lambda m: analyze(
            m,
            "decisions",
            files=[file] if file is not None else [],
            commit=commit,
            decision_id=decision_id,
        ),
    )


@git.command()
def evidence(
    action: str,
    db: DatabaseOption = None,
    decision_id: int | None = None,
    error_id: int | None = None,
    commit: str | None = None,
    file: str | None = None,
    as_json: Json = False,
):
    """Add or remove a decision/commit, decision/error or error/file link."""
    run(
        db,
        as_json,
        lambda m: change(
            m, action=action, decision_id=decision_id, error_id=error_id, commit=commit, file=file
        ),
    )
