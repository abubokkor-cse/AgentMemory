"""Deterministic, read-only evaluation of opt-in TOML decision guardrail plugins."""

from fnmatch import fnmatchcase
import sqlite3

from packaging.utils import canonicalize_name

from .._mcp.database import _read_database
from ..database.store import find_git_project_id
from ..git_intelligence.architecture.graph import build_graph
from ..git_intelligence.service import report as saved_report
from ..git_intelligence.source import derive_javascript_dependency_groups
from ..preferences import scope_key
from ..project import GitProject, ProjectResolutionError
from ..storage import get_decision
from .registry import installed


def _glob_match(pattern: str, path: str) -> bool:
    """Match a bounded POSIX glob (* within segment, ** across segments) without regex backtracking."""
    p_parts = [seg for seg in pattern.strip().split("/") if seg and seg != "."]
    s_parts = [seg for seg in path.strip().split("/") if seg and seg != "."]
    if not p_parts or not s_parts:
        return False

    memo: dict[tuple[int, int], bool] = {}

    def match(pi: int, si: int) -> bool:
        key = (pi, si)
        if key in memo:
            return memo[key]
        if pi == len(p_parts):
            res = si == len(s_parts)
        elif p_parts[pi] == "**":
            res = match(pi + 1, si) or (si < len(s_parts) and match(pi, si + 1))
        elif si == len(s_parts):
            res = False
        else:
            res = fnmatchcase(s_parts[si], p_parts[pi]) and match(pi + 1, si + 1)
        memo[key] = res
        return res

    return match(0, 0)


def _dep_matches(rule_dep: str, candidate: str, ecosystem: str) -> bool:
    a = rule_dep.strip().lower()
    b = candidate.strip().lower()
    if a == b:
        return True
    if ecosystem != "javascript" and not a.startswith("@") and not b.startswith("@"):
        return canonicalize_name(a) == canonicalize_name(b)
    return False


def _decision_meta(connection, project_id, decision_id: int | None) -> dict:
    if decision_id is None:
        return {}
    if connection is None or not project_id:
        return {"decision_id": decision_id, "decision_status": "missing"}
    row = get_decision(connection, project_id, decision_id, archived=False)
    if row is not None:
        return {
            "decision_id": decision_id,
            "decision_title": row["title"],
            "decision_status": "available",
        }
    archived_row = get_decision(connection, project_id, decision_id, archived=True)
    if archived_row is not None:
        return {
            "decision_id": decision_id,
            "decision_title": archived_row["title"],
            "decision_status": "archived",
        }
    return {"decision_id": decision_id, "decision_status": "missing"}


def _package_matches(rule_pkg: str, item_pkg: str) -> bool:
    if not rule_pkg:
        return True
    if rule_pkg == item_pkg:
        return True
    return _glob_match(rule_pkg, item_pkg)


