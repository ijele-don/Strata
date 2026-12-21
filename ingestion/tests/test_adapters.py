"""Tests for GENIUS disclosure and PDF attestation adapters."""

from datetime import date
import pytest
from pydantic import ValidationError

from ingestion.src.adapters.genius_disclosure import (
    GeniusDisclosureAdapter,
    GeniusDisclosureDocument,
)
from ingestion.src.adapters.pdf_attestation import PDFAttestationAdapter


def test_genius_document_valid_and_to_bps_map() -> None:
    doc = GeniusDisclosureDocument.model_validate({
        "issuer_id": "circle",
        "as_of": "2026-11-30",
        "total_reserve_usd": 42_000_000_000,
        "categories": [
            {"code": "InsuredBankCash", "amount_usd": 2_100_000_000, "pct_bps": 500},
            {"code": "TBillShort", "amount_usd": 29_400_000_000, "pct_bps": 7000},
            {"code": "ReposOvernight", "amount_usd": 10_500_000_000, "pct_bps": 2500},
        ],
    })
    assert doc.as_of == date(2026, 11, 30)
    bps_map = GeniusDisclosureAdapter().to_bps_map(doc)
    assert bps_map == {"InsuredBankCash": 500, "TBillShort": 7000, "ReposOvernight": 2500}


def test_genius_document_rejects_bad_sum_unknown_duplicate_and_zero_reserve() -> None:
    with pytest.raises(ValidationError, match="must be 10000"):
        GeniusDisclosureDocument.model_validate({
            "issuer_id": "circle",
            "as_of": "2026-11-30",
            "total_reserve_usd": 1000,
            "categories": [{"code": "InsuredBankCash", "amount_usd": 1000, "pct_bps": 9000}],
        })

    with pytest.raises(ValidationError, match="unknown category code"):
        GeniusDisclosureDocument.model_validate({
            "issuer_id": "circle",
            "as_of": "2026-11-30",
            "total_reserve_usd": 1000,
            "categories": [{"code": "MagicCoin", "amount_usd": 1000, "pct_bps": 10000}],
        })

    with pytest.raises(ValidationError, match="duplicate category code"):
        GeniusDisclosureDocument.model_validate({
            "issuer_id": "circle",
            "as_of": "2026-11-30",
            "total_reserve_usd": 1000,
            "categories": [
                {"code": "InsuredBankCash", "amount_usd": 500, "pct_bps": 5000},
                {"code": "InsuredBankCash", "amount_usd": 500, "pct_bps": 5000},
            ],
        })

    with pytest.raises(ValidationError):
        GeniusDisclosureDocument.model_validate({
            "issuer_id": "circle",
            "as_of": "2026-11-30",
            "total_reserve_usd": 0,
            "categories": [{"code": "InsuredBankCash", "amount_usd": 0, "pct_bps": 10000}],
        })


def test_pdf_adapter_table_and_metadata_heuristics() -> None:
    adapter = PDFAttestationAdapter()
    table = [
        ["Asset Type", "Fair Value (USD)", "Share %"],
        ["US Treasury Bills", "$10,000,000", "80%"],
        ["", "", ""],
        ["FDIC Insured Cash", "$2,500,000", "20%"],
    ]
    items = adapter._parse_table(table, page=1)
    assert len(items) == 2
    assert items[0].line_text == "US Treasury Bills"
    assert items[0].raw_amount_text == "$10,000,000"
    assert items[0].raw_pct_text == "80%"

    sample_text = (
        "Independent Accountant's Report by Deloitte & Touche LLP.\n"
        "Reserve composition as of November 30, 2026.\n"
        "Total Reserve Assets: $12,500,000.\n"
    )
    assert adapter._find_as_of(sample_text) == "November 30, 2026"
    assert adapter._find_total(sample_text) == "$12,500,000."
    assert adapter._find_attestor(sample_text).lower() == "deloitte"
