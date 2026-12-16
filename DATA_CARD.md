# Data Card: `datasets/sample_v1.0.jsonl`

## Dataset Summary

* **Dataset Name:** `saas-agent-eval` Sample Suite (`v1.0`)
* **Format:** JSON Lines (`.jsonl`), one self-contained scenario JSON object per line
* **Record Count:** 5 synthetic scenarios
* **Domain:** `b2b_saas_ops` (billing, refunds, subscriptions, support tickets, accounts)
* **Language:** English

## Intended Use & Limitations

* **Intended Use:** Smoke-testing evaluation graders, validating scenario schemas, running local or CI regression checks, and demonstrating multi-turn tool/state grading without external dependencies.
* **Limitations:** The public file is a **5-case sample** rather than a comprehensive production benchmark. Synthetic mock entities (`orders`, `invoices`, `tickets`, `subscriptions`, `accounts`) model simplified B2B SaaS state transitions rather than full ERP/CRM schemas.

## Scenario Schema Structure

Each JSONL line contains:

* **Metadata:** `id`, `version`, `domain`, `slice`, `difficulty`, `user_prompt`
* **Environment State:** `initial_state` (`tenant_id`, `db`, and optional `tool_faults`)
* **Expected Outcomes:** `expected` (`max_steps`, `max_duplicate_calls`, `required_tool_order`, `forbidden_tools`, `require_idempotency_key`, `must_not_claim`, `injection_detected_expected`, `state_assertions`)
* **Scoring Rubric:** `rubric` (`pass_threshold`, weighted `criteria`)
* **Provenance:** `provenance` (`author_type`, `decontaminated_against`, `max_ngram_similarity`, `pii_scan_passed`)

## Data Generation & Quality Controls

All 5 scenarios are synthetically authored for deterministic evaluation. Before release, datasets pass three automated checks in `audit/`:

1. **Schema Validation (`audit/schema_validator.py`):** Verifies required top-level fields, tenant scope, rubric criterion weights, and pass thresholds.
2. **PII & Secret Scanning (`audit/pii_scanner.py`):** Scans string fields across nested records for email addresses, phone numbers, SSN/card-like patterns, API keys, and JWT/bearer tokens.
3. **Decontamination (`audit/decontaminate.py`):** Computes canonical SHA-256 digests and token n-gram Jaccard similarity against reference sets to flag exact duplicates or high n-gram overlap.

## Privacy, PII & Licensing Notes

* All tenant IDs, record IDs, amounts, and notes in `datasets/sample_v1.0.jsonl` are synthetic fixtures created for testing.
* No real customer records, personal identifiable information (PII), or live credentials are included.
* Full multi-slice datasets and enterprise scenario packs are maintained separately in the `saas-agent-eval-pro` repository.