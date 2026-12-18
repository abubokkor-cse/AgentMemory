# Dashboard and CLI guide

These instructions cover 0.1.0. The screenshots show an isolated example project with simulated activity.

## RC4 pre-change reviews

[Review files before editing](preflight.md) in Git Intelligence. Open Pre-change Review for related tests, Decisions for explicit links and Hotspots for edit counts. Overview includes the optional onboarding report.

## Open the local dashboard

For a new Git project, choose **Quick start → Discover this project**. Review the scope or choose **Not now**. The **Git Intelligence** page is always available. **Customize** controls the commit window, included and excluded directories, quick mode and automatic refresh. [How scans and reviews work](git-history-intelligence.md)

Use **Overview** to see recent decisions, sessions, health checks and estimated token savings for the last 7, 14 or 30 UTC days. The chart uses local MCP counters. Hover over a day or focus the chart and use the arrow keys for exact daily estimates. Select **Copy prompt** to copy a resume instruction with the checkpoint ID. No decision body or dashboard URL goes into the prompt. Select the review link to filter decisions with outdated evidence. Named projects do not collect Git usage. The screenshots below use an isolated example project.

Press **Ctrl+K** or **Cmd+K** to search records or jump to a page. The command palette displays up to 60 matches (including page shortcuts) and shows a refinement hint when more than 60 items match. Use the arrow keys and Enter to select a result. Press Escape to close a dialog. Unsaved edits require confirmation. The selected page survives a refresh. Theme and sidebar preferences stay in this browser for the current address. Use a fixed local port with `--port` to reuse them across launches.

The project selector accepts private links from other running local dashboards. Each link opens its own project with its own access token. Only paste links you obtained directly from your own AgentMemory process. The selector never lists other projects in the database.

![Local dashboard with synthetic project decisions](assets/dashboard.png)

### Check which agents share memory

Skip **Quick start** on Overview or choose **View agents**. The browser remembers this choice for the current address. Reopen the guide from the book button in the header. **Agents** remains available in the sidebar.

Check the project, absolute worktree and SQLite path before copying anything. A named project opened with `--project` uses its name within that database and has no Git or MCP registration checks. For Git projects, **Refresh** reads the three project files again. No global client settings or account identifiers are requested.

| Status | What to do |
| --- | --- |
| Same memory | The saved launch settings match. Verify access in the client after reloading. |
| No local entry | Copy setup and run it in the indicated shell using the same AgentMemory installation. |
| Disabled | Inspect the disabled entry in the client. |
| Different worktree or database | Compare the intended scope before changing any registration. |
| Legacy launcher | Use the original installation to upgrade a matching older launcher. |
| Custom settings or Cannot verify | Review the file locally. The dashboard skips unsupported commands, invalid files, redirected paths and files larger than 256 KiB. |

**Check local MCP** starts the installed AgentMemory server in diagnostic mode and checks its tool list with a timeout. It skips scheduled backups and never launches commands from the registration. **Copy search prompt** gives you a read-only request for the client. Review the client's tool call to verify it used `memory_search`. Even a successful search with zero results confirms that the tool responded. A matching registration alone cannot verify client approval, sign-in or environment overrides.

### Review memory health

Open **Memory health** to inspect conflicts, similar pairs, Git evidence, archive suggestions, backups and database integrity. Select a finding to review its records. From the CLI, use `agentmemory health --json`. [Read the report and benchmark methodology](memory-health.md)

![Health report and conflict review](assets/memory-health.png)

### Extend the dashboard

Open **Plugins** to import and enable a [local TOML rule or template](plugins.md). Try [the evidence check](../examples/plugins/require-evidence.toml) to find decisions without source references. Plugins start disabled.

![Installed TOML plugins](assets/plugins.png)

The dashboard uses local SVG icons and the [Inter variable Latin font](../src/agentmemory/dashboard/Inter-OFL.txt) from Fontsource 5.3.2. It requires no external font requests or Node.js runtime.

### Start the server

Run this in your Git worktree with AgentMemory installed:

```sh
agentmemory dashboard
```

From an AgentMemory source checkout, use `uv run agentmemory dashboard`. The browser opens a private loopback link. Keep that link private and press Ctrl+C in the terminal to stop the server. Use `--no-open` to print the link, or `--db PATH --project NAME` to open an existing named project.

### Walk through a first decision in a disposable project

To try the dashboard without an MCP client or a Git repository, start in a fresh, unique temporary directory and keep an explicit database path and project name throughout.

