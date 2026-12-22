from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.parser import ParsedInvoice


@dataclass
class Discrepancy:
    code: str
    severity: str
    message: str
    field: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "field": self.field,
        }


@dataclass
class ValidationResult:
    status: str
    computed_total: float
    discrepancies: list[Discrepancy] = field(default_factory=list)
    erp_payload: dict[str, Any] = field(default_factory=dict)


def load_sku_catalog(catalog_path: Path) -> dict[str, dict[str, Any]]:
    items = json.loads(catalog_path.read_text(encoding="utf-8"))
    return {item["sku"]: item for item in items}


def validate_invoice(
    parsed: ParsedInvoice,
    catalog: dict[str, dict[str, Any]],
    *,
    existing_invoice_nos: set[str],
) -> ValidationResult:
    """Zero-hallucination deterministic rule engine blocking bad invoices before ERP posting."""
    discrepancies: list[Discrepancy] = []
    computed_total = 0.0

    if not parsed.invoice_no or parsed.invoice_no == "UNKNOWN-INV":
        discrepancies.append(
            Discrepancy(
                code="MISSING_INVOICE_NO",
                severity="high",
                message="Invoice number could not be extracted.",
                field="invoice_no",
            )
        )
    elif parsed.invoice_no in existing_invoice_nos:
        discrepancies.append(
            Discrepancy(
                code="DUPLICATE_INVOICE",
                severity="high",
                message=f"Invoice {parsed.invoice_no} already exists in ERP intake queue.",
                field="invoice_no",
            )
        )

    if not parsed.tax_id or not re.match(r"^(?:VAT|EIN|TAX|USCC)-[A-Z]{2}-[A-Z0-9-]{4,16}$", parsed.tax_id):
        discrepancies.append(
            Discrepancy(
                code="INVALID_TAX_ID",
                severity="medium",
                message=f"Supplier tax ID '{parsed.tax_id or 'EMPTY'}' failed format check.",
                field="tax_id",
            )
        )

    if parsed.currency != "USD":
        discrepancies.append(
            Discrepancy(
                code="CURRENCY_MISMATCH",
                severity="high",
                message=f"Expected USD master catalog currency, received {parsed.currency}.",
                field="currency",
            )
        )

    if not parsed.lines:
        discrepancies.append(
            Discrepancy(
                code="EMPTY_LINE_ITEMS",
                severity="high",
                message="No structured invoice line items extracted.",
                field="lines",
            )
        )

    for idx, line in enumerate(parsed.lines, start=1):
        expected_line_total = round(line.qty * line.unit_price, 2)
        computed_total += expected_line_total

        if abs(expected_line_total - line.line_total) > 0.01:
            discrepancies.append(
                Discrepancy(
                    code="LINE_MATH_MISMATCH",
                    severity="high",
                    message=(
                        f"Line {idx} ({line.sku}): {line.qty} x {line.unit_price:.2f} = "
                        f"{expected_line_total:.2f}, but document states {line.line_total:.2f}."
                    ),
                    field=f"lines[{idx - 1}]",
                )
            )

        sku_meta = catalog.get(line.sku)
        if not sku_meta:
            discrepancies.append(
                Discrepancy(
                    code="UNKNOWN_SKU",
                    severity="high",
                    message=f"Line {idx}: SKU '{line.sku}' is not registered in ERP master catalog.",
                    field=f"lines[{idx - 1}].sku",
                )
            )
        else:
            min_p = float(sku_meta["min_unit_price"])
            max_p = float(sku_meta["max_unit_price"])
            if line.unit_price < min_p or line.unit_price > max_p:
                discrepancies.append(
                    Discrepancy(
                        code="PRICE_OUT_OF_BAND",
                        severity="medium",
                        message=(
                            f"Line {idx} ({line.sku}): unit price {line.unit_price:.2f} is outside "
                            f"approved contract band [{min_p:.2f}, {max_p:.2f}]."
                        ),
                        field=f"lines[{idx - 1}].unit_price",
                    )
                )

    computed_total = round(computed_total, 2)
    if abs(computed_total - parsed.declared_total) > 0.01:
        discrepancies.append(
            Discrepancy(
                code="GRAND_TOTAL_MISMATCH",
                severity="high",
                message=(
                    f"Declared total {parsed.declared_total:.2f} does not match "
                    f"computed line sum {computed_total:.2f}."
                ),
                field="declared_total",
            )
        )

    status = "validated_ready" if not discrepancies else "needs_review"
    erp_payload = {
        "endpoint": "/v1/ap/invoices/post",
        "invoice_no": parsed.invoice_no,
        "supplier": parsed.supplier,
        "tax_id": parsed.tax_id,
        "currency": parsed.currency,
        "incoterm": parsed.incoterm,
        "declared_total": parsed.declared_total,
        "computed_total": computed_total,
        "line_count": len(parsed.lines),
        "validation_passed": status == "validated_ready",
        "lines": [
            {
                "sku": line.sku,
                "qty": line.qty,
                "unit_price": line.unit_price,
                "line_total": line.line_total,
                "hs_code": catalog.get(line.sku, {}).get("hs_code"),
            }
            for line in parsed.lines
        ],
    }

    return ValidationResult(
        status=status,
        computed_total=computed_total,
        discrepancies=discrepancies,
        erp_payload=erp_payload,
    )
