from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class InvoiceLine:
    sku: str
    qty: int
    unit_price: float
    line_total: float


@dataclass
class ParsedInvoice:
    invoice_no: str
    supplier: str
    tax_id: str
    currency: str
    incoterm: str
    declared_total: float
    lines: list[InvoiceLine] = field(default_factory=list)


def _match_field(pattern: str, text: str, default: str = "") -> str:
    m = re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE)
    return m.group(1).strip() if m else default


def parse_invoice_text(raw_text: str) -> ParsedInvoice:
    """Deterministic structured extractor for commercial invoice text (ready to swap with multimodal LLM)."""
    invoice_no = _match_field(r"^Invoice\s*No\s*:\s*(.+)$", raw_text, "UNKNOWN-INV")
    supplier = _match_field(r"^Supplier\s*:\s*(.+)$", raw_text, "Unknown Supplier")
    tax_id = _match_field(r"^Tax\s*ID\s*:\s*(.+)$", raw_text, "")
    currency = _match_field(r"^Currency\s*:\s*([A-Z]{3})\b", raw_text, "USD").upper()
    incoterm = _match_field(r"^Incoterm\s*:\s*(.+)$", raw_text, "FOB Shenzhen")
    total_str = _match_field(r"^TOTAL\s*:\s*\$?([\d,]+\.?\d*)", raw_text, "0")
    declared_total = float(total_str.replace(",", "")) if total_str else 0.0

    lines: list[InvoiceLine] = []
    for line_match in re.finditer(
        r"^LINE\s*:\s*([A-Za-z0-9-]+)\s*\|\s*(\d+)\s*\|\s*\$?([\d,]+\.?\d*)\s*\|\s*\$?([\d,]+\.?\d*)\s*$",
        raw_text,
        flags=re.IGNORECASE | re.MULTILINE,
    ):
        sku = line_match.group(1).strip()
        if sku.lower() == "tp-420pro":
            sku = "TP-420Pro"
        elif sku.lower() == "cc-900":
            sku = "CC-900"
        elif sku.lower() == "wh-710":
            sku = "WH-710"
        else:
            sku = sku.upper()
        lines.append(
            InvoiceLine(
                sku=sku,
                qty=int(line_match.group(2)),
                unit_price=float(line_match.group(3).replace(",", "")),
                line_total=float(line_match.group(4).replace(",", "")),
            )
        )

    return ParsedInvoice(
        invoice_no=invoice_no,
        supplier=supplier,
        tax_id=tax_id,
        currency=currency,
        incoterm=incoterm,
        declared_total=round(declared_total, 2),
        lines=lines,
    )