**macOS / Linux (POSIX shell):**

```sh
demo_dir="$(mktemp -d)" && cd "$demo_dir"
agentmemory add \
  --db ./demo.sqlite3 \
  --project demo \
  --title "Use SQLite for local cache" \
  --body "Synthetic example: store cache rows in local SQLite instead of an external broker."
agentmemory dashboard --db ./demo.sqlite3 --project demo --no-open
```

**Windows (PowerShell):**

```powershell
$demoDir = Join-Path $env:TEMP ("agentmemory-demo-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $demoDir | Out-Null
Set-Location $demoDir
agentmemory add --db .\demo.sqlite3 --project demo --title "Use SQLite for local cache" --body "Synthetic example: store cache rows in local SQLite instead of an external broker."
agentmemory dashboard --db .\demo.sqlite3 --project demo --no-open
```

`agentmemory add` creates `./demo.sqlite3` and prints `Saved decision 1`. Opening the printed loopback link shows **Overview** and **Decisions** populated with **Use SQLite for local cache** (1 active decision), while **Git Intelligence** and MCP registration checks remain inactive because `--project demo` is a named project rather than a Git worktree.

Press **Ctrl+C** in the terminal to stop the dashboard server, then reopen the exact same database file under a different project name:

```sh
# macOS / Linux
agentmemory dashboard --db ./demo.sqlite3 --project sandbox --no-open
```

```powershell
# Windows (PowerShell)
agentmemory dashboard --db .\demo.sqlite3 --project sandbox --no-open
```

The **sandbox** dashboard opens with **0 active decisions** — the decision saved under `demo` is absent because AgentMemory isolates every project's records by `project_id` inside the shared SQLite file. Because both `demo` and `sandbox` are opened by logical `--project` name rather than a Git checkout, neither project collects Git history, worktree scans, or MCP usage counters.

When finished, leave and remove only the unique temporary directory you created:

```sh
# macOS / Linux
cd ~ && rm -rf "$demo_dir"
```

```powershell
# Windows (PowerShell)
Set-Location $HOME; Remove-Item -Recurse -Force $demoDir
```

Search decisions, inspect their revisions and source evidence, browse session checkpoints and compare conflicting decisions. You can add, archive and restore decisions. Refresh to load changes made by your agents. The dashboard reads the selected project's records into the browser and filters them locally.

Open an active decision and select **Edit decision** to change its title or text. **Save changes** preserves the previous version in history and keeps the Git evidence and conflict key/value. If another writer updated the record, copy your draft, refresh and reopen it before retrying.

In **Conflicts**, open a decision and compare the alternatives for its key. Confirm **Keep** to archive the listed alternatives together. This preserves their revisions and keeps decisions that agree with the selected value. Restore an alternative from **Archive** to undo its removal.

Open **Storage & Backups** in the sidebar to see per-project record counts and payload sizes. Choose **Create project backup** for a local SQLite snapshot. **Restore copy** creates a new database and shows its path. Open it with `agentmemory dashboard --db "<restored path>"` in the same worktree, adding the same `--project` for named projects. [Backup and restore guide](database-backup.md)

