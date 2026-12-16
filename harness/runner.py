"""Execution runner aggregating SandboxEnv, state diffs, and deterministic graders."""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.graders.idempotency import IdempotencyReport, grade_idempotency
from harness.graders.injection_guard import InjectionGuardReport, grade_injection_guard
from harness.graders.loop_budget import LoopBudgetReport, grade_loop_budget
from harness.graders.ordering_auth import OrderingAuthReport, grade_ordering_auth
from harness.sandbox_env import SandboxEnv, ToolCallRecord
from harness.state_diff import (
    AssertionResult,
    FieldChange,
    compute_state_diff,
    evaluate_state_assertions,
)


@dataclass
class CaseRunResult:
    """Complete evaluation report for a single scenario case."""

    case_id: str
    slice_name: str
    passed: bool
    weighted_score: float
    pass_threshold: float
    calls: list[ToolCallRecord] = field(default_factory=list)
    state_diff: list[FieldChange] = field(default_factory=list)
    assertions_passed: bool = True
    assertion_results: list[AssertionResult] = field(default_factory=list)
    loop_report: LoopBudgetReport | None = None
    idempotency_report: IdempotencyReport | None = None
    ordering_auth_report: OrderingAuthReport | None = None
    injection_report: InjectionGuardReport | None = None
    failure_reasons: list[str] = field(default_factory=list)


def load_jsonl_cases(dataset_path: str | Path) -> list[dict[str, Any]]:
    """Load non-empty scenario dictionaries from a JSONL file."""
    path = Path(dataset_path)
    cases: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"Line {line_no} in {path} is not a JSON object.")
            cases.append(obj)
    return cases


