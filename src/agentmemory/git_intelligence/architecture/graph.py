"""Build package and module dependency graphs from saved Git scan rows."""

from collections import defaultdict
from pathlib import PurePosixPath
import sys

from packaging.utils import canonicalize_name

from ..js_imports import (
    rebase_tsconfig_aliases,
    resolve_js_relative_targets,
    resolve_ts_alias_targets,
)
from ..python_imports import relative_targets

SUPPORTED_LANGUAGES = {"Python", "JavaScript", "TypeScript"}
DERIVED_HISTORY_KINDS = {"dependency", "inverse", "merge", "review", "activity", "pair"}
MAX_CYCLES = 25
MAX_CYCLE_LENGTH = 12
MAX_CYCLE_VISITS = 5000


def _normalize_dep(name: str) -> set[str]:
    lower = name.lower()
    variants = {lower, lower.replace("-", "_"), lower.replace("_", "-")}
    try:
        variants.add(canonicalize_name(name))
    except ValueError:
        pass
    return variants


def _latest_commits(rows: list[dict]) -> dict[str, str]:
    """Select the first real file change per path in --topo-order / rowid order."""
    latest: dict[str, str] = {}
    for row in rows:
        if row.get("freshness") != "historical":
            continue
        if row.get("kind") in DERIVED_HISTORY_KINDS or not isinstance(row.get("action"), str):
            continue
        path = row.get("path")
        oid = row.get("commit")
        if path and oid and path not in latest:
            latest[path] = oid
    return latest


def _module_parts(path: str, pkg_root: str) -> tuple[str, ...]:
    rel = path[len(pkg_root) + 1 :] if pkg_root != "." and path.startswith(pkg_root + "/") else path
    posix = PurePosixPath(rel)
    if posix.name == "__init__.py":
        return tuple(p for p in posix.parent.parts if p and p != ".")
    return (*[p for p in posix.parent.parts if p and p != "."], posix.stem)


def _suffix_index(modules: list[dict], pkg_root: str) -> dict[str, list[str]]:
    index: dict[str, list[str]] = defaultdict(list)
    for mod in sorted(modules, key=lambda m: m["path"]):
        if mod["language"] != "Python":
            continue
        parts = _module_parts(mod["path"], pkg_root)
        for offset in range(len(parts)):
            dotted = ".".join(parts[offset:])
            if mod["path"] not in index[dotted]:
                index[dotted].append(mod["path"])
    return {k: sorted(v) for k, v in index.items()}


