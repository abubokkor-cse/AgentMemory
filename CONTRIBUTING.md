# Contributing to AgentMemory

Please follow the [code of conduct](CODE_OF_CONDUCT.md). Report sensitive issues through the [security policy](SECURITY.md).

## First contributions

Choose a small task, check for an existing pull request and comment on the issue with your approach. For example, [#31](https://github.com/emirhannavdar/AgentMemory/issues/31) asks for CLI help examples.

1. [Fork AgentMemory](https://github.com/emirhannavdar/AgentMemory/fork) into your own account. Replace `YOUR-USERNAME` below with your GitHub handle.
2. Clone your fork and create a branch.

```sh
git clone https://github.com/YOUR-USERNAME/AgentMemory.git
cd AgentMemory
git switch -c docs/setup-help
uv sync --locked --python 3.12
```

3. Make one focused change and run the checks in [Development](#development). For Git discovery, start with `uv run pytest tests/test_git_discovery.py -q`.
4. Inspect `git status --short`. Stage only intended files. For tracked edits use `git add -p`. Review with `git diff --cached`, then commit and push.

```sh
git commit -m "docs: add worktree examples to setup help"
git push -u origin docs/setup-help
```

5. Open a pull request from your branch to `emirhannavdar/AgentMemory:main`. Include a before/after example, test results and the issue number. Use `Closes #31` only if the change meets all its criteria. For UI work, use synthetic data and crop out the dashboard URL.

## Contribution map

Check the [open unassigned starter issues](https://github.com/emirhannavdar/AgentMemory/issues?q=is%3Aissue%20is%3Aopen%20no%3Aassignee%20label%3A%22good%20first%20issue%22) or the full [live issue list](https://github.com/emirhannavdar/AgentMemory/issues) for availability before starting. These effort estimates are suggestions.

| Effort | Area | Tasks |
| --- | --- | --- |
| First change | Docs and setup | [Record a first decision](https://github.com/emirhannavdar/AgentMemory/issues/29) · [`--uvx` setup and `--dry-run`](https://github.com/emirhannavdar/AgentMemory/issues/92) |
| First change | Dashboard UI | [Interactive Architecture graph](https://github.com/emirhannavdar/AgentMemory/issues/93) · [Global search 60-result limit hint](https://github.com/emirhannavdar/AgentMemory/issues/33) |
| Intermediate | Git parsers | [Python CLI command names](https://github.com/emirhannavdar/AgentMemory/issues/42) · [JavaScript dependency groups](https://github.com/emirhannavdar/AgentMemory/issues/43) · [Privacy-safe skip counts](https://github.com/emirhannavdar/AgentMemory/issues/44) · [JS/TS relative imports](https://github.com/emirhannavdar/AgentMemory/issues/67) |
| Advanced | Diffs, architecture & export | [Local diff preflight](https://github.com/emirhannavdar/AgentMemory/issues/86) · [Architecture scan diff](https://github.com/emirhannavdar/AgentMemory/issues/89) · [Portable memory export/import](https://github.com/emirhannavdar/AgentMemory/issues/91) |

To help with cross-OS or client verification, try the [Redis walkthrough](docs/redis-walkthrough.md) on macOS, Linux, Claude Code or Cursor and report any differences in [Discussion #69](https://github.com/emirhannavdar/AgentMemory/discussions/69). If you prefer feedback to a code change, [share a sanitized example](https://github.com/emirhannavdar/AgentMemory/discussions/52).

## Development

Use Git, uv and Python 3.12. Install the locked dependencies from a source checkout.

```text
uv sync --locked --python 3.12
uv run --locked --offline --no-sync pytest -q -rs
uv run --locked --offline --no-sync python scripts/check_clean_install.py
```

Core tests cover the CLI, SQLite storage, Git worktree isolation and the MCP stdio server. For changes to real model behavior, run the optional checks in the [CI guide](docs/ci.md). Use temporary Git worktrees, databases and synthetic credentials in fixtures.

Organize code by responsibility. Keep command and protocol handling separate from storage, Git logic and ranking. In a pull request, describe the user-visible behavior, the affected platforms and the checks you ran. Keep linked worktree and independent clone cases in mind when changing project identity or evidence checks.

When reporting a bug, include the AgentMemory revision, OS, reproduction steps and the relevant `agentmemory doctor` lines. Redact local paths, account details and any private decision content before posting.
