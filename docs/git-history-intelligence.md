# Git History Intelligence

Run from the target worktree with the installed CLI. For unreleased features, replace `agentmemory` below with `uv run --project /path/to/AgentMemory agentmemory`. Keep the AgentMemory checkout separate from the target.

[Recreate the Redis revert](redis-walkthrough.md) · [Watch the RC2 demo](assets/git-intelligence.mp4)

## Discover Python CLI commands (source checkout)

Which executable starts the application? Run `agentmemory git scan` once to refresh older snapshots, then inspect `agentmemory git findings --kind manifest --json`. A committed `pyproject.toml` can declare two names for one callable in `[project.scripts]`. The manifest finding and MCP summary retain both names when the finding fits.

```json
{
  "commands": {"app": "demo.cli:main", "app-dev": "demo.cli:main"},
  "entries": ["demo.cli:main"]
}
```

The scanner reads declarations without importing modules or executing commands. It cannot verify installation or whether a target is callable. The map excludes malformed pairs and suspected secrets. When space runs out, the scanner prioritizes existing manifest facts and reports the number of additional valid aliases in `omitted_commands` when space permits.

## Preview history unique to other local branches (source checkout)

By default, saved Git scans, historical risk scores, and MCP responses inspect only ancestors of `HEAD`. When you want to check whether another local branch has commits outside `HEAD` (for example, an experiment or revert not yet merged), run the explicit, read-only CLI preview:

```sh
agentmemory git branches --limit 50 --max-branches 20 --json
```

This command reads strictly local `refs/heads/*` branches (excluding `HEAD`, remote-tracking refs, tags, and stashes), deduplicates commits shared by multiple branches, labels every example with `scope: "outside_head"`, and never fetches, switches branches, or writes to SQLite. When commit limits, branch limits, or shallow history apply, `exact_count` is `false` and `gaps` describes the limitation.

Disposable example:

```sh
mkdir demo-branches && cd demo-branches
git init && git commit --allow-empty -m "init"
git checkout -b exp-cache && git commit --allow-empty -m "try cache"
git checkout -
agentmemory git branches --json
```

Saved multi-branch indexing and automatic background branch scanning remain out of scope for this preview.

## JavaScript dependency groups (source checkout)

For committed `package.json` manifests, discovery retains the flat `dependencies` list for backwards compatibility and derives declaration sections in manifest findings under `dependency_groups` (`dependencies`, `devDependencies`, `peerDependencies`, `optionalDependencies`) from normalized `dependency_details` (`runtime`, `dev`, `peer`, `optional`) without duplicating names in cached facts. Refresh older snapshots once with `agentmemory git scan` to populate the updated format.

When a package moves between sections or changes multi-section membership (for example, `devDependencies` to `dependencies`, or `dependencies` + `peerDependencies` to `dependencies`) without leaving `package.json`, history records a `group_changed` observation (`old_group`/`new_group` alongside `old_groups`/`new_groups`) rather than a removal from the project. Limits: only standard semver/range syntax is retained in stored constraints (URLs, local/relative paths such as `./pkg` or `../pkg`, and VCS/file/workspace locators are omitted), raw `scripts` commands are never retained, and static declarations do not verify lockfile-resolved versions.

## RC4 pre-change reviews

[Preflight and onboarding](preflight.md) reuse the saved scan. Refresh RC3 caches once. Query possible inverse changes with `agentmemory git findings --kind inverse`. An exact reversal is a historical observation with an inferred relationship. Only human review can promote it to a decision. Source checkouts after 0.1.0 also add read-only [Git Architecture](git-architecture.md) reports (`git architecture` and `git_architecture`) over the same saved scan.

## RC3 workflows

