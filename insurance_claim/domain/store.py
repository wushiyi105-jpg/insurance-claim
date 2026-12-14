"""SQLite 持久化：已确认的逐笔报销说明单。"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

DEFAULT_DB = "insurance_claim.db"
NEW_UNIQUE = ("case_id", "input_sha256", "stage", "final_output_sha256")


def db_path() -> Path:
    return Path(os.getenv("INSURANCE_CLAIM_DB", DEFAULT_DB)).expanduser()


class ReviewStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or db_path()
        if self.path.parent != Path("."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            self._migrate(conn)
            conn.execute(self._create_sql())
            conn.commit()

    @staticmethod
    def _create_sql() -> str:
        return """
            CREATE TABLE IF NOT EXISTS reviews (
                review_id TEXT PRIMARY KEY,
                case_id TEXT NOT NULL,
                input_sha256 TEXT NOT NULL,
                stage TEXT NOT NULL,
                final_output_sha256 TEXT NOT NULL,
                record_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(case_id, input_sha256, stage, final_output_sha256)
            )
            """

    def _migrate(self, conn: sqlite3.Connection) -> None:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'reviews'"
        ).fetchone()
        if not exists:
            return
        columns = [row[1] for row in conn.execute("PRAGMA table_info(reviews)").fetchall()]
        indexes = []
        for index in conn.execute("PRAGMA index_list(reviews)").fetchall():
            if not index[2]:
                continue
            info = conn.execute(f"PRAGMA index_info('{index[1]}')").fetchall()
            indexes.append(tuple(row[2] for row in info))
        strict_unique = ("case_id", "input_sha256", "stage", "final_output_sha256")
        old_unique = ("case_id", "input_sha256") in indexes
        old_final_unique = ("case_id", "input_sha256", "final_output_sha256") in indexes
        if (
            "final_output_sha256" in columns
            and "stage" in columns
            and strict_unique in indexes
            and not old_unique
            and not old_final_unique
        ):
            return
        conn.execute("ALTER TABLE reviews RENAME TO reviews_old")
        conn.execute(self._create_sql())
        rows = conn.execute(
            "SELECT review_id, case_id, input_sha256, record_json, created_at FROM reviews_old"
        ).fetchall()
        for review_id, case_id, input_sha, payload, created_at in rows:
            try:
                record = json.loads(payload)
            except (TypeError, json.JSONDecodeError):
                record = {}
            final_sha = (
                record.get("final_output_sha256")
                or record.get("model_output_sha256")
                or input_sha
            )
            stage = record.get("stage") or "base"
            conn.execute(
                """
                INSERT OR IGNORE INTO reviews
                (review_id, case_id, input_sha256, stage,
                 final_output_sha256, record_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (review_id, case_id, input_sha, stage, final_sha, payload, created_at),
            )
        conn.execute("DROP TABLE reviews_old")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def save(self, record: dict[str, Any]) -> dict[str, Any]:
        payload = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT INTO reviews
                (review_id, case_id, input_sha256, stage,
                 final_output_sha256, record_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, input_sha256, stage, final_output_sha256) DO NOTHING
                """,
                (
                    record["review_id"],
                    record["case_id"],
                    record["input_sha256"],
                    record["stage"],
                    record["final_output_sha256"],
                    payload,
                    record["created_at"],
                ),
            )
            conn.commit()
            row = conn.execute(
                """
                SELECT record_json FROM reviews
                WHERE case_id = ? AND input_sha256 = ? AND stage = ? AND final_output_sha256 = ?
                """,
                (
                    record["case_id"],
                    record["input_sha256"],
                    record["stage"],
                    record["final_output_sha256"],
                ),
            ).fetchone()
        if not row:
            raise RuntimeError("说明单未能持久化")
        return json.loads(row[0])

    def get(self, review_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn, conn:
            row = conn.execute(
                "SELECT record_json FROM reviews WHERE review_id = ?", (review_id,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def find(
        self,
        case_id: str,
        input_sha256: str,
        final_output_sha256: str | None = None,
        stage: str | None = None,
    ) -> dict[str, Any] | None:
        with closing(self._connect()) as conn, conn:
            if final_output_sha256 is not None and stage is not None:
                row = conn.execute(
                    """
                    SELECT record_json FROM reviews
                    WHERE case_id = ? AND input_sha256 = ? AND stage = ?
                      AND final_output_sha256 = ?
                    """,
                    (case_id, input_sha256, stage, final_output_sha256),
                ).fetchone()
            elif final_output_sha256 is not None:
                row = conn.execute(
                    """
                    SELECT record_json FROM reviews
                    WHERE case_id = ? AND input_sha256 = ? AND final_output_sha256 = ?
                    """,
                    (case_id, input_sha256, final_output_sha256),
                ).fetchone()
            elif stage is not None:
                row = conn.execute(
                    """
                    SELECT record_json FROM reviews
                    WHERE case_id = ? AND input_sha256 = ? AND stage = ?
                    """,
                    (case_id, input_sha256, stage),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT record_json FROM reviews WHERE case_id = ? AND input_sha256 = ?",
                    (case_id, input_sha256),
                ).fetchone()
        return json.loads(row[0]) if row else None

    def count(self) -> int:
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()
        return int(row[0]) if row else 0

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                "SELECT record_json FROM reviews ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]
