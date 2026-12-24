import importlib.util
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

    # Guardrail TP/FP/TN/FN counts, coverage, and precision/recall across dependency + boundary cases.
    guardrails = report["guardrails"]
    assert guardrails["total"] == 5
    assert guardrails["evaluated"] == 5
    assert guardrails["inconclusive"] == 0
    assert guardrails["inconclusive_positive"] == 0
    assert guardrails["inconclusive_negative"] == 0
    assert guardrails["coverage"] == 1.0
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


def _load_run_suite():
    spec = importlib.util.spec_from_file_location("benchmarks_run_suite", ROOT / "benchmarks" / "run_suite.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_guardrail_scoring_separates_positive_and_negative_inconclusive_and_reports_coverage():
    _score_guardrail_cases = _load_run_suite()._score_guardrail_cases

    labeled = [
        ("pos-hit", "pos_hit", True),
        ("neg-pass", "neg_pass", False),
        ("pos-unknown", "pos_unknown", True),
        ("pos-missing", "pos_missing", True),
        ("neg-unknown", "neg_unknown", False),
        ("neg-missing", "neg_missing", False),
    ]
    findings = {
        "pos-hit": "violation",
        "neg-pass": "pass",
        "pos-unknown": "unknown",
        "neg-unknown": "unknown",
        # pos-missing and neg-missing intentionally absent -> "missing"
    }
    scored = _score_guardrail_cases(labeled, findings)
    assert scored["total"] == 6
    assert scored["evaluated"] == 2
    assert scored["inconclusive"] == 4
    assert scored["inconclusive_positive"] == 2
    assert scored["inconclusive_negative"] == 2
    assert scored["coverage"] == round(2 / 6, 4)
    # Expected-negative unknown/missing must NOT fall into FN and reduce recall.
    assert scored["tp"] == 1
    assert scored["fp"] == 0
    assert scored["tn"] == 1
    assert scored["fn"] == 0
    assert scored["precision"] == 1.0
    assert scored["recall"] == 1.0

    by_rule = {c["rule"]: c for c in scored["cases"]}
    assert by_rule["pos-unknown"]["classification"] == "inconclusive"
    assert by_rule["pos-missing"]["classification"] == "inconclusive"
    assert by_rule["neg-unknown"]["classification"] == "inconclusive"
    assert by_rule["neg-missing"]["classification"] == "inconclusive"
    assert by_rule["neg-missing"]["actual_outcome"] == "missing"

    # When all expected-positive cases are inconclusive, coverage drops and recall is 0.0 (not 1.0).
    all_inc_pos = _score_guardrail_cases(
        [("p1", "p1", True), ("n1", "n1", False)],
        {"p1": "unknown", "n1": "pass"},
    )
    assert all_inc_pos["tp"] == 0
    assert all_inc_pos["fn"] == 0
    assert all_inc_pos["tn"] == 1
    assert all_inc_pos["inconclusive"] == 1
    assert all_inc_pos["inconclusive_positive"] == 1
    assert all_inc_pos["coverage"] == 0.5
    assert all_inc_pos["recall"] == 0.0
