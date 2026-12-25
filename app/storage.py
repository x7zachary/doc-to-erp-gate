from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class DocErpStorage:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    invoice_no TEXT NOT NULL,
                    supplier TEXT NOT NULL,
                    tax_id TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    incoterm TEXT NOT NULL,
                    raw_text TEXT NOT NULL,
                    lines_json TEXT NOT NULL,
                    declared_total REAL NOT NULL,
                    computed_total REAL NOT NULL,
                    discrepancies_json TEXT NOT NULL,
                    discrepancy_count INTEGER NOT NULL,
                    erp_payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    erp_voucher_id TEXT,
                    reviewed_by TEXT,
                    override_reason TEXT,
                    posted_at TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    document_id INTEGER NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "invoice_no": row["invoice_no"],
            "supplier": row["supplier"],
            "tax_id": row["tax_id"],
            "currency": row["currency"],
            "incoterm": row["incoterm"],
            "raw_text": row["raw_text"],
            "lines": json.loads(row["lines_json"]),
            "declared_total": row["declared_total"],
            "computed_total": row["computed_total"],
            "discrepancies": json.loads(row["discrepancies_json"]),
            "discrepancy_count": row["discrepancy_count"],
            "erp_payload": json.loads(row["erp_payload_json"]),
            "status": row["status"],
            "erp_voucher_id": row["erp_voucher_id"],
            "reviewed_by": row["reviewed_by"],
            "override_reason": row["override_reason"],
            "posted_at": row["posted_at"],
        }

    def existing_invoice_nos(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT DISTINCT invoice_no FROM documents").fetchall()
            return {row["invoice_no"] for row in rows}

    def insert_document(self, record: dict[str, Any]) -> dict[str, Any]:
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO documents (
                    created_at, invoice_no, supplier, tax_id, currency, incoterm,
                    raw_text, lines_json, declared_total, computed_total,
                    discrepancies_json, discrepancy_count, erp_payload_json, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    record["invoice_no"],
                    record["supplier"],
                    record["tax_id"],
                    record["currency"],
                    record["incoterm"],
                    record["raw_text"],
                    json.dumps(record["lines"], ensure_ascii=False),
                    record["declared_total"],
                    record["computed_total"],
                    json.dumps(record["discrepancies"], ensure_ascii=False),
                    record["discrepancy_count"],
                    json.dumps(record["erp_payload"], ensure_ascii=False),
                    record["status"],
                ),
            )
            doc_id = int(cur.lastrowid)
            action = "validated_ready" if record["status"] == "validated_ready" else "flagged_needs_review"
            detail = (
                f"Invoice {record['invoice_no']} passed all deterministic checks (${record['computed_total']:.2f})."
                if action == "validated_ready"
                else f"Invoice {record['invoice_no']} blocked with {record['discrepancy_count']} discrepancies."
            )
            conn.execute(
                """
                INSERT INTO audit_logs (timestamp, document_id, actor, action, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (now, doc_id, "rule_engine", action, detail),
            )
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            return self._row_to_dict(row)

    def list_documents(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM documents ORDER BY id DESC").fetchall()
            return [self._row_to_dict(r) for r in rows]

    def post_to_erp(
        self,
        doc_id: int,
        reviewer: str,
        override_reason: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        now = _utc_now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if not row:
                return "not_found", None
            if row["status"] == "posted_to_erp":
                return "already_posted", self._row_to_dict(row)

            cleaned_reason = (override_reason or "").strip()
            if row["status"] == "needs_review" and not cleaned_reason:
                return "override_required", self._row_to_dict(row)

            voucher_id = f"VCH-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{doc_id:04d}"
            action = "override_posted_to_erp" if row["status"] == "needs_review" else "posted_to_erp"
            detail = (
                f"Override approved for {row['invoice_no']} ({voucher_id}): {cleaned_reason}"
                if action == "override_posted_to_erp"
                else f"Clean invoice {row['invoice_no']} posted to ERP ({voucher_id})."
            )
            conn.execute(
                """
                UPDATE documents
                SET status = 'posted_to_erp',
                    erp_voucher_id = ?,
                    reviewed_by = ?,
                    override_reason = ?,
                    posted_at = ?
                WHERE id = ?
                """,
                (voucher_id, reviewer, cleaned_reason or None, now, doc_id),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (timestamp, document_id, actor, action, detail)
                VALUES (?, ?, ?, ?, ?)
                """,
                (now, doc_id, reviewer, action, detail),
            )
            updated = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            return "ok", self._row_to_dict(updated)

    def list_audit_logs(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_metrics(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_documents,
                    SUM(CASE WHEN status = 'validated_ready' THEN 1 ELSE 0 END) AS ready_count,
                    SUM(CASE WHEN status = 'needs_review' THEN 1 ELSE 0 END) AS needs_review_count,
                    SUM(CASE WHEN status = 'posted_to_erp' THEN 1 ELSE 0 END) AS posted_count,
                    COALESCE(SUM(discrepancy_count), 0) AS discrepancies_caught
                FROM documents
                """
            ).fetchone()
            return {
                "total_documents": row["total_documents"] or 0,
                "ready_count": row["ready_count"] or 0,
                "needs_review_count": row["needs_review_count"] or 0,
                "posted_count": row["posted_count"] or 0,
                "discrepancies_caught": row["discrepancies_caught"] or 0,
            }

    def clear_all(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM documents")
            conn.execute("DELETE FROM audit_logs")
