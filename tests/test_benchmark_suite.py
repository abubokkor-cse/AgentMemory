import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_benchmark_suite_quick_mode_budgets_and_guardrail_metrics():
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
    assert "cold_ms" in report["git_scan"] and "cached_refresh_ms" in report["git_scan"]

    # Both file_preflight and staged diff_preflight report unbounded references and fit every budget.
    for section_name in ("file_preflight", "diff_preflight"):
        section = report["budgets"][section_name]
        assert section["reference_capped"] is False
        assert section["unbounded_bytes"] > 0
        by_budget = section["by_budget"]
        assert set(by_budget) == {"1024", "2048", "8192"}
        for key, entry in by_budget.items():
            budget = int(key)
            assert entry["budget_bytes"] == budget
            assert entry["used_bytes"] <= budget
            assert entry["fits_budget"] is True
            assert entry["unbounded_bytes"] == section["unbounded_bytes"]
            assert entry["saved_bytes"] == max(0, section["unbounded_bytes"] - entry["used_bytes"])

    # Guardrail TP/FP/TN/FN counts and derived precision/recall across dependency + boundary cases.
    guardrails = report["guardrails"]
    assert guardrails["tp"] == 2
    assert guardrails["fp"] == 0
    assert guardrails["tn"] == 3
    assert guardrails["fn"] == 0
    assert guardrails["precision"] == 1.0
    assert guardrails["recall"] == 1.0

    by_category = {case["category"]: case for case in guardrails["cases"]}
    assert by_category["dependency_positive"]["classification"] == "tp"
    assert by_category["cross_ecosystem_negative"]["classification"] == "tn"
    assert by_category["cross_package_negative"]["classification"] == "tn"
    assert by_category["boundary_positive"]["classification"] == "tp"
    assert by_category["boundary_negative"]["classification"] == "tn"
