"""Regex scanner for accidental PII, emails, phone numbers, and secrets in datasets."""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ssn_pattern", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("credit_card_like", re.compile(r"\b(?:\d[ -]*?){13,16}\b")),
    ("us_phone_number", re.compile(r"\b(?:\+1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("bearer_or_jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("generic_api_key", re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|api[_-]?key[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9_\-]{12,})\b", re.IGNORECASE)),
)


@dataclass
class Finding:
    """Single regex match for potential PII or credential leakage."""

    rule: str
    path: str
    snippet: str


@dataclass
class CasePiiReport:
    """PII/secret scan result for a single JSONL record."""

    case_id: str
    line_number: int
    passed: bool
    findings: list[Finding] = field(default_factory=list)


def _walk_strings(value: Any, path: str = "$") -> list[tuple[str, str]]:
    """Collect (dotted_path, string_value) pairs from nested JSON structures."""
    items: list[tuple[str, str]] = []
    if isinstance(value, str):
        items.append((path, value))
    elif isinstance(value, dict):
        for k, v in value.items():
            items.extend(_walk_strings(v, f"{path}.{k}"))
    elif isinstance(value, list):
        for idx, v in enumerate(value):
            items.extend(_walk_strings(v, f"{path}[{idx}]"))
    return items


def _looks_like_card_number(matched: str) -> bool:
    digits = re.sub(r"\D", "", matched)
    if len(digits) < 13 or len(digits) > 16:
        return False
    # Avoid matching plain monetary cent values or timestamps unless grouped like a card
    return ("-" in matched) or (" " in matched) or len(digits) >= 15


def scan_record_for_pii(record: dict[str, Any], line_number: int = 1) -> CasePiiReport:
    """Scan all string fields in a scenario dictionary for PII or secrets."""
    case_id = str(record.get("id", f"line_{line_number}"))
    findings: list[Finding] = []

    for path, text in _walk_strings(record, "$"):
        for rule_name, regex in _PATTERNS:
            for match in regex.finditer(text):
                snippet = match.group(0)
                if rule_name == "credit_card_like" and not _looks_like_card_number(snippet):
                    continue
                trimmed = snippet if len(snippet) <= 32 else f"{snippet[:14]}...{snippet[-8:]}"
                findings.append(Finding(rule=rule_name, path=path, snippet=trimmed))

    return CasePiiReport(
        case_id=case_id,
        line_number=line_number,
        passed=len(findings) == 0,
        findings=findings,
    )


def scan_jsonl_file(path: str | Path) -> tuple[bool, list[CasePiiReport]]:
    """Scan every non-empty JSONL line in a dataset file for PII or credentials."""
    file_path = Path(path)
    reports: list[CasePiiReport] = []
    all_passed = True

    with file_path.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            record = json.loads(line)
            if not isinstance(record, dict):
                continue
            rep = scan_record_for_pii(record, line_number=line_no)
            if not rep.passed:
                all_passed = False
            reports.append(rep)

    return all_passed, reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan JSONL scenario datasets for PII and credentials."
    )
    parser.add_argument(
        "dataset",
        nargs="?",
        default="datasets/sample_v1.0.jsonl",
        help="Path to JSONL dataset file.",
    )
    args = parser.parse_args(argv)

    ok, reports = scan_jsonl_file(args.dataset)
    for rep in reports:
        status = "OK" if rep.passed else "FAIL"
        print(f"[{status}] line={rep.line_number} id={rep.case_id} findings={len(rep.findings)}")
        for f in rep.findings:
            print(f"  - rule={f.rule} path={f.path} match={f.snippet!r}")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())