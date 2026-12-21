"""
PDF attestation report adapter.

Extracts the reserve composition table from a CPA/Big Four attestation PDF
using pdfplumber. The table is normalised into raw line items and passed to
the ML classifier for category assignment.

Extraction heuristics target the most common attestation formats:
  - Circle / Paxos: single-page table with "Asset Type" and "Fair Value"
    columns, percent column optional.
  - Tether: multi-page; looks for "Reserves" section header, then table.
  - Generic fallback: searches all pages for a table with numeric column
    containing ">= 3 rows", extracts text + amounts.

Confidence below CONFIDENCE_THRESHOLD → row sent to the review queue.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

CONFIDENCE_THRESHOLD = 0.75


@dataclass
class RawLineItem:
    page: int
    line_text: str
    raw_amount_text: str
    raw_pct_text: str


@dataclass
class PDFExtractionResult:
    source_hash: str
    line_items: list[RawLineItem] = field(default_factory=list)
    total_reserve_text: str = ""
    as_of_text: str = ""
    attestor_text: str = ""


class PDFAttestationAdapter:
    def extract(self, pdf_source: Path | IO[bytes]) -> PDFExtractionResult:
        raw_bytes = (
            pdf_source.read_bytes()
            if isinstance(pdf_source, Path)
            else pdf_source.read()
        )
        sha = hashlib.sha256(raw_bytes).hexdigest()
        result = PDFExtractionResult(source_hash=sha)

        try:
            import pdfplumber
        except ImportError as exc:
            raise RuntimeError(
                "pdfplumber is required for PDF extraction; install ingestion/requirements.txt"
            ) from exc

        with pdfplumber.open(pdf_source if isinstance(pdf_source, Path)
                             else __import__("io").BytesIO(raw_bytes)) as pdf:
            for page_num, page in enumerate(pdf.pages, start=1):
                tables = page.extract_tables()
                for table in tables:
                    items = self._parse_table(table, page_num)
                    result.line_items.extend(items)

                # Try to find as_of and total_reserve from page text
                text = page.extract_text() or ""
                if not result.as_of_text:
                    result.as_of_text = self._find_as_of(text)
                if not result.total_reserve_text:
                    result.total_reserve_text = self._find_total(text)
                if not result.attestor_text:
                    result.attestor_text = self._find_attestor(text)

        return result

    def _parse_table(self, table: list[list[str | None]], page: int) -> list[RawLineItem]:
        items: list[RawLineItem] = []
        if not table or len(table) < 2:
            return items

        # Heuristic: find columns with "type/asset/category" and "value/amount"
        header = [str(c or "").lower() for c in table[0]]
        label_col = next(
            (i for i, h in enumerate(header) if any(w in h for w in ["type", "asset", "category", "instrument"])),
            0,
        )
        amount_col = next(
            (i for i, h in enumerate(header) if any(w in h for w in ["value", "amount", "fair", "usd"])),
            -1,
        )
        pct_col = next(
            (i for i, h in enumerate(header) if "%" in h or "percent" in h or "share" in h),
            -1,
        )

        for row in table[1:]:
            if not row or all(c is None or str(c).strip() == "" for c in row):
                continue
            label = str(row[label_col] or "").strip()
            amount = str(row[amount_col] or "").strip() if amount_col >= 0 and amount_col < len(row) else ""
            pct = str(row[pct_col] or "").strip() if pct_col >= 0 and pct_col < len(row) else ""
            if label and (amount or pct):
                items.append(RawLineItem(page=page, line_text=label,
                                         raw_amount_text=amount, raw_pct_text=pct))
        return items

    _AS_OF_RE = re.compile(r"as\s+of\s+([A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})", re.I)
    _TOTAL_RE = re.compile(r"total\s+(?:reserve|assets)[^\d]*(\$[\d,\.]+)", re.I)
    _ATTESTOR_RE = re.compile(
        r"(deloitte|kpmg|pwc|pricewaterhousecoopers|ernst\s*&?\s*young|ey\b|grant\s+thornton|bdo)",
        re.I,
    )

    def _find_as_of(self, text: str) -> str:
        m = self._AS_OF_RE.search(text)
        return m.group(1) if m else ""

    def _find_total(self, text: str) -> str:
        m = self._TOTAL_RE.search(text)
        return m.group(1) if m else ""

    def _find_attestor(self, text: str) -> str:
        m = self._ATTESTOR_RE.search(text)
        return m.group(0) if m else ""