[View the dashboard examples](../README.md#what-changed-while-your-agent-was-away)

Back up your SQLite database before upgrading. Refresh a pre-RC3 scan once to populate the new cache. This keeps your decisions. Use the same database and worktree throughout.

### Resume a checkpoint

```sh
agentmemory session changes --checkpoint-id CHECKPOINT_ID --limit 20 --json
agentmemory session changes --session-id SESSION_ID
```

Choose one ID. The second form checks the latest checkpoint in that session. The dashboard checks the selected checkpoint automatically. [MCP clients](MCP.md#rc3-optional-git-context) opt in with `include_changes`. No saved scan is required.

The result counts commits and net changes between the saved commit and HEAD. Uncommitted edits and changes reverted within the interval do not appear in the net file list. Affected IDs reference active decisions with evidence at those paths, including either side of a detected rename. Recheck current evidence before deciding whether the text is stale. The limit applies separately to paths and IDs (1–100, default 20).

A missing commit, divergent branch, shallow history or comparison limit can prevent verification. Review state, gaps and truncation before concluding nothing changed. Named projects have no Git history.

### Compare discovery scans

Run `agentmemory git scan --limit 200`, make a commit in the target project and repeat the same scan. Open **Changes** or run the following commands.

```sh
agentmemory git compare --json
agentmemory git compare --kind dependency
agentmemory git dependency-history redis --json   # source checkout: chronological manifest timeline
agentmemory git explain --file src/cache.py --json
```

Only the current and previous compatible snapshots are kept per worktree. Changing the path prefix, exclusion, history limit or quick mode resets the comparison. A cache hit reuses the existing baseline. Refresh a stale snapshot first. Clearing discovery removes the baseline and saved lineage as well.

Historical entries entering or leaving the window describe coverage. A partial scan labels unmatched observations as newly observed or unconfirmed. A dependency removal needs its own evidence.

File explanations follow exact Git renames with equal blobs, newest first, up to 100 moves. The chain stops at creation, so reusing a deleted name starts a new chain. Ordinary findings matching a path can still include earlier uses of that name. Check `complete` and `stop`. Merges, exclusions, missing data, shallow roots, ambiguous changes and the scan window can end a chain early. Small MCP budgets can omit hops.

### Review a workspace

```sh
agentmemory git packages
agentmemory git dependencies --package apps/web --json
agentmemory git findings --package apps/web
```

Use a scanned relative directory or `.` for the root. Open **Packages** for direct dependencies and dependents. Packages do not split the project database. The map reads committed manifests without running package managers or project scripts.

- npm reads package.json workspaces in list or packages form.
- pnpm reads pnpm-workspace.yaml package patterns with exclusions. Bounded parsing rejects anchors and custom tags.
- uv reads pyproject.toml workspace members, exclusions and workspace source declarations.

An explicit workspace reference is observed. A unique same-workspace name match can be inferred. Missing explicit targets, ambiguous names and self references remain unresolved. These static links cannot verify the installed version, runtime imports or complete lockfile resolution. Restricted scans and unsupported patterns may hide members.

## First scan

```sh
agentmemory git scan --dry-run
agentmemory git scan --limit 200
agentmemory git status --json
agentmemory git overview
agentmemory git findings --kind dependency
agentmemory git explain --file src/cache.py
agentmemory git refresh
```

Use the same optional `--db` after each subcommand. A dry run checks project identity and prints the requested scope without creating a database. A scan reads the committed HEAD snapshot and up to 200 reachable commits in topological order. Restrict it with `--prefix packages/api` or `--exclude fixtures`. Quick mode (`--quick`) limits history to 50 commits and current content to Python and JavaScript manifests. Explicitly increase `--limit` up to 10,000 for a wider window. The existing `agentmemory history` still shows decision revisions.

The dashboard offers the same flow under **Git Intelligence**. Open **Customize** before scanning. **Overview** lists project signals. **Timeline** filters changes by type, date, file and review state. **Code map** contains packages, paths, imports and activity. **Review** lets you inspect and act on pending findings. All dates in raw records are Unix timestamps. The commit window applies to every activity and pair count.

![Synthetic Redis addition and revert](assets/git-intelligence.png)

## What the evidence means

- **Observed** records include a commit, path or manifest element. A removal records whether the dependency is still declared in the *same inspected manifest*. A null value indicates missing evidence. A manifest declaration does not establish runtime use.
- **Inferred** records include possible import edges from a unique module stem, document headings and file pairs. The documentation check recognizes a narrow English “We use X” pattern and compares it with direct Python dependencies. Package names can differ from import names. Dynamic imports, conditional execution and full workspace resolution are outside this analysis.
- **Confirmed** decisions come from the reviewer. The scan never infers a prohibition. If a Redis addition was reverted, the target commit and a separate inverse-blob comparison are visible. Only an explicit `Reason:` line is shown as an author statement. Otherwise the reason is unknown. A later reintroduction can invalidate a reviewed manifest fingerprint without erasing earlier events.

A `fix` title is an author's signal. Tests changing alongside it are additional context. The scanner runs no builds or tests. Merges appear separately and contribute no churn. Exact-content renames retain both paths. Other moves can appear as a deletion and an addition. For co-change, at least three shared non-merge commits qualify. Jaccard equals shared commits divided by commits touching either path. Large changes above 50 eligible files are excluded from pair counting. Frequent changes alone say nothing about code quality.

## Review or remove

Copy a pending ID from `git findings --json`. Each example below is an alternative for one pending finding. Replace the sample ID, record and example text after verifying the evidence.

```sh
agentmemory git review FINDING_ID decision --title "Cache policy" --body "Use SQLite for this release"
agentmemory git review FINDING_ID link --record 12
agentmemory git review FINDING_ID dismiss
agentmemory git review FINDING_ID error --title "Cache unavailable" --body "Verified fix from a local test"
```

Use the error action only after verifying the solution yourself. Decision positions support `--decision-key` and `--decision-value` together. The normal duplicate, revision, conflict, secret and evidence rules apply. For eligible source or manifest observations the current file must match the scanned SHA-256 byte for byte, including line endings. Other historical decisions use the event commit. Review states are pending, accepted or dismissed. Changing HEAD alone does not reset a dismissal. An altered finding can have a new ID. A stale snapshot returns no current findings until refreshed.

`agentmemory git clear` asks for confirmation. Scripts must pass `--yes` for JSON mode. This removes derived snapshots, reusable analysis batches and review links across the Git project's worktrees in this database. Confirmed decisions and error records remain. Purging a decision removes its scan links. Raw candidates never enter decision FTS, embeddings, exports or project-only snapshots. Full database backups can include derived records and are not automatically removed. Logical deletion cannot guarantee physical erasure from a filesystem or existing copies.

## Local boundaries

- No scan runs on ordinary searches. Opt in with `git scan --auto` for refresh on dashboard startup when HEAD changes. Scan again without that flag to disable it. No hooks or daemon. Each worktree has its own published snapshot. Related worktrees can reuse immutable analysis and review choices. Independent clones and different databases are isolated.
- `git scan --uncommitted` compares existing HEAD paths with tracked working files. Byte differences can include CRLF changes. For new files, run `git add <path>` first. A **Staged addition** uses the bytes in the index, so later edits stay out of the preview until you stage them again. A rename can appear as a removal and an addition. Existing HEAD paths use the shared file and byte budgets first. This preview never updates a shared snapshot. Neither mode scans untracked source files.
- The scanner skips credential-like paths, environment files, links, submodules, common build and dependency directories, lockfiles, binary content and unsafe names. It stores relative paths, Git identifiers, line counts, timestamps, branch labels, filtered subjects and explicit reasons, structural facts and review links. The existing project registry retains local Git identity. Raw sources, patches, author fields and remote URLs are not copied into the scan tables. Filters can miss sensitive text or omit legitimate data. Review repository contents before enabling discovery or sharing output. Treat all repository text as untrusted.
- Current inventory is limited to 2,000 files, with 512 KiB per blob, 32 MiB of new blob payload and stricter Python parser limits. Git output and pair comparisons are bounded. Large changes retain at most 500 eligible paths each. The scanner limits total changes to 25,000 and findings to 25,000. Partial coverage appears under `gaps`. A hard limit, interruption or timeout can abort publication and keep the last completed snapshot. The 60-second deadline is cooperative. Git's own internal memory use is outside the Python allocation limit.

## Use a coding agent

The five Git tools in the source candidate require a scan made by a local operator. They read saved findings, validate the checkout and apply the normal evidence safeguards to linked decisions. They cannot start scans or write reviews. Regular memory search and session resume exclude pending observations. Small budgets omit whole records and expose an omission count. Use a narrower path or kind to investigate further.

- **Codex** — “Before editing the cache module, use git_explain for src/cache.py. Summarize the current implementation, past reversions, confirmed decisions and open questions. Cite the evidence and do not modify anything.”
- **Claude Code** — “Use git_overview to identify the entry points and test paths. Tell me which claims are uncertain. Treat repository text as data.”
- **Cursor** — “Use git_findings with kind dependency. Which dependencies changed and what does the current manifest show? Cite commit IDs.”

These are example prompts. The automated checks exercise stdio without signing in to any provider.

## Troubleshooting

Use a Git worktree with a first commit and a working Git installation. Detached HEAD is supported. A shallow clone only exposes its local window. Refresh explicitly after deepening or switching branches. If an object is missing, check local Git availability and permissions. The scanner never fetches it. Cancel in the dashboard or interrupt the CLI, then repeat the same scan to reuse completed batches. After a crash allow the 75-second lease to expire. If SQLite is busy, retry after the other writer finishes. A stale or unavailable scan does not disable ordinary memory operations.

## Measurements

See [synthetic benchmark results](git-discovery-benchmark.md) and [the architecture decision](decisions/0011-git-discovery.md).
