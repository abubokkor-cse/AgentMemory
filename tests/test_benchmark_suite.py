import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_benchmark_suite_quick_mode_and_guardrail_precision():
    proc = subprocess.run(
        [sys.executable, "-m", "benchmarks.run_suite", "--quick", "--json"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    report = json.loads(proc.stdout)
    assert report["mode"] == "quick"
    assert set(report["fts_latency_ms"]) == {"20", "50"}
    assert report["git_scan"]["cold_ms"] >= 0
    assert report["git_scan"]["cached_refresh_ms"] >= 0
    assert set(report["budgets"]) == {"1024", "2048", "8192"}
    assert report["guardrails"]["true_positive_npm_violation"] is True
    assert report["guardrails"]["true_negative_cross_ecosystem"] is True
    assert report["guardrails"]["precision"] == 1.0
