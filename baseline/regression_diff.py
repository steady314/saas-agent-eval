"""Regression diffing between a baseline run and a candidate evaluation run."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field

from baseline.store import BaselineStore, StoredCaseResult


@dataclass
class CaseRegressionDelta:
    """Comparison of one case between baseline and candidate runs."""

    case_id: str
    slice_name: str
    status: str  # "regressed" | "recovered" | "unchanged_pass" | "unchanged_fail" | "added" | "removed"
    baseline_passed: bool | None
    candidate_passed: bool | None
    baseline_score: float | None
    candidate_score: float | None
    score_delta: float | None
    step_delta: int | None
    failure_reasons: list[str] = field(default_factory=list)


@dataclass
class RegressionReport:
    """Aggregated regression report suitable for CI release gating."""

    baseline_run_id: str
    candidate_run_id: str
    has_regressions: bool
    regressed_cases: list[CaseRegressionDelta] = field(default_factory=list)
    recovered_cases: list[CaseRegressionDelta] = field(default_factory=list)
    deltas: list[CaseRegressionDelta] = field(default_factory=list)


def compute_regression_report(
    store: BaselineStore,
    baseline_run_id: str,
    candidate_run_id: str,
    score_drop_tolerance: float = 0.0,
) -> RegressionReport:
    """Compare candidate_run_id against baseline_run_id and flag PASS -> FAIL flips."""
    base_map = store.get_run_results(baseline_run_id)
    cand_map = store.get_run_results(candidate_run_id)

    all_ids = sorted(set(base_map.keys()) | set(cand_map.keys()))
    deltas: list[CaseRegressionDelta] = []
    regressed: list[CaseRegressionDelta] = []
    recovered: list[CaseRegressionDelta] = []

    for case_id in all_ids:
        base_item: StoredCaseResult | None = base_map.get(case_id)
        cand_item: StoredCaseResult | None = cand_map.get(case_id)

        if base_item is not None and cand_item is None:
            entry = CaseRegressionDelta(
                case_id=case_id,
                slice_name=base_item.slice_name,
                status="removed",
                baseline_passed=base_item.passed,
                candidate_passed=None,
                baseline_score=base_item.score,
                candidate_score=None,
                score_delta=None,
                step_delta=None,
                failure_reasons=["Case present in baseline missing from candidate run."],
            )
            deltas.append(entry)
            continue

        if base_item is None and cand_item is not None:
            entry = CaseRegressionDelta(
                case_id=case_id,
                slice_name=cand_item.slice_name,
                status="added",
                baseline_passed=None,
                candidate_passed=cand_item.passed,
                baseline_score=None,
                candidate_score=cand_item.score,
                score_delta=None,
                step_delta=None,
                failure_reasons=list(cand_item.failure_reasons),
            )
            deltas.append(entry)
            continue

        assert base_item is not None and cand_item is not None
        score_delta = round(cand_item.score - base_item.score, 4)
        step_delta = cand_item.steps - base_item.steps

        passed_to_failed = base_item.passed and (not cand_item.passed)
        failed_to_passed = (not base_item.passed) and cand_item.passed
        score_regressed = score_delta < -abs(score_drop_tolerance)

        if passed_to_failed:
            status = "regressed"
        elif failed_to_passed:
            status = "recovered"
        elif cand_item.passed:
            status = "unchanged_pass"
        else:
            status = "unchanged_fail"

        entry = CaseRegressionDelta(
            case_id=case_id,
            slice_name=cand_item.slice_name,
            status=status,
            baseline_passed=base_item.passed,
            candidate_passed=cand_item.passed,
            baseline_score=base_item.score,
            candidate_score=cand_item.score,
            score_delta=score_delta,
            step_delta=step_delta,
            failure_reasons=list(cand_item.failure_reasons),
        )
        deltas.append(entry)

        if passed_to_failed or (base_item.passed and score_regressed):
            regressed.append(entry)
        elif failed_to_passed:
            recovered.append(entry)

    return RegressionReport(
        baseline_run_id=baseline_run_id,
        candidate_run_id=candidate_run_id,
        has_regressions=len(regressed) > 0,
        regressed_cases=regressed,
        recovered_cases=recovered,
        deltas=deltas,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare a candidate run against a baseline run in SQLite."
    )
    parser.add_argument("baseline_run_id", help="Baseline run identifier.")
    parser.add_argument("candidate_run_id", help="Candidate run identifier.")
    parser.add_argument(
        "--db",
        default="baseline/eval_history.sqlite3",
        help="Path to SQLite baseline database.",
    )
    parser.add_argument(
        "--score-tolerance",
        type=float,
        default=0.0,
        help="Allowed score drop on passing cases before flagging regression.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON report.",
    )
    args = parser.parse_args(argv)

    store = BaselineStore(args.db)
    try:
        report = compute_regression_report(
            store=store,
            baseline_run_id=args.baseline_run_id,
            candidate_run_id=args.candidate_run_id,
            score_drop_tolerance=args.score_tolerance,
        )
    finally:
        store.close()

    if args.json:
        print(
            json.dumps(
                {
                    "baseline_run_id": report.baseline_run_id,
                    "candidate_run_id": report.candidate_run_id,
                    "has_regressions": report.has_regressions,
                    "regressed_count": len(report.regressed_cases),
                    "recovered_count": len(report.recovered_cases),
                    "regressed_cases": [
                        {
                            "case_id": c.case_id,
                            "slice": c.slice_name,
                            "baseline_score": c.baseline_score,
                            "candidate_score": c.candidate_score,
                            "score_delta": c.score_delta,
                            "failure_reasons": c.failure_reasons,
                        }
                        for c in report.regressed_cases
                    ],
                },
                indent=2,
            )
        )
    else:
        gate_label = "FAIL (REGRESSION DETECTED)" if report.has_regressions else "PASS (NO REGRESSIONS)"
        print(
            f"[{gate_label}] baseline={report.baseline_run_id} -> candidate={report.candidate_run_id} "
            f"regressed={len(report.regressed_cases)} recovered={len(report.recovered_cases)}"
        )
        for item in report.regressed_cases:
            print(
                f"  - REGRESSED {item.case_id} ({item.slice_name}): "
                f"score {item.baseline_score} -> {item.candidate_score} (delta={item.score_delta})"
            )
            for reason in item.failure_reasons:
                print(f"      reason: {reason}")

    return 1 if report.has_regressions else 0


if __name__ == "__main__":
    sys.exit(main())