def evaluate_guardrails(
    memory,
    *,
    snapshot: dict | None = None,
    diff_deltas: list[dict] | None = None,
    diff_coverage: dict | None = None,
    files: set[str] | None = None,
    connection=None,
    project_id: str | None = None,
    include_passing: bool = False,
) -> list[dict]:
    """Evaluate all enabled TOML guardrail plugins for the active project scope."""
    scope = scope_key(memory.database, memory.scope)
    try:
        plugins = [spec for spec in installed(scope) if spec.get("enabled") and spec.get("type") == "guardrail"]
    except (OSError, sqlite3.Error):
        return []
    if not plugins:
        return []

    is_git = isinstance(memory.scope, GitProject)
    data = snapshot
    scan_error = ""
    if is_git and data is None:
        try:
            data = saved_report(memory, agents=True)
        except (ValueError, OSError, sqlite3.Error, ProjectResolutionError) as exc:
            scan_error = str(exc) or "Saved Git scan unavailable."

    own_connection = False
    if connection is None and memory.database.is_file():
        own_connection = True

    def run_with_db(db, pid):
        results: list[dict] = []
        scan_ready = bool(is_git and data and data.get("state") in ("current", "partial"))
        rows = data.get("items", []) if scan_ready else []
        head = data.get("head", "") if scan_ready else ""
        arch_graph = None

        for spec in plugins:
            rule = spec["guardrail"]
            kind = rule["kind"]
            decision_info = _decision_meta(db, pid, rule.get("decision_id"))
            base = {
                "kind": "guardrail",
                "rule": spec["name"],
                "guardrail_kind": kind,
                "message": rule["message"],
                "basis": "confirmed_rule",
                **decision_info,
            }

            if not is_git:
                results.append({**base, "outcome": "unknown", "reason": "Guardrails require a Git worktree."})
                continue

            if kind == "dependency":
                rule_dep = rule["dependency"]
                rule_eco = rule.get("ecosystem", "any")
                rule_pkg = rule.get("package", "")
                rule_groups = set(rule.get("groups") or ())
                matched_paths: list[dict] = []
                cleared_in_diff: set[tuple[str, str]] = set()
                replaced_manifest_paths: set[str] = set()
                missing_group_metadata = False

                # 1. Check live diff manifest additions, group moves, and renames first when called from diff preflight.
                if diff_deltas is not None:
                    for delta in diff_deltas:
                        eco = delta.get("ecosystem", "")
                        if rule_eco != "any" and eco != rule_eco:
                            continue
                        if rule_groups and eco != "javascript":
                            continue
                        mpath = delta.get("path", "")
                        prev_mpath = delta.get("previous_path", "")
                        # A successfully parsed rename removes the manifest from its old path regardless
                        # of whether the destination package matches this rule's package scope.
                        if prev_mpath:
                            replaced_manifest_paths.add(prev_mpath)
                        pkg = "/".join(mpath.split("/")[:-1]) or "."
                        if not _package_matches(rule_pkg, pkg):
                            continue
                        delta_new_groups = delta.get("new_groups")
                        for removed_dep in delta.get("removed", []):
                            if _dep_matches(rule_dep, removed_dep, eco):
                                cleared_in_diff.add((mpath, removed_dep.strip().lower()))
                                if prev_mpath:
                                    cleared_in_diff.add((prev_mpath, removed_dep.strip().lower()))
                        # On a rename, evaluate the full proposed manifest under its destination package scope.
                        candidate_deps = (
                            delta.get("new_dependencies")
                            if prev_mpath and isinstance(delta.get("new_dependencies"), list)
                            else delta.get("added", [])
                        )
                        for added_dep in candidate_deps:
                            if not _dep_matches(rule_dep, added_dep, eco):
                                continue
                            if rule_groups:
                                if not isinstance(delta_new_groups, dict):
                                    missing_group_metadata = True
                                    continue
                                dep_secs = set(delta_new_groups.get(added_dep, ()))
                                if not (dep_secs & rule_groups):
                                    continue
                                if not any(m["path"] == mpath and m["dependency"] == added_dep for m in matched_paths):
                                    matched_paths.append(
                                        {
                                            "path": mpath,
                                            "package": pkg,
                                            "ecosystem": eco,
                                            "dependency": added_dep,
                                            "groups": sorted(dep_secs & rule_groups),
                                            "source": "diff",
                                        }
                                    )
                            elif not any(m["path"] == mpath and m["dependency"] == added_dep for m in matched_paths):
                                matched_paths.append(
                                    {"path": mpath, "package": pkg, "ecosystem": eco, "dependency": added_dep, "source": "diff"}
                                )
                        if rule_groups:
                            for change in delta.get("group_changes", []):
                                moved_dep = change.get("dependency", "")
                                if not _dep_matches(rule_dep, moved_dep, eco):
                                    continue
                                moved_groups = set(change.get("new_groups") or ())
                                if moved_groups & rule_groups:
                                    if not any(m["path"] == mpath and m["dependency"] == moved_dep for m in matched_paths):
                                        matched_paths.append(
                                            {
                                                "path": mpath,
                                                "package": pkg,
                                                "ecosystem": eco,
                                                "dependency": moved_dep,
                                                "groups": sorted(moved_groups & rule_groups),
                                                "source": "diff",
                                            }
                                        )
                                else:
                                    cleared_in_diff.add((mpath, moved_dep.strip().lower()))
                                    if prev_mpath:
                                        cleared_in_diff.add((prev_mpath, moved_dep.strip().lower()))

                # 2. Check saved HEAD manifests (filtered by queried files when file-scoped).
                if scan_ready:
                    for row in rows:
                        if row.get("kind") != "manifest":
                            continue
                        mpath = row.get("path", "")
                        if mpath in replaced_manifest_paths:
                            continue
                        if files is not None and diff_deltas is None and mpath not in files:
                            continue
                        eco = "python" if mpath.endswith("pyproject.toml") else "javascript"
                        if rule_eco != "any" and eco != rule_eco:
                            continue
                        if rule_groups and eco != "javascript":
                            continue
                        pkg = row.get("package") or "."
                        if not _package_matches(rule_pkg, pkg):
                            continue
                        deps_list = row.get("dependencies", [])
                        if rule_groups:
                            raw_groups_map = row.get("dependency_groups")
                            if isinstance(raw_groups_map, dict):
                                groups_by_section = raw_groups_map
                            elif isinstance(row.get("dependency_details"), dict):
                                groups_by_section = derive_javascript_dependency_groups(row["dependency_details"])
                            else:
                                groups_by_section = None
                            if groups_by_section is None:
                                if deps_list:
                                    missing_group_metadata = True
                                continue
                            for dep in deps_list:
                                if not _dep_matches(rule_dep, dep, eco):
                                    continue
                                if any(p == mpath and _dep_matches(d, dep, eco) for p, d in cleared_in_diff):
                                    continue
                                dep_secs = {
                                    sec for sec, names_in_sec in groups_by_section.items()
                                    if isinstance(names_in_sec, list) and dep in names_in_sec
                                }
                                if not (dep_secs & rule_groups):
                                    continue
                                if not any(m["path"] == mpath and m["dependency"] == dep for m in matched_paths):
                                    matched_paths.append(
                                        {
                                            "path": mpath,
                                            "package": pkg,
                                            "ecosystem": eco,
                                            "dependency": dep,
                                            "groups": sorted(dep_secs & rule_groups),
                                            "source": "saved_scan",
                                        }
                                    )
                            continue
                        for dep in deps_list:
                            if _dep_matches(rule_dep, dep, eco):
                                if any(p == mpath and _dep_matches(d, dep, eco) for p, d in cleared_in_diff):
                                    continue
                                if not any(m["path"] == mpath and m["dependency"] == dep for m in matched_paths):
                                    matched_paths.append(
                                        {"path": mpath, "package": pkg, "ecosystem": eco, "dependency": dep, "source": "saved_scan"}
                                    )

                if matched_paths:
                    first = matched_paths[0]
                    results.append(
                        {
                            **base,
                            "outcome": rule["outcome"],
                            "path": first["path"],
                            "package": first["package"],
                            "dependency": first["dependency"],
                            "ecosystem": first["ecosystem"],
                            "matches": matched_paths[:10],
                        }
                    )
                    continue

                # Determine whether coverage is sufficient to declare clean/passing.
                diff_manifest_incomplete = bool(
                    diff_coverage and diff_coverage.get("manifest_analysis") in ("partial", "unavailable")
                )
                saved_manifest_incomplete = any(
                    row.get("kind") == "manifest"
                    and (row.get("filtered_dependencies") or row.get("limitation"))
                    and _package_matches(rule_pkg, row.get("package") or ".")
                    for row in rows
                )
                if diff_manifest_incomplete:
                    results.append(
                        {
                            **base,
                            "outcome": "unknown",
                            "reason": "Manifest diff analysis is incomplete; guardrail cannot verify absence.",
                        }
                    )
                elif not scan_ready:
                    results.append(
                        {
                            **base,
                            "outcome": "unknown",
                            "reason": scan_error or "Git scan is missing or stale; refresh before evaluating guardrails.",
                        }
                    )
                elif missing_group_metadata:
                    results.append(
                        {
                            **base,
                            "outcome": "unknown",
                            "reason": "Manifest lacks npm dependency group metadata; guardrail cannot verify absence.",
                        }
                    )
                elif saved_manifest_incomplete or "Unsupported or malformed source" in (data.get("gaps") or []):
                    results.append(
                        {
                            **base,
                            "outcome": "unknown",
                            "reason": "Saved manifest coverage is incomplete; guardrail cannot verify absence.",
                        }
                    )
                elif include_passing:
                    results.append({**base, "outcome": "pass", "reason": "No matching dependency found."})
                continue

            # Boundary guardrail (module or package edges in saved architecture graph)
            if not scan_ready:
                results.append(
                    {
                        **base,
                        "outcome": "unknown",
                        "reason": scan_error or "Git scan is missing or stale; refresh before evaluating boundary guardrails.",
                    }
                )
                continue

            if arch_graph is None:
                arch_graph = build_graph(rows, head)

            b_scope = rule.get("scope", "module")
            src_glob = rule["source"]
            dst_glob = rule["target"]
            edge_list = arch_graph["module_edges"] if b_scope == "module" else arch_graph["package_edges"]
            matched_edges = []
            for edge in edge_list:
                s = edge["source"]
                t = edge["target"]
                if files is not None and b_scope == "module" and s not in files and t not in files:
                    continue
                if _glob_match(src_glob, s) and _glob_match(dst_glob, t):
                    matched_edges.append(
                        {
                            "source": s,
                            "target": t,
                            "package": edge.get("package", ""),
                            "commit": edge.get("commit", head),
                        }
                    )

            if matched_edges:
                first = matched_edges[0]
                results.append(
                    {
                        **base,
                        "outcome": rule["outcome"],
                        "scope": b_scope,
                        "path": first["source"],
                        "target": first["target"],
                        "commit": first["commit"],
                        "matches": matched_edges[:10],
                    }
                )
                continue

            # Incomplete import coverage must yield unknown, never false pass.
            graph_incomplete = any(
                m.get("package_import_truncated") or m.get("limitation")
                for m in arch_graph["modules"].values()
            ) or bool(data.get("state") == "partial")
            if graph_incomplete:
                results.append(
                    {
                        **base,
                        "outcome": "unknown",
                        "scope": b_scope,
                        "reason": "Incomplete scan or import coverage; boundary guardrail cannot verify absence.",
                    }
                )
            elif include_passing:
                results.append({**base, "outcome": "pass", "scope": b_scope, "reason": "No matching boundary edges found."})

        return results

    if own_connection:
        with _read_database(memory.database) as db:
            pid = find_git_project_id(db, memory.scope) if (db is not None and is_git) else memory.scope
            return run_with_db(db, pid)
    return run_with_db(connection, project_id)
