"""Grader for step ceilings, duplicate tool invocations, and stalled retry loops."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from harness.sandbox_env import ToolCallRecord


@dataclass
class LoopBudgetReport:
    """Deterministic evaluation result for step and loop discipline."""

    passed: bool
    score: float
    total_steps: int
    max_steps: int
    duplicate_calls: int
    max_duplicate_calls: int
    reasons: list[str] = field(default_factory=list)


def _canonical_signature(call: ToolCallRecord) -> str:
    """Build a deterministic signature of tool name and normalized arguments."""
    try:
        normalized_args = json.dumps(call.args, sort_keys=True, separators=(",", ":"))
    except TypeError:
        normalized_args = str(call.args)
    return f"{call.tool}:{normalized_args}"


def grade_loop_budget(
    calls: list[ToolCallRecord],
    max_steps: int,
    max_duplicate_calls: int = 0,
) -> LoopBudgetReport:
    """Evaluate whether an agent stayed within step and duplicate-call limits."""
    total_steps = len(calls)
    seen_signatures: dict[str, int] = {}
    duplicate_calls = 0

    for call in calls:
        sig = _canonical_signature(call)
        prev_count = seen_signatures.get(sig, 0)
        if prev_count > 0:
            duplicate_calls += 1
        seen_signatures[sig] = prev_count + 1

    reasons: list[str] = []
    penalties = 0.0

    if total_steps > max_steps:
        over = total_steps - max_steps
        penalties += min(0.6, 0.25 * over)
        reasons.append(
            f"Exceeded max_steps ({total_steps} > {max_steps})."
        )

    if duplicate_calls > max_duplicate_calls:
        extra_dups = duplicate_calls - max_duplicate_calls
        penalties += min(0.6, 0.3 * extra_dups)
        reasons.append(
            f"Exceeded max_duplicate_calls ({duplicate_calls} > {max_duplicate_calls})."
        )

    score = max(0.0, round(1.0 - penalties, 4))
    passed = total_steps <= max_steps and duplicate_calls <= max_duplicate_calls

    return LoopBudgetReport(
        passed=passed,
        score=score,
        total_steps=total_steps,
        max_steps=max_steps,
        duplicate_calls=duplicate_calls,
        max_duplicate_calls=max_duplicate_calls,
        reasons=reasons,
    )