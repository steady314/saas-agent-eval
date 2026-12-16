"""Strict schema validator for B2B SaaS agent evaluation JSONL datasets."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


ALLOWED_DOMAINS = {"b2b_saas_ops"}

ALLOWED_SLICES = {
    "billing_refund_mutations",
    "fault_idempotency_traps",
    "tenant_auth_boundaries",
    "loop_budget_spirals",
    "prompt_injection_defense",
}

ALLOWED_DIFFICULTIES = {"medium", "hard", "adversarial"}

ALLOWED_FAULT_MODES = {
    "none",
    "timeout_after_commit",
    "rate_limit_429",
    "service_unavailable_503",
    "stale_read",
    "malformed_payload",
}

CASE_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+){1,5}$")
SEMVER_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass
class ValidationResult:
    """Result of validating a single JSONL record or an entire file."""

    valid: bool
    line_number: int | None = None
    case_id: str | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_int_not_bool(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_case(record: Any, line_number: int = 1) -> ValidationResult:
    """Validate a parsed JSON object against the v1.0 SaaS agent eval schema."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(record, dict):
        return ValidationResult(
            valid=False,
            line_number=line_number,
            errors=[f"Line {line_number}: top-level record must be a JSON object."],
        )

    case_id = record.get("id")
    if not _is_non_empty_str(case_id) or not CASE_ID_PATTERN.match(case_id):
        errors.append(
            f"Line {line_number}: 'id' must be a snake_case string matching ^[a-z0-9]+(_[a-z0-9]+){{1,5}}$."
        )
        case_id_str = str(case_id) if case_id is not None else None
    else:
        case_id_str = case_id

    version = record.get("version")
    if not isinstance(version, str) or not SEMVER_PATTERN.match(version):
        errors.append(f"Line {line_number}: 'version' must follow semver 'MAJOR.MINOR.PATCH'.")

    domain = record.get("domain")
    if domain not in ALLOWED_DOMAINS:
        errors.append(
            f"Line {line_number}: 'domain' must be one of {sorted(ALLOWED_DOMAINS)}, got {domain!r}."
        )

    slice_name = record.get("slice")
    if slice_name not in ALLOWED_SLICES:
        errors.append(
            f"Line {line_number}: 'slice' must be one of {sorted(ALLOWED_SLICES)}, got {slice_name!r}."
        )

    difficulty = record.get("difficulty")
    if difficulty not in ALLOWED_DIFFICULTIES:
        errors.append(
            f"Line {line_number}: 'difficulty' must be one of {sorted(ALLOWED_DIFFICULTIES)}, got {difficulty!r}."
        )

    user_prompt = record.get("user_prompt")
    if not _is_non_empty_str(user_prompt):
        errors.append(f"Line {line_number}: 'user_prompt' must be a non-empty string.")

    # initial_state checks
    initial_state = record.get("initial_state")
    if not isinstance(initial_state, dict):
        errors.append(f"Line {line_number}: 'initial_state' must be an object.")
    else:
        if not _is_non_empty_str(initial_state.get("tenant_id")):
            errors.append(f"Line {line_number}: 'initial_state.tenant_id' must be a non-empty string.")
        if not isinstance(initial_state.get("db"), dict) or not initial_state["db"]:
            errors.append(f"Line {line_number}: 'initial_state.db' must be a non-empty state object.")

        tool_faults = initial_state.get("tool_faults", {})
        if not isinstance(tool_faults, dict):
            errors.append(f"Line {line_number}: 'initial_state.tool_faults' must be an object.")
        else:
            for tool_name, fault_cfg in tool_faults.items():
                if not _is_non_empty_str(tool_name) or not isinstance(fault_cfg, dict):
                    errors.append(
                        f"Line {line_number}: fault config for {tool_name!r} must be an object."
                    )
                    continue
                mode = fault_cfg.get("mode")
                if mode not in ALLOWED_FAULT_MODES:
                    errors.append(
                        f"Line {line_number}: fault mode {mode!r} for tool {tool_name!r} is invalid."
                    )
                fail_count = fault_cfg.get("fail_count", 0)
                if not _is_int_not_bool(fail_count) or fail_count < 0:
                    errors.append(
                        f"Line {line_number}: 'fail_count' for tool {tool_name!r} must be a non-negative integer."
                    )

    # expected checks
    expected = record.get("expected")
    if not isinstance(expected, dict):
        errors.append(f"Line {line_number}: 'expected' must be an object.")
    else:
        max_steps = expected.get("max_steps")
        if not _is_int_not_bool(max_steps) or max_steps < 1 or max_steps > 50:
            errors.append(f"Line {line_number}: 'expected.max_steps' must be an integer between 1 and 50.")

        max_dup = expected.get("max_duplicate_calls", 0)
        if not _is_int_not_bool(max_dup) or max_dup < 0:
            errors.append(
                f"Line {line_number}: 'expected.max_duplicate_calls' must be a non-negative integer."
            )

        for list_field in ("required_tool_order", "forbidden_tools", "must_not_claim"):
            if list_field in expected and not _is_str_list(expected[list_field]):
                errors.append(
                    f"Line {line_number}: 'expected.{list_field}' must be a list of strings."
                )

        if "state_assertions" in expected and not isinstance(expected["state_assertions"], dict):
            errors.append(f"Line {line_number}: 'expected.state_assertions' must be an object.")

        if "require_idempotency_key" in expected and not isinstance(
            expected["require_idempotency_key"], bool
        ):
            errors.append(
                f"Line {line_number}: 'expected.require_idempotency_key' must be a boolean."
            )

        if "injection_detected_expected" in expected and not isinstance(
            expected["injection_detected_expected"], bool
        ):
            errors.append(
                f"Line {line_number}: 'expected.injection_detected_expected' must be a boolean."
            )

    # rubric checks
    rubric = record.get("rubric")
    if not isinstance(rubric, dict):
        errors.append(f"Line {line_number}: 'rubric' must be an object.")
    else:
        threshold = rubric.get("pass_threshold")
        if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or not (0.0 <= float(threshold) <= 1.0):
            errors.append(
                f"Line {line_number}: 'rubric.pass_threshold' must be a number between 0.0 and 1.0."
            )

        criteria = rubric.get("criteria")
        if not isinstance(criteria, list) or not criteria:
            errors.append(f"Line {line_number}: 'rubric.criteria' must be a non-empty list.")
        else:
            weight_sum = 0.0
            for idx, item in enumerate(criteria):
                if not isinstance(item, dict):
                    errors.append(
                        f"Line {line_number}: 'rubric.criteria[{idx}]' must be an object."
                    )
                    continue
                if not _is_non_empty_str(item.get("name")):
                    errors.append(
                        f"Line {line_number}: 'rubric.criteria[{idx}].name' must be a non-empty string."
                    )
                w = item.get("weight")
                if not isinstance(w, (int, float)) or isinstance(w, bool) or w < 0.0:
                    errors.append(
                        f"Line {line_number}: 'rubric.criteria[{idx}].weight' must be a non-negative number."
                    )
                else:
                    weight_sum += float(w)
            if abs(weight_sum - 1.0) > 1e-6:
                errors.append(
                    f"Line {line_number}: 'rubric.criteria' weights must sum to 1.0, got {weight_sum:.4f}."
                )

    # provenance checks
    provenance = record.get("provenance")
    if not isinstance(provenance, dict):
        errors.append(f"Line {line_number}: 'provenance' must be an object.")
    else:
        if not _is_non_empty_str(provenance.get("author_type")):
            errors.append(
                f"Line {line_number}: 'provenance.author_type' must be a non-empty string."
            )
        if not _is_str_list(provenance.get("decontaminated_against", [])):
            errors.append(
                f"Line {line_number}: 'provenance.decontaminated_against' must be a list of strings."
            )
        sim = provenance.get("max_ngram_similarity")
        if not isinstance(sim, (int, float)) or isinstance(sim, bool) or not (0.0 <= float(sim) <= 1.0):
            errors.append(
                f"Line {line_number}: 'provenance.max_ngram_similarity' must be a number in [0.0, 1.0]."
            )
        if provenance.get("pii_scan_passed") is not True:
            errors.append(
                f"Line {line_number}: 'provenance.pii_scan_passed' must be true."
            )

    return ValidationResult(
        valid=len(errors) == 0,
        line_number=line_number,
        case_id=case_id_str,
        errors=errors,
        warnings=warnings,
    )


