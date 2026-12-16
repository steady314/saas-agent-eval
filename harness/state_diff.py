"""Deterministic pre/post database state diffing and assertion evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class FieldChange:
    """Represents a single changed dotted path between two state snapshots."""

    path: str
    before: Any
    after: Any


@dataclass
class AssertionResult:
    """Result of evaluating a single expected state assertion."""

    path: str
    expected: Any
    actual: Any
    passed: bool
    reason: str | None = None


class _MissingSentinel:
    """Sentinel marking a path absent from the state dictionary."""


_MISSING = _MissingSentinel()


def get_by_path(data: dict[str, Any], dotted_path: str, default: Any = _MISSING) -> Any:
    """Resolve a dotted key path (e.g., 'orders.ord_901.refunded_cents') inside nested dicts."""
    current: Any = data
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def _flatten_leaves(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for key, val in obj.items():
            next_prefix = f"{prefix}.{key}" if prefix else str(key)
            out.update(_flatten_leaves(val, next_prefix))
    else:
        out[prefix] = obj
    return out


def compute_state_diff(before: dict[str, Any], after: dict[str, Any]) -> list[FieldChange]:
    """Return sorted field-level changes between pre-run and post-run database snapshots."""
    flat_before = _flatten_leaves(before)
    flat_after = _flatten_leaves(after)
    all_keys = sorted(set(flat_before.keys()) | set(flat_after.keys()))

    changes: list[FieldChange] = []
    for path in all_keys:
        old_val = flat_before.get(path, "<MISSING>")
        new_val = flat_after.get(path, "<MISSING>")
        if old_val != new_val:
            changes.append(FieldChange(path=path, before=old_val, after=new_val))
    return changes


def evaluate_state_assertions(
    db_state: dict[str, Any], assertions: dict[str, Any]
) -> tuple[bool, list[AssertionResult]]:
    """Verify exact equality for all dotted-path assertions against final DB state."""
    results: list[AssertionResult] = []
    all_passed = True

    for path, expected_val in assertions.items():
        actual_val = get_by_path(db_state, path, default=_MISSING)
        if actual_val is _MISSING:
            all_passed = False
            results.append(
                AssertionResult(
                    path=path,
                    expected=expected_val,
                    actual="<MISSING>",
                    passed=False,
                    reason=f"Path '{path}' does not exist in final state.",
                )
            )
            continue

        matched = actual_val == expected_val
        if not matched:
            all_passed = False
            results.append(
                AssertionResult(
                    path=path,
                    expected=expected_val,
                    actual=actual_val,
                    passed=False,
                    reason=f"Expected {expected_val!r} at '{path}', got {actual_val!r}.",
                )
            )
        else:
            results.append(
                AssertionResult(
                    path=path,
                    expected=expected_val,
                    actual=actual_val,
                    passed=True,
                )
            )

    return all_passed, results