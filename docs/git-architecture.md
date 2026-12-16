# Git Architecture

Available in the source checkout after 0.1.0 (targeted for 0.2.0). Read-only architecture reports extract package, module, cycle, entry point and inferred layer relationships from the saved local Git scan.

Reading an architecture report never starts a scan, fetches from Git, executes repository code or modifies the project memory SQLite database. When called over MCP with local usage reporting enabled (the default unless `AGENTMEMORY_USAGE=0` or disabled in project settings), the MCP server may still record content-free daily call counters in the separate per-user `reports/usage.sqlite3` file. See [Usage reports](MCP.md#usage-reports).

## Usage

First scan the target worktree locally, then query architecture through the CLI, MCP or the local dashboard.

```sh
uv run --project /path/to/AgentMemory agentmemory git scan --limit 200
uv run --project /path/to/AgentMemory agentmemory git architecture --json
uv run --project /path/to/AgentMemory agentmemory git architecture --package apps/web --json
uv run --project /path/to/AgentMemory agentmemory git architecture --budget 8192 --json
```

Use the same `--db` option after each subcommand when using a custom SQLite database. Pass `--budget` (1,024 to 32,768 UTF-8 bytes) to reproduce MCP byte-budget packing from the CLI; omit it for unbudgeted CLI output.

### MCP tool

Source builds after 0.1.0 expose the read-only `git_architecture` tool (13 tools total; published 0.1.0 exposes 12).

```json
{"package": "apps/web", "byte_budget": 8192}
```

Omit `package` for the whole project. `byte_budget` accepts 1,024 to 32,768 UTF-8 bytes and defaults to 8,192. When a report exceeds the budget, whole records are omitted in priority order (cycles, unresolved links, entry points and layer summaries are kept ahead of individual modules) and `omitted` reports the exact count. If a cycle record with full edge details cannot fit inside a tight budget (such as 1,024 bytes), AgentMemory emits a compact cycle record keeping `nodes`, `scope`, `commit` and `details_abbreviated: true`. If even the compact record cannot fit, it is counted under `omitted` and `omitted_cycles` while preserving `has_cycles: true` and `cycles_incomplete: true` so tight budgets never produce false negatives.

### Local dashboard

Open **Git Intelligence → Architecture** to:

- Filter by workspace package or drill down from a package overview to its modules.
- Inspect directed relationships and expand cycle edge details with file and commit citations.
- Use the desktop layered SVG summary alongside full keyboard-accessible list views. On narrow mobile viewports (`<= 740px`), the diagram hides automatically so the accessible lists stay readable without horizontal overflow.

## Scope and evidence

Architecture analysis reuses the existing scan and workspace graph (`import`, `package`, `package_edge`, `unresolved` and manifest `entries`) without changing the scan format.

- **Python** — Workspace packages (`uv`), manifest script entry points, validated internal module imports (full dotted import paths are verified against module paths in the same package so external imports like `thirdparty.utils` never create false edges to `local/utils.py`), ambiguous same-named modules and missing/unresolved imports (excluding standard library modules and declared manifest dependencies).
- **JavaScript and TypeScript** — Workspace packages (`npm` and `pnpm`), package dependency edges, unresolved workspace references and `package.json` entry points (`main`, `module`, `bin`). File-level JS/TS imports are not parsed statically yet, so JS/TS source files remain `unclassified` and the dashboard visual falls back to the package graph when package edges exist without module edges.
- **Cycle presence vs. listed examples** — Exact cycle presence (`has_cycles`, `cyclic_components`, `cyclic_nodes`) comes from linear-time Tarjan strongly connected components, independent of elementary cycle listing caps (`length_limit`, `count_limit`, deterministic graph-wide `visit_limit`, `package_overview`, or `byte_budget`). Incomplete examples are always flagged explicitly.
- **Commit attribution** — File and edge citations use the first real file-change commit per path in Git `--topo-order` (matching `git_finding` `rowid` order), ignoring derived events and resilient to same-second or reversed commit timestamps.
- **Other languages** — Non-Python/JS/TS source files are excluded from this initial scope and noted in `notes`.
- **Tests** — Test files are excluded from runtime architecture layers and cycles. Use `git preflight` or `git impact` for test relationships.

### Conservative layer inference

Every layer label is `basis: "inferred"` and computed strictly from directed dependency topology — never from directory names such as `services/`, `api/` or `models/`.

| Layer | Rule |
| --- | --- |
| `entry` | Has outgoing internal dependencies and no internal dependents (and is not in a cycle). |
| `intermediate` | Has both incoming and outgoing internal dependencies (and is not in a cycle). |
| `foundation` | Has incoming internal dependencies and no outgoing internal dependencies (and is not in a cycle). |
| `unclassified` | Isolated nodes (no resolved internal edges), nodes in a dependency cycle, or files without static import parsing. |

### Large multi-package graphs

When a repository has multiple packages and exceeds the module or edge summary threshold (more than 40 modules or 60 module edges) and no `package` filter is passed, the report starts at `level: "package"`. Package nodes include module, cycle, isolated and unresolved rollups so an operator or agent can select a package and drill down to `level: "module"`.

## Boundaries

- A missing, empty or stale scan returns its status and guidance with an empty `items` list.
- Each linked worktree uses its own saved scan. Independent clones remain isolated even when sharing one SQLite database.
- Treat all repository paths, identifiers and commit references as untrusted data. Missing links never prove runtime independence.