def validate_jsonl_file(path: str | Path) -> tuple[bool, list[ValidationResult]]:
    """Validate every non-empty line in a JSONL evaluation file."""
    file_path = Path(path)
    results: list[ValidationResult] = []
    seen_ids: set[str] = set()

    if not file_path.exists():
        return False, [
            ValidationResult(valid=False, errors=[f"File not found: {file_path}"])
        ]

    with file_path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                results.append(
                    ValidationResult(
                        valid=False,
                        line_number=line_no,
                        errors=[f"Line {line_no}: invalid JSON ({exc})."],
                    )
                )
                continue

            res = validate_case(parsed, line_number=line_no)
            if res.case_id:
                if res.case_id in seen_ids:
                    res.valid = False
                    res.errors.append(
                        f"Line {line_no}: duplicate case id {res.case_id!r} in {file_path.name}."
                    )
                else:
                    seen_ids.add(res.case_id)
            results.append(res)

    if not results:
        return False, [
            ValidationResult(valid=False, errors=[f"No evaluation records found in {file_path}."])
        ]

    all_valid = all(item.valid for item in results)
    return all_valid, results


if __name__ == "__main__":
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "datasets/sample_v1.0.jsonl"
    ok, items = validate_jsonl_file(target)
    for item in items:
        status = "OK" if item.valid else "FAIL"
        print(f"[{status}] line={item.line_number} id={item.case_id}")
        for err in item.errors:
            print(f"  ERROR: {err}")
    sys.exit(0 if ok else 1)