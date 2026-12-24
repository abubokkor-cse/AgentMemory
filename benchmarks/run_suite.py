"""Reproducible offline synthetic benchmark suite for AgentMemory.

Measures FTS5 search latency, Git Intelligence cold vs cached scan latency,
context byte-budget savings across both file preflight and staged diff
preflight (against unbounded references), and decision guardrail TP/FP/TN/FN
precision and recall on labeled dependency and boundary rules.

Invocation examples:
    uv run python -m benchmarks.run_suite --json
    uv run python -m benchmarks.run_suite --quick --json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from agentmemory.dashboard.data import Dashboard
from agentmemory.git_intelligence.preflight.diff_service import analyze_diff
from agentmemory.git_intelligence.preflight.service import analyze as preflight_analyze
from agentmemory.git_intelligence.service import scan
from agentmemory.plugins import registry
from agentmemory.plugins.guardrails import evaluate_guardrails
from agentmemory.preferences import scope_key
from agentmemory.project import resolve_git_project
from agentmemory.storage import add_decision, initialize_storage, search_decisions


def _utf8_bytes(payload: dict) -> int:
    return len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))


def _bench_fts(counts: tuple[int, ...]) -> dict[str, dict[str, float]]:
    results: dict[str, dict[str, float]] = {}
    for count in counts:
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp).resolve() / "fts.sqlite3"
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            initialize_storage(conn)
            try:
                for i in range(count):
                    add_decision(
                        conn,
                        project_id="bench-project",
                        title=f"Decision {i}: adopt module-{i % 17} caching strategy",
                        body=f"Benchmark body for component-{i % 23} and token-{i % 9} latency rule.",
                    )
                t0 = time.perf_counter()
                search_decisions(conn, project_id="bench-project", query="caching latency", limit=10)
                cold_ms = (time.perf_counter() - t0) * 1000.0

                warm_runs = []
                for _ in range(5):
                    t1 = time.perf_counter()
                    search_decisions(conn, project_id="bench-project", query="caching latency", limit=10)
                    warm_runs.append((time.perf_counter() - t1) * 1000.0)
                warm_runs.sort()
                results[str(count)] = {
                    "cold_ms": round(cold_ms, 3),
                    "warm_median_ms": round(warm_runs[len(warm_runs) // 2], 3),
                }
            finally:
                conn.close()
    return results


def _git(root: Path, *args: str, git_bin: str = "git") -> None:
    subprocess.run([git_bin, "-C", str(root), *args], check=True, capture_output=True)


def _init_monorepo(root: Path) -> None:
    (root / "apps" / "api").mkdir(parents=True)
    (root / "apps" / "web").mkdir(parents=True)
    (root / "apps" / "worker").mkdir(parents=True)
    (root / "src" / "ui").mkdir(parents=True)
    (root / "src" / "db").mkdir(parents=True)

    (root / "apps" / "api" / "pyproject.toml").write_text(
        '[project]\nname = "api"\ndependencies = ["httpx>=0.27"]\n', encoding="utf-8"
    )
    (root / "apps" / "api" / "helpers.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "apps" / "api" / "service.py").write_text(
        "from apps.api import helpers\n\ndef run() -> int:\n    return helpers.VALUE\n",
        encoding="utf-8",
    )
    (root / "apps" / "web" / "package.json").write_text(
        json.dumps({"name": "web", "dependencies": {"redis": "^4.0.0"}}) + "\n", encoding="utf-8"
    )
    (root / "apps" / "web" / "index.ts").write_text("export const ready = true;\n", encoding="utf-8")
    (root / "apps" / "worker" / "package.json").write_text(
        json.dumps({"name": "worker", "dependencies": {"lodash": "^4.17.21"}}) + "\n", encoding="utf-8"
    )
    (root / "apps" / "worker" / "job.ts").write_text("export const jobs = 1;\n", encoding="utf-8")

    (root / "src" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "ui" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "db" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "db" / "store.py").write_text("ROWS = 1\n", encoding="utf-8")
    (root / "src" / "ui" / "view.py").write_text(
        "from src.db import store\n\ndef render() -> int:\n    return store.ROWS\n",
        encoding="utf-8",
    )

    _git(root, "init")
    _git(root, "config", "user.email", "bench@example.com")
    _git(root, "config", "user.name", "Bench")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "feat: seed synthetic monorepo")

    # Second commit adds co-change/fix history so preflight payloads are realistic and non-trivial.
    (root / "apps" / "api" / "helpers.py").write_text("VALUE = 2\n", encoding="utf-8")
    (root / "apps" / "api" / "service.py").write_text(
        "from apps.api import helpers\n\ndef run() -> int:\n    return helpers.VALUE + 1\n",
        encoding="utf-8",
    )
    _git(root, "add", "apps/api/helpers.py", "apps/api/service.py")
    _git(root, "commit", "-m", "fix(api): adjust service helper value")


def _measure_budget_series(unbounded_payload: dict, run_bounded, budgets: tuple[int, ...]) -> dict:
    unbounded_bytes = _utf8_bytes(unbounded_payload)
    entries: dict[str, dict[str, int | bool]] = {}
    for budget in budgets:
        bounded = run_bounded(budget)
        used = _utf8_bytes(bounded)
        saved = max(0, unbounded_bytes - used)
        entries[str(budget)] = {
            "budget_bytes": budget,
            "used_bytes": used,
            "fits_budget": used <= budget,
            "unbounded_bytes": unbounded_bytes,
            "saved_bytes": saved,
            "est_tokens_saved": saved // 4,
        }
    return {
        "reference_capped": False,
        "unbounded_bytes": unbounded_bytes,
        "by_budget": entries,
    }


def _score_guardrail_cases(
    labeled_cases: list[tuple[str, str, bool]], findings: dict[str, str]
) -> dict:
    """Score labeled guardrail outcomes, separating inconclusive results from TP/FP/TN/FN."""
    tp = fp = tn = fn = 0
    inconclusive = inconclusive_positive = inconclusive_negative = 0
    cases = []
    for name, category, expected_positive in labeled_cases:
        outcome = findings.get(name, "missing")
        if outcome in ("violation", "review_required"):
            if expected_positive:
                tp += 1
                classification = "tp"
            else:
                fp += 1
                classification = "fp"
        elif outcome == "pass":
            if expected_positive:
                fn += 1
                classification = "fn"
            else:
                tn += 1
                classification = "tn"
        else:
            inconclusive += 1
            if expected_positive:
                inconclusive_positive += 1
            else:
                inconclusive_negative += 1
            classification = "inconclusive"
        cases.append(
            {
                "rule": name,
                "category": category,
                "expected_positive": expected_positive,
                "actual_outcome": outcome,
                "classification": classification,
            }
        )
    total = len(labeled_cases)
    evaluated = tp + fp + tn + fn
    coverage = round(evaluated / total, 4) if total else 0.0
    precision = round(tp / (tp + fp), 4) if (tp + fp) else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) else 0.0
    return {
        "total": total,
        "evaluated": evaluated,
        "inconclusive": inconclusive,
        "inconclusive_positive": inconclusive_positive,
        "inconclusive_negative": inconclusive_negative,
        "coverage": coverage,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "cases": cases,
    }


def _bench_git_budgets_and_guardrails(budgets: tuple[int, ...]) -> dict:
    orig_registry_path = registry.registry_path
    with TemporaryDirectory() as tmp:
        tmp_path = Path(tmp).resolve()
        repo = tmp_path / "repo"
        repo.mkdir()
        _init_monorepo(repo)
        db_path = tmp_path / "memory.db"
        registry.registry_path = lambda: tmp_path / "plugins.db"
        try:
            git_scope = resolve_git_project(repo)
            dash = Dashboard(repo, git_scope, db_path)
            dash.write(
                "add",
                dict(
                    title="Keep Redis out of Python API service",
                    body="Use local SQLite in apps/api and avoid adding Redis dependencies.",
                    evidence_paths=["apps/api/service.py", "apps/api/pyproject.toml"],
                ),
            )
            dash.write(
                "add",
                dict(
                    title="Isolate UI layer from DB internals",
                    body="Modules under src/ui must not import directly from src/db.",
                    evidence_paths=["src/ui/view.py", "src/db/store.py"],
                ),
            )

            t0 = time.perf_counter()
            scan(dash)
            cold_scan_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            scan(dash)
            refresh_scan_ms = (time.perf_counter() - t1) * 1000.0

            scope = scope_key(db_path, git_scope)
            labeled_rules = [
                (
                    "no-npm-redis-web",
                    "dependency_positive",
                    True,
                    (
                        'version = 2\nname = "no-npm-redis-web"\ntype = "guardrail"\n'
                        'description = "Flag Redis in apps/web npm."\n'
                        '[guardrail]\nkind = "dependency"\necosystem = "javascript"\n'
                        'package = "apps/web"\ndependency = "redis"\n'
                        'outcome = "violation"\nmessage = "Do not ship redis in apps/web."\n'
                    ),
                ),
                (
                    "no-py-redis",
                    "cross_ecosystem_negative",
                    False,
                    (
                        'version = 2\nname = "no-py-redis"\ntype = "guardrail"\n'
                        'description = "Block Redis in Python manifests."\n'
                        '[guardrail]\nkind = "dependency"\necosystem = "python"\n'
                        'dependency = "redis"\n'
                        'outcome = "violation"\nmessage = "Do not add redis to Python manifests."\n'
                    ),
                ),
                (
                    "no-npm-redis-worker",
                    "cross_package_negative",
                    False,
                    (
                        'version = 2\nname = "no-npm-redis-worker"\ntype = "guardrail"\n'
                        'description = "Block Redis in apps/worker npm."\n'
                        '[guardrail]\nkind = "dependency"\necosystem = "javascript"\n'
                        'package = "apps/worker"\ndependency = "redis"\n'
                        'outcome = "violation"\nmessage = "Do not add redis to apps/worker."\n'
                    ),
                ),
                (
                    "no-ui-db-boundary",
                    "boundary_positive",
                    True,
                    (
                        'version = 2\nname = "no-ui-db-boundary"\ntype = "guardrail"\n'
                        'description = "Block src/ui importing src/db directly."\n'
                        '[guardrail]\nkind = "boundary"\nscope = "module"\n'
                        'source = "src/ui/**"\ntarget = "src/db/**"\n'
                        'outcome = "violation"\nmessage = "UI must not import DB directly."\n'
                    ),
                ),
                (
                    "no-api-db-boundary",
                    "boundary_negative",
                    False,
                    (
                        'version = 2\nname = "no-api-db-boundary"\ntype = "guardrail"\n'
                        'description = "Block apps/api importing src/db directly."\n'
                        '[guardrail]\nkind = "boundary"\nscope = "module"\n'
                        'source = "apps/api/**"\ntarget = "src/db/**"\n'
                        'outcome = "violation"\nmessage = "API must not import src/db directly."\n'
                    ),
                ),
            ]
            for name, _category, _expected, toml_text in labeled_rules:
                registry.change(scope, "install", data=toml_text.encode("utf-8"))
                registry.change(scope, "enable", name)

            findings = {f["rule"]: f["outcome"] for f in evaluate_guardrails(dash, include_passing=True)}
            guardrails_report = _score_guardrail_cases(
                [(name, category, expected_positive) for name, category, expected_positive, _toml in labeled_rules],
                findings,
            )

            # Measure file preflight against an unbounded reference (budget=None).
            preflight_files = ["apps/api/service.py", "src/ui/view.py"]
            file_unbounded = preflight_analyze(dash, "preflight", files=preflight_files, budget=None)
            file_budgets = _measure_budget_series(
                file_unbounded,
                lambda b: preflight_analyze(dash, "preflight", files=preflight_files, budget=b),
                budgets,
            )

            # Stage a real multi-file change and measure diff preflight against an unbounded reference.
            (repo / "apps" / "api" / "service.py").write_text(
                "from apps.api import helpers\n\ndef run() -> int:\n    return helpers.VALUE + 2\n",
                encoding="utf-8",
            )
            (repo / "apps" / "api" / "pyproject.toml").write_text(
                '[project]\nname = "api"\ndependencies = ["httpx>=0.27", "click>=8.1"]\n',
                encoding="utf-8",
            )
            (repo / "src" / "ui" / "view.py").write_text(
                "from src.db import store\n\ndef render() -> int:\n    return store.ROWS + 1\n",
                encoding="utf-8",
            )
            _git(repo, "add", "apps/api/service.py", "apps/api/pyproject.toml", "src/ui/view.py")
            diff_unbounded = analyze_diff(dash, target="staged", budget=None)
            diff_budgets = _measure_budget_series(
                diff_unbounded,
                lambda b: analyze_diff(dash, target="staged", budget=b),
                budgets,
            )

            return {
                "git_scan": {
                    "cold_ms": round(cold_scan_ms, 3),
                    "cached_refresh_ms": round(refresh_scan_ms, 3),
                },
                "budgets": {
                    "file_preflight": file_budgets,
                    "diff_preflight": diff_budgets,
                },
                "guardrails": guardrails_report,
            }
        finally:
            registry.registry_path = orig_registry_path


def run_suite(*, quick: bool = False) -> dict:
    """Run the synthetic offline benchmark suite and return structured JSON metrics."""
    counts = (20, 50) if quick else (100, 1000, 5000)
    budgets = (1024, 2048, 8192)
    git_section = _bench_git_budgets_and_guardrails(budgets)
    return {
        "mode": "quick" if quick else "full",
        "fts_latency_ms": _bench_fts(counts),
        **git_section,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run AgentMemory synthetic offline benchmarks.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON metrics.")
    parser.add_argument("--quick", action="store_true", help="Use smaller synthetic sizes for smoke tests.")
    args = parser.parse_args(argv)
    report = run_suite(quick=args.quick)
    print(json.dumps(report, indent=2 if not args.json else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
