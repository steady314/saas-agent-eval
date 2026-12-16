"""SQLite-backed run history and baseline store for evaluation runs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness.runner import CaseRunResult


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    dataset_path TEXT NOT NULL,
    label TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS case_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    slice_name TEXT NOT NULL,
    passed INTEGER NOT NULL,
    score REAL NOT NULL,
    threshold REAL NOT NULL,
    steps INTEGER NOT NULL,
    state_changes INTEGER NOT NULL,
    failure_reasons_json TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_case_results_run_case
    ON case_results(run_id, case_id);
"""


@dataclass
class StoredCaseResult:
    """Persisted per-case outcome from a recorded evaluation run."""

    run_id: str
    case_id: str
    slice_name: str
    passed: bool
    score: float
    threshold: float
    steps: int
    state_changes: int
    failure_reasons: list[str]


@dataclass
class RunSummary:
    """Metadata for a recorded run in the SQLite store."""

    run_id: str
    dataset_path: str
    label: str | None
    created_at: str
    total_cases: int
    passed_cases: int


class BaselineStore:
    """Pure-stdlib SQLite store tracking evaluation runs and baseline snapshots."""

    def __init__(self, db_path: str | Path = "baseline/eval_history.sqlite3") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(_SCHEMA_SQL)

    def close(self) -> None:
        self._conn.close()

    def record_run(
        self,
        run_id: str,
        dataset_path: str | Path,
        results: list[CaseRunResult],
        label: str | None = None,
        created_at: str | None = None,
    ) -> str:
        """Persist a full dataset run and return its run_id."""
        timestamp = created_at or datetime.now(timezone.utc).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO runs (run_id, dataset_path, label, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, str(dataset_path), label, timestamp),
            )
            self._conn.execute("DELETE FROM case_results WHERE run_id = ?", (run_id,))
            rows = [
                (
                    run_id,
                    r.case_id,
                    r.slice_name,
                    1 if r.passed else 0,
                    float(r.weighted_score),
                    float(r.pass_threshold),
                    len(r.calls),
                    len(r.state_diff),
                    json.dumps(r.failure_reasons, ensure_ascii=True),
                )
                for r in results
            ]
            self._conn.executemany(
                """
                INSERT INTO case_results (
                    run_id, case_id, slice_name, passed, score,
                    threshold, steps, state_changes, failure_reasons_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return run_id

    def get_run_results(self, run_id: str) -> dict[str, StoredCaseResult]:
        """Load per-case results for a given run_id keyed by case_id."""
        cursor = self._conn.execute(
            """
            SELECT run_id, case_id, slice_name, passed, score, threshold,
                   steps, state_changes, failure_reasons_json
            FROM case_results
            WHERE run_id = ?
            ORDER BY id ASC
            """,
            (run_id,),
        )
        out: dict[str, StoredCaseResult] = {}
        for row in cursor.fetchall():
            reasons_raw = json.loads(row["failure_reasons_json"])
            reasons = [str(x) for x in reasons_raw] if isinstance(reasons_raw, list) else []
            item = StoredCaseResult(
                run_id=str(row["run_id"]),
                case_id=str(row["case_id"]),
                slice_name=str(row["slice_name"]),
                passed=bool(row["passed"]),
                score=float(row["score"]),
                threshold=float(row["threshold"]),
                steps=int(row["steps"]),
                state_changes=int(row["state_changes"]),
                failure_reasons=reasons,
            )
            out[item.case_id] = item
        return out

    def list_runs(self, limit: int = 20) -> list[RunSummary]:
        """List recent runs ordered from newest to oldest."""
        cursor = self._conn.execute(
            """
            SELECT
                r.run_id,
                r.dataset_path,
                r.label,
                r.created_at,
                COUNT(c.id) AS total_cases,
                COALESCE(SUM(c.passed), 0) AS passed_cases
            FROM runs r
            LEFT JOIN case_results c ON r.run_id = c.run_id
            GROUP BY r.run_id
            ORDER BY r.created_at DESC, r.rowid DESC
            LIMIT ?
            """,
            (limit,),
        )
        summaries: list[RunSummary] = []
        for row in cursor.fetchall():
            summaries.append(
                RunSummary(
                    run_id=str(row["run_id"]),
                    dataset_path=str(row["dataset_path"]),
                    label=str(row["label"]) if row["label"] is not None else None,
                    created_at=str(row["created_at"]),
                    total_cases=int(row["total_cases"]),
                    passed_cases=int(row["passed_cases"]),
                )
            )
        return summaries