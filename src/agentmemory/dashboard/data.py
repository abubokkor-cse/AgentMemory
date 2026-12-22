import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .._mcp.database import _read_database, _write_database
from ..health.decisions import decisions as _decisions
from ..database.store import find_git_project_id, register_git_project
from ..error_memory import delete_error, save_error, search_errors, update_error
from ..exporters import Format, export_lines, renderer
from ..preferences import Preferences, preferences, scope_key
from ..retention import candidates
from ..project import GitProject, ProjectResolutionError, resolve_git_project
from ..similarity import similar_decisions
from ..storage import (
    RevisionConflictError, add_decision, archive_decision,
    list_decision_revisions, unarchive_decision, update_decision,
)


def _resolve(connection, project, directory, fields):
    # Recheck the entire choice set under the writer lock before archiving any alternative.
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    choices = [
        item for item in _decisions(connection, project, tables, directory)
        if item["conflict"] and item["key"] == fields["key"]
    ]
    winner = next((item for item in choices if item["id"] == fields["id"]), None)
    versions = {item["id"]: item["revision"] for item in choices}
    if not winner or versions != fields["versions"]:
        raise RevisionConflictError("Conflict changed.")
    losers = [(project, int(item["id"])) for item in choices if item["value"] != winner["value"]]
    connection.executemany("INSERT INTO decision_archives(project_id, decision_id) VALUES (?, ?)", losers)
    return len(losers)


def _sessions(connection, project):
    rows = connection.execute(
        """
        SELECT session_id, checkpoint_id, git_commit, payload
        FROM session_checkpoints WHERE project_id = ? ORDER BY sequence DESC
        """, (project,)
    )
    sessions = {}
    for session, checkpoint, commit, payload in rows:
        sessions.setdefault(session, []).append(dict(
            id=checkpoint, commit=commit, notes=json.loads(payload),
        ))
    return [{"id": key, "checkpoints": checkpoints} for key, checkpoints in sessions.items()]


@dataclass(frozen=True)
class Dashboard:
    directory: Path
    scope: GitProject | str
    database: Path
    create_parent: bool = False
    demo: str | None = None

    def check_binding(self):
        if isinstance(self.scope, GitProject) and resolve_git_project(self.directory) != self.scope:
            raise ProjectResolutionError("Git project changed.")

    def settings(self):
        self.check_binding()
        return preferences(scope_key(self.database, self.scope))

    def read(self, history_id=None, *, similar_id=None):
        self.check_binding()
        name = self.scope if isinstance(self.scope, str) else Path(self.scope.common_dir).parent.name
        result = dict(project=name, decisions=[], sessions=[], errors=[])
        if self.demo:
            result["demo"] = self.demo
        if not history_id and not similar_id:
            try:
                settings = preferences(scope_key(self.database, self.scope))
            except (OSError, sqlite3.Error, ValueError):
                settings = Preferences(usage=False)
            result["settings"] = settings.model_dump()
        with _read_database(self.database) as connection:
            if connection is None:
                return [] if history_id or similar_id else result
            project = self.scope
            if isinstance(project, GitProject):
                project = find_git_project_id(connection, project)
            tables = {row[0] for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )}
            if history_id:
                if project is None or "decision_revisions" not in tables:
                    return []
                return list_decision_revisions(connection, project, history_id) or []
            if similar_id:
                if project is None or "decisions" not in tables:
                    return []
                return similar_decisions(connection, project, similar_id)
            if project is not None and "decisions" in tables:
                result["errors"] = search_errors(connection, project)
                result["decisions"] = _decisions(connection, project, tables, self.directory)
                ages = candidates(connection, project, settings.archive_days)
                for item in result["decisions"]:
                    item["archiveAge"] = ages.get(int(item["id"]))
                if "session_checkpoints" in tables:
                    result["sessions"] = _sessions(connection, project)
        return result

    def export(self, output_format: Format | None, *, custom=None) -> dict:
        active = [item for item in self.read()["decisions"] if not item["archived"]]
        records = [
            dict(id=int(item["id"]), title=item["title"], body=item["body"])
            for item in reversed(active) if not item["conflict"] and not item["reasons"]
        ]
        parts = []
        size = 0
        for line in export_lines(records, custom or renderer(output_format, None)):
            size += len(line.encode("utf-8"))
            if custom and size > 16 * 1024 * 1024:
                raise ValueError("Use the CLI for large template exports.")
            parts.append(line)
        content = "".join(parts)
        return dict(content=content, count=len(records), skipped=len(active) - len(records))

    def related_errors(self, query: str, exclude_id: int | None = None):
        self.check_binding()
        if not isinstance(query, str) or not query.strip():
            raise ValueError
        with _read_database(self.database) as connection:
            if connection is None:
                return []
            project = self.scope
            if isinstance(project, GitProject):
                project = find_git_project_id(connection, project)
            if project is None:
                return []
            return search_errors(connection, project, query, similar=True, limit=5, exclude_id=exclude_id)

    def write(self, action, fields):
        self.check_binding()
        if action not in ("add", "error") and not self.database.is_file():
            raise LookupError("Database unavailable.")
        if action in ("add", "update"):
            title, body = fields["title"], fields["body"]
            if not isinstance(title, str) or not isinstance(body, str):
                raise ValueError
            if not title.strip() or not body.strip() or len(title) > 256 or len(body) > 16384:
                raise ValueError
        elif action not in ("archive", "restore", "resolve", "error", "error-update", "error-delete"):
            raise ValueError
        with _write_database(self.database, create_parent=self.create_parent) as connection:
            project = self.scope
            if isinstance(project, GitProject):
                project = register_git_project(connection, project)
            if action == "resolve":
                return _resolve(connection, project, self.directory, fields)
            if action == "error":
                return save_error(connection, project, fields["error"], fields["solution"])
            if action in ("error-update", "error-delete"):
                expected = fields["originalError"], fields["originalSolution"]
                if not all(isinstance(value, str) for value in expected):
                    raise ValueError
                if action == "error-delete":
                    if fields.get("confirm") is not True:
                        raise ValueError
                    delete_error(connection, project, fields["id"], expected=expected)
                else:
                    if not isinstance(fields["error"], str) or not isinstance(fields["solution"], str):
                        raise ValueError
                    update_error(connection, project, fields["id"], error=fields["error"],
                                 solution=fields["solution"], expected=expected)
                return fields["id"]
            if action == "add":
                return str(add_decision(connection, project_id=project, title=title.strip(), body=body.strip()))
            if action == "update":
                expected = fields["revision"]
                if type(expected) is not int or not str(fields["id"]).isdecimal():
                    raise ValueError
                decision_id = int(fields["id"])
                update_decision(
                    connection, project_id=project, decision_id=decision_id,
                    title=title, body=body, expected_revision=expected,
                )
                return str(decision_id)
            operation = archive_decision if action == "archive" else unarchive_decision
            operation(connection, project_id=project, decision_id=int(fields["id"]))
