# Memory health

Open **Memory health** in the local dashboard or run the CLI from a Git worktree.

```sh
agentmemory health
agentmemory health --json
agentmemory health --db ./memory.sqlite3 --project sample
```

![Memory health showing a conflict and links to two decisions](assets/memory-health.png)

The scan runs on demand. **Run again** takes a new snapshot. Refresh the main list after edits from another process. Open an affected ID to inspect its decision, compare alternatives or review the history before archiving. No scan changes records, runs repairs or creates a backup.

## Reading the results

| Check | What it means | Next action |
|---|---|---|
| Database integrity | SQLite integrity, foreign keys and required decision columns across the shared file | Stop writes on failure and inspect a restored copy |
| Conflicting decisions | Active choices with the same normalized key and different values, excluding unverifiable choices | Compare all alternatives before keeping one |
| Git evidence | Source content or Git history changed, or the checkout cannot be verified | Inspect the evidence in the original worktree |
| Similar pairs | Two distinct active decisions share at least two words and reach 70% Sørensen–Dice overlap | Review both before deciding whether to archive either |
| Archive suggestions | Eligible records exceed the configured age or meet it exactly | Inspect the rationale and earlier revisions |
| Project backups | Most recent local snapshot and schedule status | Inspect Storage & backups and test a restore |
| Custom rules | Enabled [health plugins](plugins.md) matched active decisions | Inspect the rule and its matching IDs |

Backups are checked by presence and schedule state. A detected file alone cannot prove recovery. Failure of an enabled backup is critical. Missing automatic snapshots, failed rotation or a schedule overdue by more than one polling interval trigger review. Disabled scheduling is informational.

## Automation

JSON version 1 includes `status`, `active` and `checks`. Each check has a stable code, severity, explanation, count and up to 50 examples. Examples contain decision IDs as strings, grouped in pairs for similarity. Backup count refers to available project copies. The CLI omits titles, bodies and file paths. Rule names and messages come from local plugins. Treat them as user-supplied text.

The overall status follows the first applicable row.

| Status | Meaning |
|---|---|
| `critical` | Database integrity or automatic backup failure |
| `needs_attention` | At least one warning |
| `unknown` | No active records or an incomplete check |
| `healthy` | No critical findings, warnings or incomplete checks |

A critical result returns exit code 1. Other completed reports return 0. Inspect individual checks for partial results even if a more severe issue takes precedence. Project resolution errors can stop the command before a report is available.

## Performance

Run `uv run python benchmarks/health.py`. On Windows with CPython 3.12.15 the synthetic fixture produced these single-run results. Each block of 20 records contains one similar pair. Timing includes SQLite checks, scanning and Python allocation tracing. Peak memory covers traced Python allocations.

| Decisions | Candidate pairs compared | Matches | Seconds | Peak MiB |
|---:|---:|---:|---:|---:|
| 100 | 5 | 5 | 0.015 | 0.29 |
| 1,000 | 50 | 50 | 0.112 | 3.00 |
| 10,000 | 500 | 500 | 1.134 | 29.01 |

Rare-token prefix indexing reduces candidate pairs on this fixture. Repeated language can produce many more candidates. Scanning stops at 250,000 candidate comparisons and reports partial coverage. Git evidence, custom rules, real text distributions and disk speed can substantially change timings.

### Multilingual similarity fixture

Run `uv run python benchmarks/health.py --fixture multilingual` to evaluate synthetic English and Turkish decisions containing accented characters (`ç`, `ğ`, `ı`, `İ`, `ö`, `ş`, `ü`, `é`), near duplicates, unrelated controls, and a cross-language control (not expected to match under lexical Dice similarity). Expected record ID pairs are fixed before running `analyze`; the JSON summary reports `complete`, `candidates`, `expected`, `matched`, `missed`, and `unexpected` pairs separately.

On macOS (arm64) with CPython 3.13.7, the 12-record multilingual fixture completed cleanly with `4` candidate comparisons, `4 / 4` expected pairs matched, `0` missed pairs, and `0` unexpected pairs.
