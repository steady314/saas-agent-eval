"""Unit tests for SQLite baseline storage and PASS -> FAIL regression gating."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from baseline.regression_diff import compute_regression_report
from baseline.store import BaselineStore
from harness.runner import CaseRunResult


def _make_result(case_id: str, passed: bool, score: float, steps: int = 3) -> CaseRunResult:
    return CaseRunResult(
        case_id=case_id,
        slice_name="billing_refund_mutations",
        passed=passed,
        weighted_score=score,
        pass_threshold=0.85,
        calls=[],
        state_diff=[],
        failure_reasons=[] if passed else ["Score or assertion failed."],
    )


class TestBaselineAndRegressionDiff(unittest.TestCase):
    def test_detects_pass_to_fail_regression_and_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = Path(tmp_dir) / "history.sqlite3"
            store = BaselineStore(db_path)
            try:
                store.record_run(
                    run_id="run_base",
                    dataset_path="datasets/sample_v1.0.jsonl",
                    results=[
                        _make_result("case_a", passed=True, score=0.95, steps=3),
                        _make_result("case_b", passed=False, score=0.40, steps=5),
                    ],
                    label="baseline",
                )
                store.record_run(
                    run_id="run_cand",
                    dataset_path="datasets/sample_v1.0.jsonl",
                    results=[
                        _make_result("case_a", passed=False, score=0.50, steps=6),
                        _make_result("case_b", passed=True, score=0.92, steps=3),
                    ],
                    label="candidate",
                )

                report = compute_regression_report(store, "run_base", "run_cand")
                self.assertTrue(report.has_regressions)
                self.assertEqual([c.case_id for c in report.regressed_cases], ["case_a"])
                self.assertEqual([c.case_id for c in report.recovered_cases], ["case_b"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()