"""Unit tests for schema validation, PII scanning, and n-gram decontamination."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from audit.decontaminate import audit_dataset_decontamination
from audit.pii_scanner import scan_jsonl_file
from audit.schema_validator import validate_case, validate_jsonl_file


SAMPLE_DATASET = Path(__file__).resolve().parent.parent / "datasets" / "sample_v1.0.jsonl"


class TestAuditChecks(unittest.TestCase):
    def test_sample_dataset_schema_and_pii_clean(self) -> None:
        valid_ok, val_results = validate_jsonl_file(SAMPLE_DATASET)
        self.assertTrue(valid_ok)
        self.assertEqual(len(val_results), 5)

        pii_ok, pii_reports = scan_jsonl_file(SAMPLE_DATASET)
        self.assertTrue(pii_ok)
        self.assertTrue(all(r.passed for r in pii_reports))

        decontam_ok, decontam_reports = audit_dataset_decontamination(SAMPLE_DATASET)
        self.assertTrue(decontam_ok)
        self.assertEqual(len(decontam_reports), 5)

    def test_schema_rejects_bad_weights_and_missing_tenant(self) -> None:
        bad_record = {
            "id": "bad_case_001",
            "version": "1.0.0",
            "domain": "b2b_saas_ops",
            "slice": "billing_refund_mutations",
            "difficulty": "medium",
            "user_prompt": "Test case",
            "initial_state": {"tenant_id": "", "db": {"orders": {}}},
            "expected": {"max_steps": 3},
            "rubric": {
                "pass_threshold": 0.8,
                "criteria": [{"name": "only_one", "weight": 0.5}],
            },
            "provenance": {
                "author_type": "synthetic",
                "decontaminated_against": [],
                "max_ngram_similarity": 0.0,
                "pii_scan_passed": True,
            },
        }
        res = validate_case(bad_record, line_number=1)
        self.assertFalse(res.valid)
        self.assertGreaterEqual(len(res.errors), 2)

    def test_pii_scanner_catches_email_and_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            file_path = Path(tmp_dir) / "leak.jsonl"
            row = {
                "id": "leak_case_001",
                "user_prompt": "Contact alice@example.com with sk-1234567890abcdef123456",
            }
            file_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            ok, reports = scan_jsonl_file(file_path)
            self.assertFalse(ok)
            self.assertEqual(len(reports[0].findings), 2)

    def test_decontaminate_flags_near_duplicate_against_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            ref_path = Path(tmp_dir) / "ref.jsonl"
            tgt_path = Path(tmp_dir) / "tgt.jsonl"
            base_row = {
                "id": "ref_case_001",
                "slice": "billing_refund_mutations",
                "difficulty": "hard",
                "user_prompt": "Cancel and refund the unshipped half of order ord_901 with discount",
                "initial_state": {"tenant_id": "tnt_1", "db": {"orders": {"ord_901": {"amount": 100}}}},
                "expected": {"max_steps": 4},
            }
            dup_row = dict(base_row)
            dup_row["id"] = "tgt_case_001"
            ref_path.write_text(json.dumps(base_row) + "\n", encoding="utf-8")
            tgt_path.write_text(json.dumps(dup_row) + "\n", encoding="utf-8")

            ok, reports = audit_dataset_decontamination(
                target_path=tgt_path,
                reference_paths=[ref_path],
                max_allowed_similarity=0.35,
            )
            self.assertFalse(ok)
            self.assertFalse(reports[0].passed)


if __name__ == "__main__":
    unittest.main()