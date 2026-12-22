# First run with AgentMemory 0.4.0

## See a reverted dependency

From the AgentMemory source checkout with Git, uv and Python 3.12+ available, run

```sh
uv run --locked agentmemory demo
uv run --locked agentmemory demo --dashboard
```

With the 0.4.0 CLI installed, omit `uv run --locked`. After publication, the one-shot command is
`uvx --from agentmemory-local==0.4.0 agentmemory demo --dashboard`.

The command creates three real commits in a temporary Git repository. It adds Redis, reverts it, links an example decision to the revert and stages the same dependency again. Preflight must find the original removal and its linked decision. Commit IDs vary. The example rationale comes from the synthetic decision. Git alone cannot tell you why Redis was removed.

In the Dashboard, open **Review Git history** and select **Timeline** to inspect the revert. Return to **Overview** and choose **View decision**. The startup finding describes the staged change at launch. Use **Quick start** to reopen the guide. No Redis service, model download or coding agent is required.

Use `--dashboard --no-open` to print a private loopback link without launching a browser. Keep the link private. Stop with Ctrl+C. The demo uses a separate profile and SQLite file, ignores `AGENTMEMORY_DB`, and discards the temporary directory on normal exit. Forced process termination can leave temporary files behind.

## Check a real project

Run these commands from the target Git worktree using the installed CLI.

```sh
agentmemory status --json
agentmemory git scan --dry-run
agentmemory git scan
agentmemory doctor --mcp
```

Use the same `--db` on every command if you use a custom store. Status reads local health, active decision counts, evidence reviews, conflicts, errors, checkpoints, saved scan state and registration states. `scanned_commits` is the saved window, not the full Git history. A stale scan requires a refresh. Status does not scan history, start clients, write memory or print decision bodies. JSON includes the project name. Review it before sharing.

For a named project, run `agentmemory status --project example`. Named projects have no worktree registrations or Git scan. For Git projects, `matched` means the local launch settings match. Verify a live connection by asking the client to search for a known decision in a fresh session.

## Upgrade an isolated uvx registration

After installing the published version, preview the change in each registered worktree.

```sh
agentmemory setup --client codex --uvx --upgrade --dry-run
agentmemory setup --client codex --uvx --upgrade
```

Replace `codex` with `claude`, `cursor` or `vscode` as needed. Only a recognized older isolated uvx pin is replaced. The original `--db` is kept even when omitted. A different explicit database, tracked file, ambiguous pin, disabled entry, custom command or redirected configuration stops the upgrade. Inspect such entries locally. Never paste credentials into a support report.

This updates a configuration file only. Restart the client and verify a real tool call. The client may need network access to fetch the new package on first launch. Python registrations without uvx use their installed environment and do not need a pin change.
