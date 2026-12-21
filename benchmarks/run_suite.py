"""Reproducible offline synthetic benchmark suite for AgentMemory."""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from agentmemory.dashboard.data import Dashboard
from agentmemory.git_intelligence.preflight.service import analyze as preflight_analyze
from agentmemory.git_intelligence.service import scan
from agentmemory.plugins import registry
from agentmemory.plugins.guardrails import evaluate_guardrails
from agentmemory.preferences import scope_key
from agentmemory.project import resolve_git_project
from agentmemory.storage import add_decision, initialize_storage, search_decisions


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


def _init_monorepo(root: Path, git_bin: str = "git") -> None:
    def git(*args: str) -> None:
        subprocess.run([git_bin, "-C", str(root), *args], check=True, capture_output=True)

    (root / "apps" / "api").mkdir(parents=True)
    (root / "apps" / "web").mkdir(parents=True)
    (root / "apps" / "api" / "pyproject.toml").write_text(
        '[project]\nname = "api"\ndependencies = ["httpx>=0.27"]\n', encoding="utf-8"
    )
    (root / "apps" / "api" / "service.py").write_text(
        "def run() -> int:\n    return 1\n", encoding="utf-8"
    )
    (root / "apps" / "web" / "package.json").write_text(
        json.dumps({"name": "web", "dependencies": {"redis": "^4.0.0"}}) + "\n", encoding="utf-8"
    )
    (root / "apps" / "web" / "index.ts").write_text(
        "export const ready = true;\n", encoding="utf-8"
    )
    git("init")
    git("config", "user.email", "bench@example.com")
    git("config", "user.name", "Bench")
    git("add", ".")
    git("commit", "-m", "seed monorepo")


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
            dash.write("add", dict(title="No Python Redis", body="Keep Redis out of apps/api."))

            t0 = time.perf_counter()
            scan(dash)
            cold_scan_ms = (time.perf_counter() - t0) * 1000.0

            t1 = time.perf_counter()
            scan(dash)
            refresh_scan_ms = (time.perf_counter() - t1) * 1000.0

            budget_metrics: dict[str, dict[str, int]] = {}
            full_payload = preflight_analyze(dash, "preflight", files=["apps/api/service.py"], budget=16384)
            full_bytes = len(json.dumps(full_payload, indent=2).encode("utf-8"))
            for budget in budgets:
                bounded = preflight_analyze(dash, "preflight", files=["apps/api/service.py"], budget=budget)
                used = len(json.dumps(bounded, indent=2).encode("utf-8"))
                saved = max(0, full_bytes - used)
                budget_metrics[str(budget)] = {
                    "used_bytes": used,
                    "full_bytes": full_bytes,
                    "saved_bytes": saved,
                    "est_tokens_saved": saved // 4,
                }

            scope = scope_key(db_path, git_scope)
            py_redis_rule = (
                'version = 2\nname = "no-py-redis"\ntype = "guardrail"\n'
                'description = "Block Redis in apps/api Python."\n'
                '[guardrail]\nkind = "dependency"\necosystem = "python"\n'
                'package = "apps/api"\ndependency = "redis"\n'
                'outcome = "violation"\nmessage = "Do not add redis to apps/api."\n'
            ).encode("utf-8")
            npm_redis_rule = (
                'version = 2\nname = "no-npm-redis"\ntype = "guardrail"\n'
                'description = "Flag Redis in apps/web npm."\n'
                '[guardrail]\nkind = "dependency"\necosystem = "javascript"\n'
                'package = "apps/web"\ndependency = "redis"\n'
                'outcome = "violation"\nmessage = "Do not ship redis in apps/web."\n'
            ).encode("utf-8")
            registry.change(scope, "install", data=py_redis_rule)
            registry.change(scope, "enable", "no-py-redis")
            registry.change(scope, "install", data=npm_redis_rule)
            registry.change(scope, "enable", "no-npm-redis")

            findings = {f["rule"]: f["outcome"] for f in evaluate_guardrails(dash, include_passing=True)}
            true_positive = findings.get("no-npm-redis") == "violation"
            true_negative = findings.get("no-py-redis") == "pass"
            precision = 1.0 if (true_positive and true_negative) else 0.0
            return {
                "git_scan": {
                    "cold_ms": round(cold_scan_ms, 3),
                    "cached_refresh_ms": round(refresh_scan_ms, 3),
                },
                "budgets": budget_metrics,
                "guardrails": {
                    "true_positive_npm_violation": true_positive,
                    "true_negative_cross_ecosystem": true_negative,
                    "precision": precision,
                },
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
