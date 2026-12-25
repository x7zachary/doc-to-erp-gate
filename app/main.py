from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.parser import parse_invoice_text
from app.storage import DocErpStorage
from app.validator import load_sku_catalog, validate_invoice

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = BASE_DIR / "data" / "sku_catalog.json"
STATIC_INDEX = BASE_DIR / "static" / "index.html"


class DocumentIngestRequest(BaseModel):
    raw_text: str = Field(..., min_length=10, max_length=12000)


class PostErpRequest(BaseModel):
    reviewer: str = Field(default="Finance Lead", min_length=1, max_length=80)
    override_reason: str | None = None


SAMPLE_DOCUMENTS: list[str] = [
    (
        "COMMERCIAL INVOICE\n"
        "Invoice No: CI-2026-3011\n"
        "Supplier: Shenzhen Apex Hardware Co., Ltd.\n"
        "Tax ID: VAT-DE-445566\n"
        "Currency: USD\n"
        "Incoterm: FOB Shenzhen\n"
        "LINE: TP-420Pro | 120 | 64.00 | 7680.00\n"
        "LINE: CC-900 | 80 | 30.00 | 2400.00\n"
        "TOTAL: 10080.00\n"
    ),
    (
        "COMMERCIAL INVOICE\n"
        "Invoice No: CI-2026-3012\n"
        "Supplier: Pacific Freight Packaging Ltd.\n"
        "Tax ID: EIN-US-887766\n"
        "Currency: USD\n"
        "Incoterm: CIF Los Angeles\n"
        "LINE: TP-420Pro | 100 | 62.00 | 6500.00\n"
        "LINE: WH-710 | 40 | 48.00 | 1920.00\n"
        "TOTAL: 8820.00\n"
    ),
    (
        "COMMERCIAL INVOICE\n"
        "Invoice No: CI-2026-3013\n"
        "Supplier: Nordic Port Traders AB\n"
        "Tax ID: VAT-SE-778899\n"
        "Currency: EUR\n"
        "Incoterm: DDP Rotterdam\n"
        "LINE: ZZ-999 | 25 | 18.00 | 450.00\n"
        "LINE: CC-900 | 30 | 29.00 | 870.00\n"
        "TOTAL: 1320.00\n"
    ),
]


def create_app(
    *,
    db_path: Path | None = None,
    catalog_path: Path | None = None,
) -> FastAPI:
    resolved_db = db_path or Path(os.getenv("DOC_ERP_DB_PATH", str(BASE_DIR / "data" / "doc_erp.db")))
    resolved_catalog = catalog_path or DEFAULT_CATALOG_PATH

    storage = DocErpStorage(resolved_db)
    sku_catalog = load_sku_catalog(resolved_catalog)

    app = FastAPI(
        title="Cross-Border Doc-to-ERP Validation Pipeline",
        version="1.0.0",
        description="Zero-hallucination invoice/packing-list validation gate before ERP posting.",
    )

    def _ingest_text(raw_text: str) -> dict[str, Any]:
        parsed = parse_invoice_text(raw_text)
        result = validate_invoice(
            parsed,
            sku_catalog,
            existing_invoice_nos=storage.existing_invoice_nos(),
        )
        return storage.insert_document(
            {
                "invoice_no": parsed.invoice_no,
                "supplier": parsed.supplier,
                "tax_id": parsed.tax_id,
                "currency": parsed.currency,
                "incoterm": parsed.incoterm,
                "raw_text": raw_text,
                "lines": [
                    {
                        "sku": line.sku,
                        "qty": line.qty,
                        "unit_price": line.unit_price,
                        "line_total": line.line_total,
                    }
                    for line in parsed.lines
                ],
                "declared_total": parsed.declared_total,
                "computed_total": result.computed_total,
                "discrepancies": [d.to_dict() for d in result.discrepancies],
                "discrepancy_count": len(result.discrepancies),
                "erp_payload": result.erp_payload,
                "status": result.status,
            }
        )

    @app.get("/", include_in_schema=False)
    def serve_console() -> FileResponse:
        return FileResponse(STATIC_INDEX)

    @app.get("/api/documents")
    def list_documents() -> list[dict[str, Any]]:
        return storage.list_documents()

    @app.post("/api/documents", status_code=201)
    def ingest_document(payload: DocumentIngestRequest) -> dict[str, Any]:
        return _ingest_text(payload.raw_text)

    @app.post("/api/documents/seed", status_code=201)
    def seed_documents() -> dict[str, Any]:
        existing = storage.existing_invoice_nos()
        created: list[dict[str, Any]] = []
        skipped = 0
        for raw in SAMPLE_DOCUMENTS:
            parsed = parse_invoice_text(raw)
            if parsed.invoice_no in existing:
                skipped += 1
                continue
            created.append(_ingest_text(raw))
            existing.add(parsed.invoice_no)
        items = created if created else storage.list_documents()[: len(SAMPLE_DOCUMENTS)]
        return {"seeded": len(created), "skipped": skipped, "items": items}

    @app.post("/api/documents/{doc_id}/post-erp")
    def post_document(doc_id: int, body: PostErpRequest) -> dict[str, Any]:
        outcome, updated = storage.post_to_erp(
            doc_id=doc_id,
            reviewer=body.reviewer,
            override_reason=body.override_reason,
        )
        if outcome == "not_found":
            raise HTTPException(status_code=404, detail="Document not found")
        if outcome == "already_posted":
            raise HTTPException(status_code=409, detail="Document already posted to ERP")
        if outcome == "override_required":
            raise HTTPException(
                status_code=422,
                detail="Document has validation discrepancies; explicit override_reason is required.",
            )
        assert updated is not None
        return updated

    @app.get("/api/documents/export.csv")
    def export_documents_csv() -> Response:
        docs = storage.list_documents()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "invoice_no",
                "supplier",
                "tax_id",
                "currency",
                "declared_total",
                "computed_total",
                "discrepancy_count",
                "status",
                "erp_voucher_id",
                "override_reason",
            ]
        )
        for d in docs:
            writer.writerow(
                [
                    d["id"],
                    d["invoice_no"],
                    d["supplier"],
                    d["tax_id"],
                    d["currency"],
                    d["declared_total"],
                    d["computed_total"],
                    d["discrepancy_count"],
                    d["status"],
                    d["erp_voucher_id"] or "",
                    d["override_reason"] or "",
                ]
            )
        csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return Response(
            content=csv_bytes,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="doc-to-erp-export.csv"'},
        )

    @app.get("/api/audit-logs")
    def list_audit_logs() -> list[dict[str, Any]]:
        return storage.list_audit_logs(limit=60)

    @app.post("/api/reset")
    def reset_demo() -> dict[str, str]:
        storage.clear_all()
        return {"status": "reset"}

    @app.get("/api/metrics")
    def get_metrics() -> dict[str, Any]:
        return storage.get_metrics()

    return app


app = create_app()
