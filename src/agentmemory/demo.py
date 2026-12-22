"""Private demo worker running in an isolated child process."""

import sys
from dataclasses import replace
from pathlib import Path

from .dashboard.data import Dashboard
from .git_intelligence.decision_links.service import change
from .git_intelligence.preflight.diff_service import analyze_diff
from .git_intelligence.service import scan
from .project import ProjectResolutionError, resolve_git_project, run_git


def prepare(home: Path) -> Dashboard:
    repo = home / "redis-demo"
    repo.mkdir()
    hooks = home / "empty-hooks"
    hooks.mkdir()

    def git(*args):
        result = run_git(repo, "-c", f"core.hooksPath={hooks}", "-c", "commit.gpgsign=false",
                         "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", *args)
        if result.returncode:
            raise ProjectResolutionError(f"Git {args[0]} failed in the disposable project.")
        return result.stdout.decode("ascii").strip()

    git("init", "--quiet", "--template=", "-b", "main")
    manifest = repo / "pyproject.toml"
    base = '[project]\nname = "catalog"\nversion = "0.1.0"\ndependencies = []\n'
    proposed = base.replace("[]", '["redis"]')
    manifest.write_text(base, encoding="utf-8")
    git("add", "pyproject.toml")
    git("commit", "-qm", "Create catalog")
    manifest.write_text(proposed, encoding="utf-8")
    git("commit", "-qam", "Add Redis")
    added = git("rev-parse", "HEAD")
    git("revert", "--no-edit", "HEAD")
    removed = git("rev-parse", "HEAD")
    memory = Dashboard(repo, resolve_git_project(repo), home / "demo.sqlite3")
    scan(memory)
    key = memory.write("add", dict(title="Keep the catalog on SQLite",
                                  body="For this demo, ask the team before adding Redis again."))
    change(memory, action="add", decision_id=int(key), commit=removed)
    manifest.write_text(proposed, encoding="utf-8")
    git("add", "pyproject.toml")
    report = analyze_diff(memory, target="staged")
    match = next((row for row in report["items"] if row.get("signal") == "dependency"
                  and row.get("dependency") == "redis" and row.get("historical_commit") == removed
                  and int(key) in row.get("decision_ids", [])), None)
    if not match:
        raise ValueError("The demo could not verify the expected Redis reintroduction.")
    print("AgentMemory | Disposable Git project")
    print(f"1. Added Redis in {added[:10]} and reverted it in {removed[:10]}.")
    print(f"2. Saved decision #{key} to keep the catalog on SQLite.")
    print("3. Staged Redis again. Git preflight detected a reintroduced dependency.")
    print(match["reason"])
    return replace(memory, demo=match["reason"])


if __name__ == "__main__":
    import sqlite3
    import webbrowser
    from tempfile import TemporaryDirectory

    try:
        with TemporaryDirectory(prefix="catalog-") as temp:
            sample = prepare(Path(temp).resolve())
            if "--dashboard" in sys.argv:
                from .dashboard.server import LocalServer

                with LocalServer(sample, 0) as server:
                    url = f"http://{server.host}/#{server.token}"
                    print(f"Private dashboard link: {url}")
                    print("Open Git Intelligence, then Timeline to inspect the revert. Stop with Ctrl+C.")
                    if "--no-open" not in sys.argv:
                        webbrowser.open(url)
                    server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ProjectResolutionError, ValueError, OSError, sqlite3.Error) as error:
        print(f"Demo failed: {error}", file=sys.stderr)
        sys.exit(1)