def _tarjan_sccs(nodes: list[str], adjacency: dict[str, list[str]]) -> list[list[str]]:
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(start: str) -> None:
        nonlocal index_counter
        call_stack: list[tuple[str, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            node, pos = call_stack[-1]
            neighbors = adjacency.get(node, [])
            if pos < len(neighbors):
                call_stack[-1] = (node, pos + 1)
                nxt = neighbors[pos]
                if nxt not in indices:
                    indices[nxt] = lowlink[nxt] = index_counter
                    index_counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    call_stack.append((nxt, 0))
                elif nxt in on_stack:
                    lowlink[node] = min(lowlink[node], indices[nxt])
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    lowlink[parent] = min(lowlink[parent], lowlink[node])
                if lowlink[node] == indices[node]:
                    component = []
                    while True:
                        member = stack.pop()
                        on_stack.remove(member)
                        component.append(member)
                        if member == node:
                            break
                    sccs.append(sorted(component))

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)
    return sorted(sccs, key=lambda comp: comp[0])


def find_cycles(
    nodes: list[str],
    edges: list[dict],
    *,
    max_cycles: int = MAX_CYCLES,
    max_length: int = MAX_CYCLE_LENGTH,
    max_visits: int = MAX_CYCLE_VISITS,
) -> dict:
    """Detect exact cyclic SCCs and enumerate canonical cycle examples within bounded limits."""
    adjacency: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        src, dst = edge["source"], edge["target"]
        if dst not in adjacency[src]:
            adjacency[src].append(dst)
    for src in adjacency:
        adjacency[src].sort()

    sccs = _tarjan_sccs(nodes, adjacency)
    cyclic_nodes: set[str] = set()
    cyclic_components = 0
    cycles: list[list[str]] = []
    reasons: set[str] = set()
    visits = 0

    for comp in sccs:
        if len(comp) == 1:
            u = comp[0]
            if u in adjacency.get(u, []):
                cyclic_nodes.add(u)
                cyclic_components += 1
                if len(cycles) < max_cycles:
                    cycles.append([u, u])
                else:
                    reasons.add("count_limit")
            continue

        cyclic_nodes.update(comp)
        cyclic_components += 1
        if len(cycles) >= max_cycles:
            reasons.add("count_limit")
            continue
        if visits >= max_visits:
            reasons.add("visit_limit")
            continue

        comp_set = set(comp)
        for start in comp:
            if len(cycles) >= max_cycles:
                reasons.add("count_limit")
                break
            if visits >= max_visits:
                reasons.add("visit_limit")
                break
            path = [start]
            visited = {start}

            def dfs(current: str) -> None:
                nonlocal visits
                for nxt in adjacency.get(current, []):
                    if nxt not in comp_set or nxt < start:
                        continue
                    if len(cycles) >= max_cycles:
                        reasons.add("count_limit")
                        return
                    if visits >= max_visits:
                        reasons.add("visit_limit")
                        return
                    visits += 1
                    if nxt == start:
                        cycles.append([*path, start])
                        if len(cycles) >= max_cycles:
                            reasons.add("count_limit")
                            return
                    elif nxt not in visited:
                        if len(path) < max_length:
                            visited.add(nxt)
                            path.append(nxt)
                            dfs(nxt)
                            path.pop()
                            visited.remove(nxt)
                        else:
                            reasons.add("length_limit")

            dfs(start)

    cycles.sort(key=lambda c: (len(c), c))
    return {
        "cycles": cycles,
        "cyclic_nodes": cyclic_nodes,
        "cyclic_components": cyclic_components,
        "has_cycles": bool(cyclic_nodes),
        "incomplete": bool(reasons),
        "reasons": sorted(reasons),
        "visits": visits,
    }


def build_graph(
    rows: list[dict],
    head: str,
    *,
    max_cycles: int = MAX_CYCLES,
    max_length: int = MAX_CYCLE_LENGTH,
    max_visits: int = MAX_CYCLE_VISITS,
) -> dict:
    """Extract deterministic package and module dependency graphs from scan rows."""
    commits = _latest_commits(rows)

    def commit_for(path: str, fallback: str = "") -> str:
        return commits.get(path) or fallback or head

    # 1. Explicit package nodes (merged by package root directory when mixed manifests coexist)
    raw_packages: dict[str, dict] = {}
    workspace_names: set[str] = set()
    for row in sorted((r for r in rows if r["kind"] == "package"), key=lambda r: (r["package"], r["path"])):
        pkg_root = row["package"]
        name = row.get("title") or pkg_root
        workspace_names.update(_normalize_dep(name))
        entry = raw_packages.get(pkg_root)
        if entry is None:
            raw_packages[pkg_root] = {
                "package": pkg_root,
                "path": row["path"],
                "manifests": [row["path"]],
                "name": name,
                "names": [name],
                "ecosystem": row.get("ecosystem", ""),
                "ecosystems": [row["ecosystem"]] if row.get("ecosystem") else [],
                "manager": row.get("manager", "standalone"),
                "managers": [row["manager"]] if row.get("manager") else [],
                "workspace": row.get("workspace", pkg_root),
                "basis": "observed",
                "commit": commit_for(row["path"], row.get("commit", head)),
            }
        else:
            if row["path"] not in entry["manifests"]:
                entry["manifests"].append(row["path"])
            if name not in entry["names"]:
                entry["names"].append(name)
            eco = row.get("ecosystem")
            if eco and eco not in entry["ecosystems"]:
                entry["ecosystems"].append(eco)
            mgr = row.get("manager")
            if mgr and mgr not in entry["managers"]:
                entry["managers"].append(mgr)
            entry["ecosystem"] = "/".join(sorted(entry["ecosystems"]))

    # 2. Declared manifest dependencies and manifest rows
    declared_deps: dict[str, set[str]] = defaultdict(set)
    manifests: list[dict] = []
    for row in sorted((r for r in rows if r["kind"] == "manifest"), key=lambda r: r["path"]):
        manifests.append(row)
        pkg_root = row.get("package") or "."
        for dep in row.get("dependencies", []):
            declared_deps[pkg_root].update(_normalize_dep(dep))

    # 3. Source module nodes (Python & JS/TS, excluding tests/CI/docs/manifests)
    modules_by_path: dict[str, dict] = {}
    python_packages: dict[str, str] = {}
    js_packages: dict[str, str] = {}
    tsconfigs_by_dir: dict[str, dict] = {}
    tsconfig_limited_packages: set[str] = set()
    all_current_paths: set[str] = set()
    unsupported_languages: set[str] = set()
    has_js_ts_modules = False
    for row in sorted((r for r in rows if r.get("freshness") == "current"), key=lambda r: (r["path"], r["kind"])):
        path = row.get("path", "")
        if path:
            all_current_paths.add(path)
        language = row.get("language", "Other")
        pkg_root = row.get("package") or "."
        if PurePosixPath(path).name == "tsconfig.json" and row["kind"] == "file":
            raw_aliases = row.get("tsconfig_aliases")
            row_lim = row.get("limitation", "")
            if isinstance(raw_aliases, dict):
                rebased = rebase_tsconfig_aliases(path, raw_aliases, existing_limitation=row_lim)
                tsconfigs_by_dir[str(PurePosixPath(path).parent)] = rebased
                if rebased.get("limitation"):
                    tsconfig_limited_packages.add(pkg_root)
            elif row_lim:
                tsconfig_limited_packages.add(pkg_root)
        if language == "Python":
            python_packages[path] = pkg_root
        elif language in {"JavaScript", "TypeScript"}:
            js_packages[path] = pkg_root
        if row["kind"] not in {"module", "file", "migration"}:
            continue
        if language not in SUPPORTED_LANGUAGES:
            if language not in {"Other", "Markdown"}:
                unsupported_languages.add(language)
            continue
        if language in {"JavaScript", "TypeScript"}:
            has_js_ts_modules = True
        modules_by_path[path] = {
            "path": path,
            "package": pkg_root,
            "language": language,
            "imports": list(row.get("imports", [])),
            "relative_imports": list(row.get("relative_imports", [])),
            "truncated_imports": int(row.get("truncated_imports") or 0),
            "truncated_relative_imports": int(row.get("truncated_relative_imports") or 0),
            "rejected_imports": int(row.get("rejected_imports") or 0),
            "rejected_relative_imports": int(row.get("rejected_relative_imports") or 0),
            "limitation": row.get("limitation", ""),
            "basis": "observed",
            "commit": commit_for(path, row.get("commit", head)),
        }
        if pkg_root not in raw_packages:
            raw_packages[pkg_root] = {
                "package": pkg_root,
                "path": "",
                "manifests": [],
                "name": "(root)" if pkg_root == "." else pkg_root,
                "names": ["(root)" if pkg_root == "." else pkg_root],
                "ecosystem": "python" if language == "Python" else "javascript",
                "ecosystems": ["python" if language == "Python" else "javascript"],
                "manager": "unmanifested",
                "managers": ["unmanifested"],
                "workspace": pkg_root,
                "basis": "inferred",
                "commit": commit_for(path, head),
            }

    # 4. Package directed edges & package-level unresolved references
    package_edges: list[dict] = []
    seen_pkg_edges: set[tuple[str, str, str, str]] = set()
    for row in sorted(
        (r for r in rows if r["kind"] == "package_edge"),
        key=lambda r: (r["package"], r["target"], r.get("dependency", ""), r.get("group", "")),
    ):
        key = (row["package"], row["target"], row.get("dependency", ""), row.get("group", ""))
        if key in seen_pkg_edges:
            continue
        seen_pkg_edges.add(key)
        package_edges.append(
            {
                "kind": "package_edge",
                "source": row["package"],
                "target": row["target"],
                "path": row["path"],
                "other": row.get("other", ""),
                "dependency": row.get("dependency", ""),
                "group": row.get("group", ""),
                "ecosystem": row.get("ecosystem", ""),
                "basis": row.get("basis", "inferred"),
                "commit": commit_for(row["path"], row.get("commit", head)),
            }
        )

    unresolved: list[dict] = []
    for row in sorted(
        (r for r in rows if r["kind"] == "unresolved"),
        key=lambda r: (r["package"], r["path"], r.get("dependency", ""), r.get("group", "")),
    ):
        unresolved.append(
            {
                "kind": "unresolved",
                "scope": "package",
                "package": row["package"],
                "path": row["path"],
                "target": row.get("dependency") or row.get("title", ""),
                "group": row.get("group", ""),
                "reason": row.get("reason", "Unresolved workspace reference"),
                "basis": "observed",
                "commit": commit_for(row["path"], row.get("commit", head)),
            }
        )

    # 5. Per-package module suffix indices & validated Python import resolution
    modules_by_pkg: dict[str, list[dict]] = defaultdict(list)
    for mod in modules_by_path.values():
        modules_by_pkg[mod["package"]].append(mod)
    suffixes_by_pkg = {pkg: _suffix_index(mods, pkg) for pkg, mods in modules_by_pkg.items()}

    emitted_imports: dict[tuple[str, str], str] = {}
    module_edges: list[dict] = []
    seen_mod_edges: set[tuple[str, str, str]] = set()
    for row in sorted(
        (r for r in rows if r["kind"] == "import"),
        key=lambda r: (r["path"], r.get("other", ""), r.get("module", "")),
    ):
        src = row["path"]
        dst = row.get("other", "")
        mod_name = row.get("module", "")
        # Relative imports are resolved below, including ambiguous and missing targets.
        if mod_name.startswith("."):
            continue
        if src not in modules_by_path or dst not in modules_by_path or src == dst:
            continue
        pkg = modules_by_path[src]["package"]
        if modules_by_path[dst]["package"] != pkg:
            continue
        # Validate the full dotted import path against modules in the same package so
        # stem-only matches from source.py (e.g. thirdparty.utils -> local/utils.py) are rejected.
        if suffixes_by_pkg.get(pkg, {}).get(mod_name, []) != [dst]:
            continue
        emitted_imports[(src, mod_name)] = dst
        edge_key = (src, dst, mod_name)
        if edge_key in seen_mod_edges:
            continue
        seen_mod_edges.add(edge_key)
        module_edges.append(
            {
                "kind": "module_edge",
                "package": pkg,
                "source": src,
                "target": dst,
                "module": mod_name,
                "via": "import",
                "basis": row.get("basis", "inferred"),
                "commit": commit_for(src, row.get("commit", head)),
            }
        )

    stdlib_names = sys.stdlib_module_names | {"__future__"}
    root_deps = declared_deps.get(".", set())

    def _tsconfig_for_module(file_path: str, pkg_root: str) -> dict | None:
        cur = PurePosixPath(file_path).parent
        while True:
            cur_str = str(cur)
            if cur_str in tsconfigs_by_dir:
                return tsconfigs_by_dir[cur_str]
            if cur_str == pkg_root or cur_str == ".":
                break
            cur = cur.parent
        return tsconfigs_by_dir.get(".")

    for path in sorted(modules_by_path):
        mod = modules_by_path[path]
        pkg = mod["package"]
        if mod["language"] in {"JavaScript", "TypeScript"}:
            for spec, matches in resolve_js_relative_targets(path, pkg, mod["relative_imports"], js_packages):
                if len(matches) == 1:
                    target = matches[0]
                    if target != path and target in modules_by_path:
                        edge_key = (path, target, spec)
                        if edge_key not in seen_mod_edges:
                            seen_mod_edges.add(edge_key)
                            module_edges.append(
                                {
                                    "kind": "module_edge",
                                    "package": pkg,
                                    "source": path,
                                    "target": target,
                                    "module": spec,
                                    "via": "relative_import",
                                    "basis": "inferred",
                                    "commit": mod["commit"],
                                }
                            )
                    continue
                unresolved.append(
                    {
                        "kind": "unresolved",
                        "scope": "module",
                        "package": pkg,
                        "path": path,
                        "target": spec,
                        "reason": (
                            "Ambiguous relative import matches multiple files"
                            if matches else "Relative import not matched inside the scanned package"
                        ),
                        **({"candidates": matches} if matches else {}),
                        "basis": "inferred",
                        "commit": mod["commit"],
                    }
                )
            ts_cfg = _tsconfig_for_module(path, pkg)
            if ts_cfg is not None:
                if ts_cfg.get("limitation"):
                    tsconfig_limited_packages.add(pkg)
                for spec, matches in resolve_ts_alias_targets(mod["imports"], ts_cfg, pkg, js_packages):
                    if len(matches) == 1:
                        target = matches[0]
                        if target != path and target in modules_by_path:
                            edge_key = (path, target, spec)
                            if edge_key not in seen_mod_edges:
                                seen_mod_edges.add(edge_key)
                                module_edges.append(
                                    {
                                        "kind": "module_edge",
                                        "package": pkg,
                                        "source": path,
                                        "target": target,
                                        "module": spec,
                                        "via": "tsconfig_alias",
                                        "basis": "inferred",
                                        "commit": mod["commit"],
                                    }
                                )
                        continue
                    unresolved.append(
                        {
                            "kind": "unresolved",
                            "scope": "module",
                            "package": pkg,
                            "path": path,
                            "target": spec,
                            "reason": "Ambiguous tsconfig alias import matches multiple files",
                            "candidates": matches,
                            "basis": "inferred",
                            "commit": mod["commit"],
                        }
                    )
            continue
        if mod["language"] != "Python":
            continue
        pkg_suffixes = suffixes_by_pkg.get(pkg, {})
        pkg_deps = declared_deps.get(pkg, set()) | root_deps | workspace_names
        for imp in sorted(set(mod["imports"])):
            if (path, imp) in emitted_imports:
                continue
            matches = pkg_suffixes.get(imp, [])
            if len(matches) == 1:
                target = matches[0]
                if target != path:
                    edge_key = (path, target, imp)
                    if edge_key not in seen_mod_edges:
                        seen_mod_edges.add(edge_key)
                        module_edges.append(
                            {
                                "kind": "module_edge",
                                "package": pkg,
                                "source": path,
                                "target": target,
                                "module": imp,
                                "via": "qualified_import",
                                "basis": "inferred",
                                "commit": mod["commit"],
                            }
                        )
                continue
            if len(matches) > 1:
                unresolved.append(
                    {
                        "kind": "unresolved",
                        "scope": "module",
                        "package": pkg,
                        "path": path,
                        "target": imp,
                        "reason": "Ambiguous module name matches multiple files",
                        "candidates": matches,
                        "basis": "inferred",
                        "commit": mod["commit"],
                    }
                )
                continue
            top = imp.split(".", 1)[0]
            if top in stdlib_names or _normalize_dep(top) & pkg_deps:
                continue
            unresolved.append(
                {
                    "kind": "unresolved",
                    "scope": "module",
                    "package": pkg,
                    "path": path,
                    "target": imp,
                    "reason": "Unresolved import not matched to a scanned module, stdlib or manifest dependency",
                    "basis": "inferred",
                    "commit": mod["commit"],
                }
            )

        for imp, matches in relative_targets(path, pkg, mod["relative_imports"], python_packages):
            if len(matches) == 1:
                if matches[0] != path and matches[0] in modules_by_path:
                    module_edges.append(
                        {
                            "kind": "module_edge",
                            "package": pkg,
                            "source": path,
                            "target": matches[0],
                            "module": imp,
                            "via": "relative_import",
                            "basis": "inferred",
                            "commit": mod["commit"],
                        }
                    )
                continue
            unresolved.append(
                {
                    "kind": "unresolved",
                    "scope": "module",
                    "package": pkg,
                    "path": path,
                    "target": imp,
                    "reason": (
                        "Ambiguous relative import matches multiple files"
                        if matches else "Relative import not matched inside the scanned package"
                    ),
                    **({"candidates": matches} if matches else {}),
                    "basis": "inferred",
                    "commit": mod["commit"],
                }
            )

    module_edges.sort(key=lambda e: (e["package"], e["source"], e["target"], e["module"]))
    unresolved.sort(key=lambda u: (u["scope"], u["package"], u["path"], u["target"], u["reason"]))

    # 6. Exact cyclic SCC detection + bounded elementary cycle enumeration
    pkg_names_sorted = sorted(raw_packages)
    pkg_cycle_info = find_cycles(
        pkg_names_sorted,
        package_edges,
        max_cycles=max_cycles,
        max_length=max_length,
        max_visits=max_visits,
    )
    cyclic_packages = pkg_cycle_info["cyclic_nodes"]
    pkg_edge_map: dict[tuple[str, str], dict] = {}
    for edge in package_edges:
        pkg_edge_map.setdefault((edge["source"], edge["target"]), edge)

    cycles: list[dict] = []
    for seq in pkg_cycle_info["cycles"]:
        edge_details = []
        bases = set()
        for src, dst in zip(seq, seq[1:]):
            edge = pkg_edge_map[(src, dst)]
            bases.add(edge["basis"])
            edge_details.append(
                {
                    "source": src,
                    "target": dst,
                    "dependency": edge["dependency"],
                    "basis": edge["basis"],
                    "commit": edge["commit"],
                }
            )
        cycles.append(
            {
                "kind": "cycle",
                "scope": "package",
                "package": "",
                "nodes": seq,
                "edges": edge_details,
                "basis": "observed" if bases == {"observed"} else "inferred",
                "commit": edge_details[0]["commit"] if edge_details else head,
                "reason": f"Directed dependency cycle across {len(seq) - 1} packages",
            }
        )

    mod_edge_map: dict[tuple[str, str], dict] = {}
    for edge in module_edges:
        mod_edge_map.setdefault((edge["source"], edge["target"]), edge)

    cyclic_modules: set[str] = set()
    module_cycle_stats: dict[str, dict] = {}
    remaining_visits = max_visits
    for pkg in sorted(modules_by_pkg):
        pkg_mod_paths = sorted(m["path"] for m in modules_by_pkg[pkg])
        pkg_mod_edges = [e for e in module_edges if e["package"] == pkg]
        mod_cycle_info = find_cycles(
            pkg_mod_paths,
            pkg_mod_edges,
            max_cycles=max_cycles,
            max_length=max_length,
            max_visits=remaining_visits,
        )
        remaining_visits = max(0, remaining_visits - mod_cycle_info["visits"])
        cyclic_modules.update(mod_cycle_info["cyclic_nodes"])
        pkg_truncated = any(
            m["truncated_imports"] or m["truncated_relative_imports"] for m in modules_by_pkg[pkg]
        )
        pkg_rejected = any(
            m["rejected_imports"] or m["rejected_relative_imports"] for m in modules_by_pkg[pkg]
        )
        pkg_tsconfig_limited = pkg in tsconfig_limited_packages
        mod_reasons = list(mod_cycle_info["reasons"])
        if pkg_truncated and "import_limit" not in mod_reasons:
            mod_reasons.append("import_limit")
        if pkg_rejected and "rejected_import" not in mod_reasons:
            mod_reasons.append("rejected_import")
        if pkg_tsconfig_limited and "tsconfig_limitation" not in mod_reasons:
            mod_reasons.append("tsconfig_limitation")
        module_cycle_stats[pkg] = {
            "has_cycles": mod_cycle_info["has_cycles"],
            "cyclic_components": mod_cycle_info["cyclic_components"],
            "cyclic_nodes": len(mod_cycle_info["cyclic_nodes"]),
            "listed": len(mod_cycle_info["cycles"]),
            "incomplete": mod_cycle_info["incomplete"] or pkg_truncated or pkg_rejected or pkg_tsconfig_limited,
            "reasons": sorted(mod_reasons),
        }
        for seq in mod_cycle_info["cycles"]:
            edge_details = []
            for src, dst in zip(seq, seq[1:]):
                edge = mod_edge_map[(src, dst)]
                edge_details.append(
                    {
                        "source": src,
                        "target": dst,
                        "module": edge["module"],
                        "commit": edge["commit"],
                    }
                )
            cycles.append(
                {
                    "kind": "cycle",
                    "scope": "module",
                    "package": pkg,
                    "nodes": seq,
                    "edges": edge_details,
                    "basis": "inferred",
                    "commit": edge_details[0]["commit"] if edge_details else head,
                    "reason": f"Directed dependency cycle across {len(seq) - 1} modules",
                }
            )

    cycle_stats = {
        "package": {
            "has_cycles": pkg_cycle_info["has_cycles"],
            "cyclic_components": pkg_cycle_info["cyclic_components"],
            "cyclic_nodes": len(pkg_cycle_info["cyclic_nodes"]),
            "listed": len(pkg_cycle_info["cycles"]),
            "incomplete": pkg_cycle_info["incomplete"],
            "reasons": pkg_cycle_info["reasons"],
        },
        "module_by_package": module_cycle_stats,
    }

    # 7. Degrees
    pkg_in: dict[str, int] = defaultdict(int)
    pkg_out: dict[str, int] = defaultdict(int)
    for edge in package_edges:
        pkg_out[edge["source"]] += 1
        pkg_in[edge["target"]] += 1

    mod_in: dict[str, int] = defaultdict(int)
    mod_out: dict[str, int] = defaultdict(int)
    for edge in module_edges:
        mod_out[edge["source"]] += 1
        mod_in[edge["target"]] += 1

    for pkg_root, pkg in raw_packages.items():
        pkg["in_degree"] = pkg_in[pkg_root]
        pkg["out_degree"] = pkg_out[pkg_root]
        pkg["in_cycle"] = pkg_root in cyclic_packages

    incomplete_import_packages: set[str] = {
        mod["package"]
        for mod in modules_by_path.values()
        if mod["language"] in SUPPORTED_LANGUAGES
        and (
            mod["truncated_imports"]
            or mod["truncated_relative_imports"]
            or mod["rejected_imports"]
            or mod["rejected_relative_imports"]
            or mod["limitation"]
        )
    } | tsconfig_limited_packages

    for path, mod in modules_by_path.items():
        mod["in_degree"] = mod_in[path]
        mod["out_degree"] = mod_out[path]
        mod["in_cycle"] = path in cyclic_modules
        pkg_truncated = mod["language"] in SUPPORTED_LANGUAGES and mod["package"] in incomplete_import_packages
        mod["package_import_truncated"] = pkg_truncated
        observed_isolated = mod_in[path] == 0 and mod_out[path] == 0
        if not observed_isolated:
            mod["isolated"] = False
            mod["observed_isolated"] = False
            mod["isolation_status"] = "connected"
        elif pkg_truncated:
            mod["isolated"] = False
            mod["observed_isolated"] = True
            mod["isolation_status"] = "unknown"
            mod["isolation_reason"] = (
                f"Incomplete {mod['language']} import parsing in this package may hide incoming or outgoing edges."
            )
        else:
            mod["isolated"] = True
            mod["observed_isolated"] = True
            mod["isolation_status"] = "isolated"

    # 8. Entry points (manifest-observed first, then graph-inferred)
    entry_points: list[dict] = []
    manifest_entry_paths: set[str] = set()
    for manifest in manifests:
        mpath = manifest["path"]
        pkg = manifest.get("package") or "."
        for entry in sorted(set(manifest.get("entries", []))):
            if mpath.endswith("pyproject.toml"):
                mod_ref = entry.split(":", 1)[0]
                matches = suffixes_by_pkg.get(pkg, {}).get(mod_ref, [])
                resolved = matches[0] if len(matches) == 1 else mpath
                reason = (
                    f"Declared in {mpath} scripts"
                    if len(matches) == 1
                    else f"Declared in {mpath} scripts (target file not uniquely matched)"
                )
            else:
                clean = entry.removeprefix("./")
                candidate = clean if pkg == "." else f"{pkg}/{clean}"
                resolved = candidate if candidate in all_current_paths else mpath
                reason = (
                    f"Declared in {mpath} entry field"
                    if candidate in all_current_paths
                    else f"Declared in {mpath} entry field (target file outside scanned tree)"
                )
            manifest_entry_paths.add(resolved)
            entry_points.append(
                {
                    "kind": "entry_point",
                    "scope": "module",
                    "package": pkg,
                    "path": resolved,
                    "manifest": mpath,
                    "target": entry,
                    "via": "manifest",
                    "basis": "observed",
                    "commit": commit_for(resolved, manifest.get("commit", head)),
                    "reason": reason,
                }
            )

    if len(raw_packages) > 1:
        for pkg_root in pkg_names_sorted:
            pkg = raw_packages[pkg_root]
            if pkg["in_degree"] == 0 and pkg["out_degree"] > 0 and not pkg["in_cycle"]:
                entry_points.append(
                    {
                        "kind": "entry_point",
                        "scope": "package",
                        "package": pkg_root,
                        "path": pkg["path"] or pkg_root,
                        "via": "graph",
                        "basis": "inferred",
                        "commit": pkg["commit"],
                        "reason": "Depends on internal packages and has no internal dependents",
                    }
                )

    for path in sorted(modules_by_path):
        mod = modules_by_path[path]
        if (
            mod["in_degree"] == 0
            and mod["out_degree"] > 0
            and not mod["in_cycle"]
            and not mod.get("package_import_truncated")
            and path not in manifest_entry_paths
        ):
            entry_points.append(
                {
                    "kind": "entry_point",
                    "scope": "module",
                    "package": mod["package"],
                    "path": path,
                    "via": "graph",
                    "basis": "inferred",
                    "commit": mod["commit"],
                    "reason": "Imports internal modules and has no internal dependents",
                }
            )

    entry_points.sort(
        key=lambda e: (e["scope"], 0 if e["basis"] == "observed" else 1, e["package"], e["path"], e.get("target", ""))
    )

    notes: list[str] = []
    truncated_modules = [
        m for m in modules_by_path.values() if m["truncated_imports"] or m["truncated_relative_imports"]
    ]
    if truncated_modules:
        total_abs = sum(m["truncated_imports"] for m in truncated_modules)
        total_rel = sum(m["truncated_relative_imports"] for m in truncated_modules)
        parts = []
        if total_abs:
            parts.append(f"{total_abs} absolute")
        if total_rel:
            parts.append(f"{total_rel} relative")
        notes.append(
            f"Import parser limit reached in {len(truncated_modules)} Python module(s) "
            f"({' and '.join(parts)} imports omitted); missing edges may hide dependencies or cycles."
        )
    rejected_modules = [
        m for m in modules_by_path.values() if m["rejected_imports"] or m["rejected_relative_imports"]
    ]
    if rejected_modules:
        total_rej_abs = sum(m["rejected_imports"] for m in rejected_modules)
        total_rej_rel = sum(m["rejected_relative_imports"] for m in rejected_modules)
        parts = []
        if total_rej_abs:
            parts.append(f"{total_rej_abs} absolute")
        if total_rej_rel:
            parts.append(f"{total_rej_rel} relative")
        notes.append(
            f"Unsupported or rejected Python imports omitted in {len(rejected_modules)} Python module(s) "
            f"({' and '.join(parts)} imports omitted); missing edges may hide dependencies or cycles."
        )
    if has_js_ts_modules:
        notes.append(
            "JavaScript/TypeScript static relative imports are parsed; dynamic imports, bare specifiers, and path aliases are not resolved statically."
        )
    if unsupported_languages:
        notes.append(
            "Languages outside Python and JS/TS are excluded: " + ", ".join(sorted(unsupported_languages)) + "."
        )

    return {
        "packages": raw_packages,
        "package_edges": package_edges,
        "modules": modules_by_path,
        "module_edges": module_edges,
        "cycles": cycles,
        "cycle_stats": cycle_stats,
        "entry_points": entry_points,
        "unresolved": unresolved,
        "notes": notes,
        "languages": sorted({m["language"] for m in modules_by_path.values()}),
    }