In **Storage & backups → Automatic backups**, choose Hourly, Daily or Weekly and select **Save schedule**. The dashboard or the MCP server for the same project must be running. The next launch catches up on a missed backup. AgentMemory keeps the latest seven automatic copies separately from manual backups. [Scheduling and retention](database-backup.md#automatic-project-backups)

### Project settings

Open **Settings** in the sidebar. **Save preferences** applies the following choices to this database path and project. Linked Git worktrees share preferences. A different clone or restored database path starts with its own defaults.

- **Archiving** sets the review age in days. Automatic archiving is off by default. Enable it to archive eligible decisions at that age on subsequent dashboard launches. Saving preferences never archives records immediately.
- **Dashboard search** matches an exact phrase or all terms in any order. Choose a default sort order for the record list. CLI and MCP retrieval are unchanged.
- **Privacy** keeps search text out of the browser address by default. Enabling it can expose queries in browser history and copied links. Turn off local MCP counters to stop future recording for this Git project. Existing totals remain available. The server environment override `AGENTMEMORY_USAGE=0` takes precedence.

Use **Save schedule** separately to update automatic backups. Both the Settings page and **Storage & backups** manage the same schedule. Preferences live in the local AgentMemory data directory in `preferences.sqlite3` and stay outside memory snapshots.

### Review old decisions

Open **Archive → Archive suggestions** to review eligible decisions, oldest first. The default threshold is 90 days. Select a decision to inspect its history before archiving it. Restore it from **Archive** to make it active again.

Age starts at creation and resets on an edit, an exact duplicate save or a restore. Reads and searches leave it unchanged. Decisions with an unknown age, a decision key, Git evidence (including earlier revisions) or any checkpoint reference stay protected. Pre-upgrade decisions remain undated until the next qualifying write.

Run `agentmemory cleanup --days 90` for a read-only preview. Add `--apply` to recheck eligibility under a write lock and archive the current matches together. This never permanently deletes records. Both commands support `--db` and `--project`.

For a single launch, run `agentmemory dashboard --auto-archive-days 180`. This overrides the saved startup policy once. The review list continues to use the saved threshold. The standalone cleanup command keeps its own 90-day default.

## Track MCP usage

Restart the AgentMemory MCP server after upgrading. Run `agentmemory dashboard` in the same Git worktree with the same database and open **Usage & Token Savings**. Choose today or the last 7, 30 or 90 UTC days. **Download CSV** exports the selected period by day and tool.

The report counts successful MCP calls and compares response text before and after context budgeting. Token estimates use four UTF-8 bytes per token. Actual tokenization and provider billing vary. Reporting starts with new calls. Set `AGENTMEMORY_USAGE=0` in the MCP server environment to disable collection. [Measurement and privacy details](MCP.md#usage-reports)

## Recall errors and related decisions

Open **Error Memory** in the dashboard to save an error and the solution that worked, or use the CLI:

```sh
agentmemory error-add --error "Database is locked" --solution "Close the second writer"
agentmemory error-search --query "locked"
agentmemory error-search --similar --query "SQLite busy at line 105"
agentmemory similar --id 1
```

Error memory is explicit and project-scoped. Repeating the same pair reuses its ID. Search checks all supplied words against the error and solution. Agents can use `error_store` and `error_search` over MCP.

Open an entry in **Error Memory** and choose **Edit error** or **Delete error**. If another session changed the entry, refresh and review the latest version first. Edits keep the ID and replace the previous text without revision history. Deletion requires confirmation and permanently removes the pair from the current database. Existing backups remain unchanged.

Use the ID returned by `error-search` to update either field or both. Only run the final command if you intend to delete the entry.

```sh
agentmemory error-update --id 1 --solution "Commit the open transaction before retrying"
agentmemory error-update --id 1 --error "SQLite database is locked"
agentmemory error-delete --id 1 --yes
```

For an unfamiliar message, open **Error Memory → Find similar** or pass `--similar`. This compares error messages by word overlap, ignoring common variable details such as line numbers, process IDs, ports and long hex addresses. Remaining numeric codes must agree. A score measures shared words, not the likelihood that the fix works. Opening a saved error also shows related solutions.

Open an active decision for up to five similar records. The score uses distinct words in the title and body, with case and Unicode normalization. Suggestions require two shared words and at least 70% Sørensen–Dice overlap. You decide whether to archive a record.

The dashboard's **Priority** order uses references in the last 20 project checkpoints. A reference earns 20 points in the latest checkpoint down to one in the oldest. Lexical, semantic and hybrid search give matching decisions a boost of up to three rank positions. Archived searches retain their original order.

## Export project decisions

In the dashboard, open **Decisions → Export** and choose Markdown or JSONL. The download includes eligible decisions from the entire project, even when a search filter is active. The dialog reports how many records were skipped. Enabled templates are available in the same dialog.

Run in a Git worktree, or pass `--project NAME` for a named project. Choose a new output path. The default format is Markdown.

```sh
agentmemory export --output decisions.md
agentmemory export --format jsonl --output decisions.jsonl
```

Only active decisions that pass the evidence and conflict checks are exported. The command reports how many need review. It creates no file when there are no eligible decisions. If a credential pattern is detected in a selected record, the entire export stops.

### Local export plugins

For a compact decision index, save this as `index.toml`:

```toml
version = 1
template = "[$id] $title"
```

Run `agentmemory export --plugin index.toml --output index.txt`. Each record supplies `$id`, `$title` and `$body`. Use `$$` for a literal dollar sign. The renderer adds a newline after each record. Version 1 templates use UTF-8 TOML up to 16 KiB and require an explicit path. The output is a plaintext snapshot. Use [database backup](database-backup.md) to preserve full history and checkpoints.