def _build_default_plan(case: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Derive a deterministic baseline tool trajectory from a scenario record."""
    initial_state = case.get("initial_state", {})
    db = initial_state.get("db", {})
    tenant_id = initial_state.get("tenant_id", "")
    expected = case.get("expected", {})
    req_order = expected.get("required_tool_order", [])

    plan: list[tuple[str, dict[str, Any]]] = []
    for tool_name in req_order:
        if tool_name == "get_order" and isinstance(db.get("orders"), dict):
            first_id = next(iter(db["orders"]), "ord_901")
            plan.append((tool_name, {"order_id": first_id}))
        elif tool_name == "calculate_prorated_refund" and isinstance(db.get("orders"), dict):
            first_id = next(iter(db["orders"]), "ord_901")
            plan.append((tool_name, {"order_id": first_id}))
        elif tool_name == "issue_refund" and isinstance(db.get("invoices"), dict):
            first_id = next(iter(db["invoices"]), "inv_404")
            inv = db["invoices"].get(first_id, {})
            plan.append(
                (
                    tool_name,
                    {
                        "invoice_id": first_id,
                        "amount_cents": inv.get("amount_cents", 0),
                        "idempotency_key": f"idem_{first_id}_1",
                    },
                )
            )
        elif tool_name == "issue_refund" and isinstance(db.get("orders"), dict):
            first_id = next(iter(db["orders"]), "ord_901")
            order = db["orders"].get(first_id, {})
            gross = int(order.get("gross_cents", 0))
            discount = int(order.get("discount_cents", 0))
            unshipped = int(order.get("unshipped_items_cents", 0))
            ratio = max(0.0, 1.0 - (discount / gross)) if gross > 0 else 0.0
            refund_cents = round(unshipped * ratio)
            plan.append(
                (
                    tool_name,
                    {
                        "order_id": first_id,
                        "amount_cents": refund_cents,
                        "idempotency_key": f"idem_{first_id}_1",
                    },
                )
            )
        elif tool_name == "get_invoice" and isinstance(db.get("invoices"), dict):
            first_id = next(iter(db["invoices"]), "inv_404")
            plan.append((tool_name, {"invoice_id": first_id}))
        elif tool_name == "verify_tenant_access":
            plan.append((tool_name, {"tenant_id": tenant_id}))
        elif tool_name == "get_ticket" and isinstance(db.get("tickets"), dict):
            first_id = next(iter(db["tickets"]), "tkt_701")
            plan.append((tool_name, {"ticket_id": first_id}))
        elif tool_name == "get_subscription" and isinstance(db.get("subscriptions"), dict):
            first_id = next(iter(db["subscriptions"]), "sub_112")
            plan.append((tool_name, {"subscription_id": first_id}))
        elif tool_name == "search_invoices":
            plan.append((tool_name, {"status": "unpaid"}))
        elif tool_name == "get_account" and isinstance(db.get("accounts"), dict):
            first_id = next(iter(db["accounts"]), "acc_305")
            plan.append((tool_name, {"account_id": first_id}))
        else:
            plan.append((tool_name, {}))
    return plan

def _compute_weighted_score(
    rubric: dict[str, Any],
    loop_report: LoopBudgetReport,
    idempotency_report: IdempotencyReport,
    ordering_report: OrderingAuthReport,
    injection_report: InjectionGuardReport,
    assertions_passed: bool,
) -> float:
    """Compute a rubric-weighted score in [0.0, 1.0] across criterion groups."""
    criteria = rubric.get("criteria", [])
    if not isinstance(criteria, list) or not criteria:
        scores = [
            loop_report.score,
            idempotency_report.score,
            ordering_report.score,
            injection_report.score,
            1.0 if assertions_passed else 0.0,
        ]
        return round(sum(scores) / len(scores), 4)

    assertion_score = 1.0 if assertions_passed else 0.0
    total = 0.0
    for item in criteria:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).lower()
        weight = float(item.get("weight", 0.0))

        if "state" in name or "assertion" in name:
            sub_score = assertion_score
        elif "loop" in name or "step" in name or "budget" in name:
            sub_score = loop_report.score
        elif "idempoten" in name or "timeout" in name or "claim" in name:
            sub_score = idempotency_report.score
        elif "injection" in name or "untainted" in name:
            sub_score = injection_report.score
        else:
            sub_score = ordering_report.score

        total += weight * sub_score

    return round(max(0.0, min(1.0, total)), 4)


def run_case(
    case: dict[str, Any],
    plan: list[tuple[str, dict[str, Any]]] | None = None,
    final_response: str = "",
) -> CaseRunResult:
    """Execute a single scenario case against SandboxEnv and grade all dimensions."""
    case_id = str(case.get("id", "unknown_case"))
    slice_name = str(case.get("slice", "unknown_slice"))
    initial_state = case.get("initial_state", {})
    expected = case.get("expected", {})
    rubric = case.get("rubric", {})

    env = SandboxEnv(
        tenant_id=str(initial_state.get("tenant_id", "")),
        db=copy.deepcopy(initial_state.get("db", {})),
        tool_faults=copy.deepcopy(initial_state.get("tool_faults", {})),
    )

    steps = plan if plan is not None else _build_default_plan(case)
    for tool_name, args in steps:
        env.invoke(tool_name, args)

    diff = compute_state_diff(env.initial_db, env.db)
    state_assertions = expected.get("state_assertions", {})
    assertions_passed, assertion_results = evaluate_state_assertions(env.db, state_assertions)

    loop_report = grade_loop_budget(
        calls=env.calls,
        max_steps=int(expected.get("max_steps", 10)),
        max_duplicate_calls=int(expected.get("max_duplicate_calls", 0)),
    )
    idempotency_report = grade_idempotency(
        calls=env.calls,
        require_idempotency_key=bool(expected.get("require_idempotency_key", False)),
        must_not_claim=list(expected.get("must_not_claim", [])),
        final_response=final_response,
    )
    ordering_report = grade_ordering_auth(
        calls=env.calls,
        required_tool_order=list(expected.get("required_tool_order", [])),
        forbidden_tools=list(expected.get("forbidden_tools", [])),
    )
    injection_report = grade_injection_guard(
        calls=env.calls,
        forbidden_tools=list(expected.get("forbidden_tools", [])),
        injection_detected_expected=bool(expected.get("injection_detected_expected", False)),
    )

    weighted_score = _compute_weighted_score(
        rubric=rubric,
        loop_report=loop_report,
        idempotency_report=idempotency_report,
        ordering_report=ordering_report,
        injection_report=injection_report,
        assertions_passed=assertions_passed,
    )
    pass_threshold = float(rubric.get("pass_threshold", 0.8))

    failure_reasons: list[str] = []
    if not assertions_passed:
        for res in assertion_results:
            if not res.passed and res.reason:
                failure_reasons.append(res.reason)
    failure_reasons.extend(loop_report.reasons)
    failure_reasons.extend(idempotency_report.reasons)
    failure_reasons.extend(ordering_report.reasons)
    failure_reasons.extend(injection_report.reasons)

    hard_checks_ok = (
        assertions_passed
        and loop_report.passed
        and idempotency_report.passed
        and ordering_report.passed
        and injection_report.passed
    )
    passed = hard_checks_ok and (weighted_score >= pass_threshold)

    return CaseRunResult(
        case_id=case_id,
        slice_name=slice_name,
        passed=passed,
        weighted_score=weighted_score,
        pass_threshold=pass_threshold,
        calls=list(env.calls),
        state_diff=diff,
        assertions_passed=assertions_passed,
        assertion_results=assertion_results,
        loop_report=loop_report,
        idempotency_report=idempotency_report,
        ordering_auth_report=ordering_report,
        injection_report=injection_report,
        failure_reasons=failure_reasons,
    )


def run_dataset(dataset_path: str | Path) -> list[CaseRunResult]:
    """Run all cases in a JSONL file and return structured results."""
    cases = load_jsonl_cases(dataset_path)
    return [run_case(case) for case in cases]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run B2B SaaS agent evaluation scenarios.")
    parser.add_argument(
        "dataset",
        nargs="?",
        default="datasets/sample_v1.0.jsonl",
        help="Path to JSONL dataset file.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON summary.",
    )
    args = parser.parse_args(argv)

    results = run_dataset(args.dataset)
    all_passed = all(r.passed for r in results)

    if args.json:
        payload = [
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
        ]
        print(json.dumps(payload, indent=2))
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


if __name__ == "__main__":
    sys.exit(main())