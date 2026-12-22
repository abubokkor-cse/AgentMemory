# Remove AgentMemory from a project

Close the project's coding-agent sessions first. Remove only the AgentMemory entry from the configuration used for that project.

With 0.4.0 or a source checkout, preview `agentmemory setup --client codex --remove --dry-run` in the target project. Omit `--dry-run` to remove the entry. Substitute the client you use. Setup preserves sibling servers and leaves the memory database in place.

| Client | Entry added by AgentMemory setup |
| --- | --- |
| Codex | The `[mcp_servers.agentmemory]` section in the target worktree's `.codex/config.toml` |
| VS Code | `servers.agentmemory` in the target worktree’s `.vscode/mcp.json` |
| Cursor | The `agentmemory` key inside `mcpServers` in the target worktree's `.cursor/mcp.json` |
| Claude Code | The `agentmemory` key inside `mcpServers` in the target worktree's `.mcp.json` |

Preserve other settings in the file. If you configured AgentMemory manually, remove it from the scope where you added it. Reopen the project and check that its AgentMemory tools are gone. To have the coding agent do this, ask it to remove only the project's AgentMemory MCP entry and preserve the database.

Keep the AgentMemory source checkout if any other worktree uses it. After removing all registrations that point to the checkout, you can remove its `.venv`. You can also remove the separate installation checkout once you have saved any local edits.

## Keep or remove local data

The local AgentMemory data folder also contains project preferences (`preferences.sqlite3`), imported TOML files (`plugins.sqlite3`), usage counters (`reports/usage.sqlite3`) and project snapshots with schedules under `backups/`. These can be shared across projects. Stop the dashboard and MCP clients before managing them.

When you remove an MCP entry or the installation environment, your SQLite memory and any model files stay in place. Use `agentmemory doctor` before uninstalling to identify the active database path. Note any explicit `--db` setting, since each worktree may be configured with a different path.

If you want to remove the database too, back it up first if you plan to retain the records. Close all clients using it and verify that the selected database is the one you want to remove. A shared database can contain multiple projects. Its SQLite companion files, if present, and separately stored backups are part of the data you may need to manage. Use [decision purge](decision-revisions.md#permanently-delete-a-decision) when you want to remove a single decision and retain the database. [Backup and restore](database-backup.md)

Semantic model files are separate from SQLite. Remove the model directory only when the installations that reference it no longer need it. The directory comes from `AGENTMEMORY_MODEL_DIR` or the default local model cache. [Model location](semantic-search.md#mcp)
