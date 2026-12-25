# doc-to-erp-gate

Deterministic **FastAPI + Docker** invoice & packing-list validation gate designed to sit **between LLM extraction / n8n workflows and your ERP or accounting system**.

LLMs are great at extracting messy PDFs and email text — and terrible at guaranteeing arithmetic, SKU validity, currency rules, and duplicate checks. `doc-to-erp-gate` enforces those rules in plain Python before any record touches your ERP.

```text
Email / PDF / Webhook
        │
        ▼
  n8n Workflow (n8n/doc-to-erp-validation-workflow.json)
        │  POST /api/documents
        ▼
  doc-to-erp-gate (FastAPI + Deterministic Rules + SQLite Audit Log)
        ├── status == "validated_ready"  ──► POST /api/documents/{id}/post-erp (200 OK)
        └── status == "needs_review"   ──► 422 Blocked + discrepancies JSON (human override required)
```

## Key Features

- **Zero-Hallucination Math & Master-Data Gate:** Verifies `qty × unit_price = line_total`, sum vs. declared invoice total, SKU allowlist + price bands (`data/sku_catalog.json`), currency/tax ID presence, and duplicate invoice numbers.
- **Explicit Override Audit Trail:** Blocked invoices return `422` if pushed without an explicit `override_reason`. Every pass, block, and manual override is persisted in SQLite (`GET /api/audit-logs`).
- **Ready-to-Import n8n Workflow:** Drop [`n8n/doc-to-erp-validation-workflow.json`](./n8n/doc-to-erp-validation-workflow.json) directly into self-hosted or cloud n8n.
- **Built-in Review Console & CSV Export:** Simple local web UI at `/` and Excel-friendly UTF-8 BOM export at `GET /api/documents/export.csv`.

## Quick Start (Docker Compose)

```bash
docker compose up --build -d
```

Open `http://127.0.0.1:8011` and click **Load 3 Trade Invoices** (or inspect OpenAPI docs at `http://127.0.0.1:8011/docs`).

## Run Locally & Test

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -v
```

Start the dev server:

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8011
```

## API Endpoints

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/documents` | Parse and deterministically validate raw invoice text (`raw_text`) |
| `POST` | `/api/documents/seed` | Idempotently load 3 sample invoices (1 clean pass, 2 error triggers; skips existing invoice numbers) |
| `GET` | `/api/documents` | List ingested documents and validation statuses |
| `POST` | `/api/documents/{doc_id}/post-erp` | Post clean doc to ERP (blocks dirty docs with `422` unless `override_reason` is supplied) |
| `GET` | `/api/documents/export.csv` | Download UTF-8 BOM reconciliation CSV |
| `GET` | `/api/audit-logs` | Inspect pass/block/override audit events |
| `GET` | `/api/metrics` | Summary pipeline metrics |
| `POST` | `/api/reset` | Reset demo database and audit logs |

## Import into n8n

1. Ensure n8n can reach `http://doc-to-erp:8011` (place both on the same Docker network, or swap the host URL in the two HTTP Request nodes).
2. In n8n, open **Workflows → Import from File** and select `n8n/doc-to-erp-validation-workflow.json`.
3. Send a sample request to your Webhook URL:

```bash
curl -X POST http://localhost:5678/webhook-test/invoice-gate \
  -H "Content-Type: application/json" \
  -d '{"raw_text": "COMMERCIAL INVOICE\nInvoice No: CI-2026-9001\nSupplier: Example Co\nTax ID: VAT-DE-12345\nCurrency: USD\nIncoterm: FOB\nLINE: TP-420Pro | 10 | 64.00 | 640.00\nTOTAL: 640.00"}'
```

## Need This Wired Into Your Real ERP or n8n Stack?

Try the live browser sandboxes (PII masking, deterministic invoice gate, RBAC RAG) or request a **fixed-scope 10-day pilot**:

- **Live Sandboxes:** [https://www.luckydao.me/?ref=github#/systems](https://www.luckydao.me/?ref=github#/systems)
- **Async Brief / Contact:** [https://www.luckydao.me/?ref=github#/contact](https://www.luckydao.me/?ref=github#/contact) · `x7zachary@gmail.com`

## License

MIT License — see [LICENSE](./LICENSE).
