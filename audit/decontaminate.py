"""Deterministic n-gram overlap and SHA-256 decontamination checker for JSONL datasets."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


_TOKEN_RE = re.compile(r"[a-z0-9_]+")


@dataclass
class CaseDecontaminationReport:
    """Overlap and hash check report for a single evaluation scenario."""

    case_id: str
    line_number: int
    canonical_sha256: str
    exact_hash_match: bool
    max_ngram_similarity: float
    matched_reference_ids: list[str] = field(default_factory=list)
    passed: bool = True


def _normalize_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def extract_scenario_text(record: dict[str, Any]) -> str:
    """Combine user-facing and scenario-defining fields into a normalized text blob."""
    parts: list[str] = []
    for key in ("id", "slice", "difficulty", "user_prompt"):
        if key in record:
            parts.append(_normalize_text(record[key]))
    if "initial_state" in record:
        parts.append(_normalize_text(record["initial_state"]))
    if "expected" in record:
        parts.append(_normalize_text(record["expected"]))
    return " ".join(parts).lower()


def canonical_sha256(record: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 digest of a scenario record."""
    serialized = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def tokenize_ngrams(text: str, n: int = 5) -> set[tuple[str, ...]]:
    """Extract unique word/identifier n-grams from normalized text."""
    if n < 1:
        raise ValueError("n-gram size must be at least 1.")
    tokens = _TOKEN_RE.findall(text.lower())
    if len(tokens) < n:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def jaccard_ngram_similarity(
    ngrams_a: set[tuple[str, ...]], ngrams_b: set[tuple[str, ...]]
) -> float:
    """Compute Jaccard similarity between two n-gram sets."""
    if not ngrams_a or not ngrams_b:
        return 0.0
    union_size = len(ngrams_a | ngrams_b)
    if union_size == 0:
        return 0.0
    return round(len(ngrams_a & ngrams_b) / union_size, 4)


def load_reference_records(reference_paths: list[str | Path]) -> list[tuple[str, str, set[tuple[str, ...]]]]:
    """Load reference JSONL records as (ref_id, sha256, 5-gram set)."""
    refs: list[tuple[str, str, set[tuple[str, ...]]]] = []
    for ref_path in reference_paths:
        path = Path(ref_path)
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8") as handle:
            for idx, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    continue
                ref_id = str(obj.get("id", f"{path.name}:line_{idx}"))
                digest = canonical_sha256(obj)
                grams = tokenize_ngrams(extract_scenario_text(obj), n=5)
                refs.append((ref_id, digest, grams))
    return refs


def audit_dataset_decontamination(
    target_path: str | Path,
    reference_paths: list[str | Path] | None = None,
    max_allowed_similarity: float = 0.35,
    ngram_size: int = 5,
) -> tuple[bool, list[CaseDecontaminationReport]]:
    """Audit a target JSONL dataset against reference/seed datasets for overlap."""
    target = Path(target_path)
    refs = load_reference_records(reference_paths or [])
    reports: list[CaseDecontaminationReport] = []
    all_passed = True

    with target.open("r", encoding="utf-8") as handle:
        for line_no, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            record = json.loads(line)
            if not isinstance(record, dict):
                continue

            case_id = str(record.get("id", f"line_{line_no}"))
            digest = canonical_sha256(record)
            case_grams = tokenize_ngrams(extract_scenario_text(record), n=ngram_size)

            exact_match = False
            best_sim = 0.0
            matched_refs: list[str] = []

            for ref_id, ref_digest, ref_grams in refs:
                if ref_id == case_id and ref_digest == digest:
                    continue
                if ref_digest == digest:
                    exact_match = True
                    matched_refs.append(ref_id)
                sim = jaccard_ngram_similarity(case_grams, ref_grams)
                if sim > best_sim:
                    best_sim = sim
                if sim > max_allowed_similarity and ref_id not in matched_refs:
                    matched_refs.append(ref_id)

            case_passed = (not exact_match) and (best_sim <= max_allowed_similarity)
            if not case_passed:
                all_passed = False

            reports.append(
                CaseDecontaminationReport(
                    case_id=case_id,
                    line_number=line_no,
                    canonical_sha256=digest,
                    exact_hash_match=exact_match,
                    max_ngram_similarity=best_sim,
                    matched_reference_ids=matched_refs,
                    passed=case_passed,
                )
            )

    return all_passed, reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check JSONL scenario dataset for exact hash or n-gram overlap."
    )
    parser.add_argument("dataset", help="Target JSONL dataset path.")
    parser.add_argument(
        "--refs",
        nargs="*",
        default=[],
        help="Optional reference JSONL files to compare against.",
    )
    parser.add_argument(
        "--max-similarity",
        type=float,
        default=0.35,
        help="Maximum allowed Jaccard n-gram similarity (default: 0.35).",
    )
    parser.add_argument(
        "--ngram-size",
        type=int,
        default=5,
        help="Token n-gram size (default: 5).",
    )
    args = parser.parse_args(argv)

    ok, reports = audit_dataset_decontamination(
        target_path=args.dataset,
        reference_paths=args.refs,
        max_allowed_similarity=args.max_similarity,
        ngram_size=args.ngram_size,
    )
    for rep in reports:
        status = "OK" if rep.passed else "FAIL"
        print(
            f"[{status}] line={rep.line_number} id={rep.case_id} "
            f"max_sim={rep.max_ngram_similarity:.4f} exact_dup={rep.exact_hash_match} "
            f"sha256={rep.canonical_sha256[:12]}"
        )
        if rep.matched_reference_ids:
            print(f"  matches: {', '.join(rep.matched_reference_ids)}")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())