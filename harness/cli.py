"""Unified pure-stdlib CLI for schema validation, running evals, auditing, and baseline diffing."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from audit.decontaminate import audit_dataset_decontamination
from audit.pii_scanner import scan_jsonl_file
from audit.schema_validator import validate_jsonl_file
from baseline.regression_diff import compute_regression_report
from baseline.store import BaselineStore
from harness.runner import load_jsonl_cases, run_case


def _cmd_validate(args: argparse.Namespace) -> int:
    ok, results = validate_jsonl_file(args.dataset)
    for res in results:
        tag = "OK" if res.valid else "FAIL"
        print(f"[{tag}] line={res.line_number} id={res.case_id}")
        for err in res.errors:
            print(f"  ERROR: {err}")
    return 0 if ok else 1


def _cmd_audit(args: argparse.Namespace) -> int:
    pii_ok, pii_reports = scan_jsonl_file(args.dataset)
    decontam_ok, decontam_reports = audit_dataset_decontamination(
        target_path=args.dataset,
        reference_paths=args.refs,
        max_allowed_similarity=args.max_similarity,
        ngram_size=args.ngram_size,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "dataset": str(args.dataset),
                    "pii_passed": pii_ok,
                    "decontamination_passed": decontam_ok,
                    "overall_passed": pii_ok and decontam_ok,
                    "pii_findings": [
                        {
                            "case_id": r.case_id,
                            "line": r.line_number,
                            "passed": r.passed,
                            "findings": [
                                {"rule": f.rule, "path": f.path, "snippet": f.snippet}
                                for f in r.findings
                            ],
                        }
                        for r in pii_reports
                    ],
                    "decontamination": [
                        {
                            "case_id": r.case_id,
                            "line": r.line_number,
                            "passed": r.passed,
                            "max_ngram_similarity": r.max_ngram_similarity,
                            "exact_hash_match": r.exact_hash_match,
                            "sha256": r.canonical_sha256,
                            "matched_reference_ids": r.matched_reference_ids,
                        }
                        for r in decontam_reports
                    ],
                },
                indent=2,
            )
        )
    else:
        print(f"[PII] {'PASS' if pii_ok else 'FAIL'} ({len(pii_reports)} cases scanned)")
        for rep in pii_reports:
            if not rep.passed:
                print(f"  FAIL id={rep.case_id} line={rep.line_number} findings={len(rep.findings)}")
                for f in rep.findings:
                    print(f"    - {f.rule} @ {f.path}: {f.snippet!r}")

        print(
            f"[DECONTAM] {'PASS' if decontam_ok else 'FAIL'} "
            f"({len(decontam_reports)} cases checked, max_sim={args.max_similarity})"
        )
        for rep in decontam_reports:
            if not rep.passed:
                print(
                    f"  FAIL id={rep.case_id} line={rep.line_number} "
                    f"sim={rep.max_ngram_similarity:.4f} exact={rep.exact_hash_match}"
                )

    return 0 if (pii_ok and decontam_ok) else 1


def _cmd_run(args: argparse.Namespace) -> int:
    valid_ok, val_results = validate_jsonl_file(args.dataset)
    if not valid_ok:
        for res in val_results:
            for err in res.errors:
                print(f"SCHEMA ERROR: {err}", file=sys.stderr)
        return 1

    cases = load_jsonl_cases(args.dataset)
    results = [run_case(case) for case in cases]

    if args.record_run_id:
        store = BaselineStore(args.db)
        try:
            store.record_run(
                run_id=args.record_run_id,
                dataset_path=args.dataset,
                results=results,
                label=args.label,
            )
        finally:
            store.close()

    all_passed = all(r.passed for r in results)

    if args.json:
        print(
            json.dumps(
                {
                    "dataset": str(args.dataset),
                    "run_id": args.record_run_id,
                    "all_passed": all_passed,
                    "results": [
                        {
                            "case_id": r.case_id,
                            "slice": r.slice_name,
                            "passed": r.passed,
                            "score": r.weighted_score,
                            "threshold": r.pass_threshold,
                            "steps": len(r.calls),
                            "state_changes": len(r.state_diff),
                            "failure_reasons": r.failure_reasons,
                        }
                        for r in results
                    ],
                },
                indent=2,
            )
        )
    else:
        for r in results:
            tag = "PASS" if r.passed else "FAIL"
            print(
                f"[{tag}] {r.case_id} ({r.slice_name}) "
                f"score={r.weighted_score:.4f}/{r.pass_threshold:.4f} "
                f"steps={len(r.calls)} diffs={len(r.state_diff)}"
            )
            for reason in r.failure_reasons:
                print(f"  - {reason}")

    return 0 if all_passed else 1


def _cmd_diff(args: argparse.Namespace) -> int:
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
        gate = "FAIL (REGRESSION)" if report.has_regressions else "PASS"
        print(
            f"[{gate}] {report.baseline_run_id} -> {report.candidate_run_id} "
            f"regressed={len(report.regressed_cases)} recovered={len(report.recovered_cases)}"
        )
        for item in report.regressed_cases:
            print(
                f"  - {item.case_id} ({item.slice_name}): "
                f"{item.baseline_score} -> {item.candidate_score} (delta={item.score_delta})"
            )

    return 1 if report.has_regressions else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="saas-agent-eval",
        description="Pure-stdlib B2B SaaS agent evaluation CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate JSONL dataset schema.")
    p_val.add_argument("dataset", nargs="?", default="datasets/sample_v1.0.jsonl")
    p_val.set_defaults(func=_cmd_validate)

    p_aud = sub.add_parser("audit", help="Run PII and decontamination checks on a dataset.")
    p_aud.add_argument("dataset", nargs="?", default="datasets/sample_v1.0.jsonl")
    p_aud.add_argument("--refs", nargs="*", default=[])
    p_aud.add_argument("--max-similarity", type=float, default=0.35)
    p_aud.add_argument("--ngram-size", type=int, default=5)
    p_aud.add_argument("--json", action="store_true")
    p_aud.set_defaults(func=_cmd_audit)

    p_run = sub.add_parser("run", help="Execute evaluation scenarios against SandboxEnv.")
    p_run.add_argument("dataset", nargs="?", default="datasets/sample_v1.0.jsonl")
    p_run.add_argument("--record-run-id", default=None)
    p_run.add_argument("--label", default=None)
    p_run.add_argument("--db", default="baseline/eval_history.sqlite3")
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=_cmd_run)

    p_diff = sub.add_parser("diff", help="Compare baseline and candidate runs in SQLite.")
    p_diff.add_argument("baseline_run_id")
    p_diff.add_argument("candidate_run_id")
    p_diff.add_argument("--db", default="baseline/eval_history.sqlite3")
    p_diff.add_argument("--score-tolerance", type=float, default=0.0)
    p_diff.add_argument("--json", action="store_true")
    p_diff.set_defaults(func=_cmd_diff)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())