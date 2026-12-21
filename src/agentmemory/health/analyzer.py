"""Read-only memory review. Reports contain IDs and explanations, never decision bodies."""

import sqlite3
from time import time

from .._mcp.database import _read_database
from ..database.backup import DatabaseCopyError, _validate_snapshot
from ..database.store import find_git_project_id
from ..plugins.guardrails import evaluate_guardrails
from ..plugins.health_rules import matches
from ..plugins.registry import installed
from ..preferences import preferences, scope_key
from ..project import GitProject, ProjectResolutionError
from ..retention import DAY, candidates
from .backups import backup_check
from .decisions import decisions
from .similarity import similar_pairs


def _check(code, severity, message, records=()):
    ids = list(records)
    return dict(code=code, severity=severity, message=message, count=len(ids),
                examples=[[key] for key in ids[:50]])


def _project_checks(connection, memory, scope, checks):
    project = memory.scope
    if isinstance(project, GitProject):
        project = find_git_project_id(connection, project)
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if "git_scan" in tables and isinstance(memory.scope, GitProject):
        from ..git_intelligence.service import status
        try:
            if status(memory)["state"] == "stale":
                checks.append(_check("discovery", "warning", "HEAD changed. Refresh Git Intelligence."))
        except (ValueError, OSError, sqlite3.Error, ProjectResolutionError):
            checks.append(_check("discovery", "unknown", "Check access to the scanned worktree."))
    items = decisions(connection, project, tables, memory.directory) if project else []
    active = [item for item in items if not item["archived"]]
    if not active:
        checks.append(_check("records", "unknown", "No active decisions to review."))
    for code, field, message in (
        ("conflicts", "conflict", "Compare decisions with different values for the same key."),
        ("evidence", "reasons", "Review changed or unverifiable Git evidence."),
    ):
        ids = [item["id"] for item in active if item[field]]
        checks.append(_check(code, "warning" if ids else "healthy", message if ids else "No issues found.", ids))
    count, examples, checked, complete = similar_pairs(active)
    checks.append(dict(code="similarity", severity="warning" if count else "healthy",
                       message="Compare pairs with at least 70% word overlap." if count else "No matches found.",
                       count=count, examples=examples, candidates=checked, complete=complete))
    if not complete:
        checks.append(_check("coverage", "unknown", "Similarity comparison limit reached. Counts are partial."))
    try:
        days = preferences(scope).archive_days
        ids = candidates(connection, project, days) if project else {}
        checks.append(_check("archive", "info" if ids else "healthy",
                             f"Review eligible decisions after {days} days.", map(str, ids)))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        checks.append(_check("archive", "unknown", "Cannot verify archive eligibility."))

    try:
        plugins = installed(scope)
    except (OSError, sqlite3.Error):
        checks.append(_check("plugins", "unknown", "Cannot read project plugins."))
        return len(active)
    ages = {}
    if "decision_activity" in tables:
        now = int(time())
        ages = {str(key): (now - stamp) // DAY for key, stamp in connection.execute(
            "SELECT decision_id, touched_at FROM decision_activity WHERE project_id=?", (project,))}
    for spec in plugins:
        if spec["type"] == "invalid":
            checks.append(_check("plugins", "warning", "Invalid plugin skipped. Review installed plugins."))
        elif spec["enabled"] and spec["type"] == "health-rule":
            rule = spec["rule"]
            ids = [i["id"] for i in active if matches(rule, i, ages.get(i["id"]))]
            checks.append(_check("rule:" + spec["name"], rule["severity"] if ids else "healthy",
                                 rule["message"] if ids else "No matches.", ids))
    for finding in evaluate_guardrails(memory, connection=connection, project_id=project, include_passing=True):
        outcome = finding["outcome"]
        severity = {
            "violation": "warning",
            "review_required": "warning",
            "info": "info",
            "unknown": "unknown",
            "pass": "healthy",
        }[outcome]
        msg = finding["message"] if outcome in ("violation", "review_required", "info") else finding.get("reason", "No matches.")
        examples = [
            [f"{m['source']} -> {m['target']}"] if "source" in m and "target" in m else [m["path"]]
            for m in finding.get("matches", [])[:50]
        ]
        check = dict(
            code="guardrail:" + finding["rule"],
            severity=severity,
            outcome=outcome,
            message=msg,
            count=len(finding.get("matches", [])),
            examples=examples,
        )
        if "decision_id" in finding:
            check["decision_id"] = finding["decision_id"]
            check["decision_status"] = finding.get("decision_status", "missing")
        checks.append(check)
    return len(active)


def analyze(memory):
    memory.check_binding()
    scope = scope_key(memory.database, memory.scope)
    checks = []
    active = 0
    try:
        with _read_database(memory.database) as connection:
            if connection is None:
                checks.append(_check("integrity", "unknown", "No project database yet."))
            else:
                _validate_snapshot(connection)
                checks.append(_check("integrity", "healthy", "SQLite integrity and foreign keys passed."))
                active = _project_checks(connection, memory, scope, checks)
    except DatabaseCopyError:
        checks.append(_check("integrity", "critical", "Database checks failed. Review backups before writing."))
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as error:
        corrupt = getattr(error, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)
        checks.append(_check("database", "critical" if corrupt else "unknown",
                             "Database unreadable or incomplete. Run doctor."))
    try:
        checks.append(backup_check(memory))
    except (OSError, sqlite3.Error, ValueError, TypeError):
        checks.append(_check("backups", "unknown", "Cannot verify the backup schedule."))
    levels = {c["severity"] for c in checks}
    state = next((label for level, label in (("critical", "critical"), ("warning", "needs_attention"),
                                             ("unknown", "unknown")) if level in levels), "healthy")
    return dict(version=1, status=state, active=active, checks=checks)
