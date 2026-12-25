import json
from pathlib import Path
from fastapi.testclient import TestClient

from app.parser import parse_invoice_text
from app.validator import load_sku_catalog, validate_invoice
from app.main import create_app


CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "sku_catalog.json"


def test_clean_commercial_invoice_passes_validation():
    catalog = load_sku_catalog(CATALOG_PATH)
    raw_doc = (
        "COMMERCIAL INVOICE\n"
        "Invoice No: CI-2026-1001\n"
        "Supplier: Shenzhen Apex Hardware Co., Ltd.\n"
        "Tax ID: VAT-DE-445566\n"
        "Currency: USD\n"
        "Incoterm: FOB Shenzhen\n"
        "LINE: TP-420Pro | 100 | 64.00 | 6400.00\n"
        "LINE: CC-900 | 50 | 30.00 | 1500.00\n"
        "TOTAL: 7900.00\n"
    )
    parsed = parse_invoice_text(raw_doc)
    result = validate_invoice(parsed, catalog, existing_invoice_nos=set())

    assert result.status == "validated_ready"
    assert result.discrepancies == []
    assert result.computed_total == 7900.0


def test_math_mismatch_and_unknown_sku_flagged_for_review():
    catalog = load_sku_catalog(CATALOG_PATH)
    raw_doc = (
        "COMMERCIAL INVOICE\n"
        "Invoice No: CI-2026-1002\n"
        "Supplier: Global Freight Supply Ltd.\n"
        "Tax ID: EIN-US-887766\n"
        "Currency: USD\n"
        "LINE: TP-420Pro | 100 | 62.00 | 6500.00\n"
        "LINE: ZZ-999 | 20 | 15.00 | 300.00\n"
        "TOTAL: 7100.00\n"
    )
    parsed = parse_invoice_text(raw_doc)
    result = validate_invoice(parsed, catalog, existing_invoice_nos=set())

    assert result.status == "needs_review"
    codes = {d.code for d in result.discrepancies}
    assert "LINE_MATH_MISMATCH" in codes
    assert "GRAND_TOTAL_MISMATCH" in codes
    assert "UNKNOWN_SKU" in codes


def test_duplicate_invoice_number_flagged():
    catalog = load_sku_catalog(CATALOG_PATH)
    raw_doc = (
        "Invoice No: CI-2026-1001\n"
        "Supplier: Shenzhen Apex Hardware Co., Ltd.\n"
        "Tax ID: VAT-DE-445566\n"
        "Currency: USD\n"
        "LINE: TP-420Pro | 10 | 68.00 | 680.00\n"
        "TOTAL: 680.00\n"
    )
    parsed = parse_invoice_text(raw_doc)
    result = validate_invoice(parsed, catalog, existing_invoice_nos={"CI-2026-1001"})

    assert result.status == "needs_review"
    codes = {d.code for d in result.discrepancies}
    assert "DUPLICATE_INVOICE" in codes


def test_api_seed_validation_override_and_csv_export(tmp_path):
    db_file = tmp_path / "doc_erp_test.db"
    app = create_app(db_path=db_file, catalog_path=CATALOG_PATH)
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    assert "Doc-to-ERP" in home.text
    assert "fonts.googleapis.com" not in home.text

    seed_resp = client.post("/api/documents/seed")
    assert seed_resp.status_code == 201
    seeded = seed_resp.json()["items"]
    assert len(seeded) == 3

    clean_docs = [d for d in seeded if d["status"] == "validated_ready"]
    review_docs = [d for d in seeded if d["status"] == "needs_review"]
    assert len(clean_docs) == 1
    assert len(review_docs) == 2

    clean_id = clean_docs[0]["id"]
    err_id = review_docs[0]["id"]

    # Clean invoice posts directly to ERP
    post_ok = client.post(
        f"/api/documents/{clean_id}/post-erp",
        json={"reviewer": "Finance Lead"},
    )
    assert post_ok.status_code == 200
    assert post_ok.json()["status"] == "posted_to_erp"
    assert post_ok.json()["erp_voucher_id"].startswith("VCH-")

    # Flagged invoice blocked without override_reason
    blocked = client.post(
        f"/api/documents/{err_id}/post-erp",
        json={"reviewer": "Finance Lead"},
    )
    assert blocked.status_code == 422

    # Flagged invoice succeeds with explicit override reason
    override_ok = client.post(
        f"/api/documents/{err_id}/post-erp",
        json={
            "reviewer": "Finance Lead",
            "override_reason": "Confirmed freight surcharge adjustment with supplier via email.",
        },
    )
    assert override_ok.status_code == 200
    assert override_ok.json()["status"] == "posted_to_erp"

    # CSV export includes UTF-8 BOM and expected headers
    csv_resp = client.get("/api/documents/export.csv")
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")
    csv_text = csv_resp.content.decode("utf-8-sig")
    assert "invoice_no" in csv_text
    assert "erp_voucher_id" in csv_text

    # Audit trail & metrics match
    logs = client.get("/api/audit-logs").json()
    actions = {l["action"] for l in logs}
    assert "validated_ready" in actions
    assert "flagged_needs_review" in actions
    assert "posted_to_erp" in actions
    assert "override_posted_to_erp" in actions

    metrics = client.get("/api/metrics").json()
    assert metrics["total_documents"] == 3
    assert metrics["posted_count"] == 2
    assert metrics["needs_review_count"] == 1
    assert metrics["discrepancies_caught"] >= 2

    reset_resp = client.post("/api/reset")
    assert reset_resp.status_code == 200
    assert client.get("/api/metrics").json()["total_documents"] == 0


def test_double_seed_is_idempotent_without_false_duplicates(tmp_path):
    client = TestClient(create_app(db_path=tmp_path / "idem.db", catalog_path=CATALOG_PATH))
    first = client.post("/api/documents/seed").json()
    second = client.post("/api/documents/seed").json()
    assert first["seeded"] == 3
    assert second["seeded"] == 0
    assert second["skipped"] == 3
    docs = client.get("/api/documents").json()
    assert len(docs) == 3
    clean = next(d for d in docs if d["invoice_no"] == "CI-2026-3011")
    assert clean["status"] == "validated_ready"


def test_n8n_workflow_if_condition_matches_validator_ready_status():
    workflow_path = (
        Path(__file__).resolve().parent.parent
        / "n8n"
        / "doc-to-erp-validation-workflow.json"
    )
    workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    if_node = next(n for n in workflow["nodes"] if n["name"] == "Passed Hard Rules?")
    right_value = if_node["parameters"]["conditions"]["conditions"][0]["rightValue"]

    catalog = load_sku_catalog(CATALOG_PATH)
    raw_doc = (
        "COMMERCIAL INVOICE\n"
        "Invoice No: CI-2026-1001\n"
        "Supplier: Shenzhen Apex Hardware Co., Ltd.\n"
        "Tax ID: VAT-DE-445566\n"
        "Currency: USD\n"
        "Incoterm: FOB Shenzhen\n"
        "LINE: TP-420Pro | 100 | 64.00 | 6400.00\n"
        "LINE: CC-900 | 50 | 30.00 | 1500.00\n"
        "TOTAL: 7900.00\n"
    )
    parsed = parse_invoice_text(raw_doc)
    result = validate_invoice(parsed, catalog, existing_invoice_nos=set())

    assert right_value == result.status == "validated_ready"
