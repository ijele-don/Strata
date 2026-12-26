"""Tests for real Stellar ecosystem issuer adapters and as_of freshness."""

from datetime import date, datetime, timedelta, timezone

from ingestion.src.adapters.stellar_issuers import (
    CircleReserveAdapter,
    StellarAnchorAdapter,
    TokenizedFundAdapter,
)
from ingestion.src.db.store import compute_freshness_class


def test_circle_reserve_adapter_normalises_bps_and_custodian_concentration() -> None:
    report = CircleReserveAdapter().parse({
        "issuer_id": "circle",
        "currency": "usd",
        "as_of": "2026-12-01",
        "treasury_bills_usd": 750_000_000,
        "overnight_repos_usd": 150_000_000,
        "insured_bank_cash_usd": 50_000_000,
        "uninsured_bank_cash_usd": 50_000_000,
        "custodian_cash_usd": {"BNY Mellon": 60_000_000, "Citizens": 40_000_000},
    })
    assert report.currency == "USD"
    assert report.asset_class == "Stablecoin"
    assert sum(report.bps_map.values()) == 10_000
    assert report.bps_map["TBillShort"] == 7_500
    assert report.bps_map["UninsuredBankCash"] == 500
    assert report.max_single_custodian_bps == 600


def test_tokenized_fund_and_regional_anchor_adapters() -> None:
    fund = TokenizedFundAdapter().parse({
        "issuer_id": "ondo",
        "currency": "USD",
        "as_of": "2026-12-01",
        "holdings": [
            {"custodian": "StoneX", "category": "TBillShort", "amount_usd": 60_000_000},
            {"custodian": "BlackRock", "category": "TokenizedFundShare", "amount_usd": 40_000_000},
        ],
    })
    assert fund.asset_class == "TokenizedFund"
    assert fund.max_single_custodian_bps == 6_000
    assert sum(fund.bps_map.values()) == 10_000

    anchor = StellarAnchorAdapter().parse({
        "issuer_id": "brla-digital",
        "currency": "brl",
        "as_of": "2026-12-01",
        "home_domain": "brla.digital",
        "holdings": [
            {"custodian": "Banco BTG", "category": "SovereignBillShort", "amount_usd": 7_000_000},
            {"custodian": "Banco Inter", "category": "UninsuredBankCash", "amount_usd": 3_000_000},
        ],
    })
    assert anchor.currency == "BRL"
    assert anchor.asset_class == "RegionalAnchor"
    assert anchor.bps_map["SovereignBillShort"] == 7_000
    assert anchor.max_single_custodian_bps == 7_000


def test_freshness_measured_from_as_of_not_published_at() -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    stale_as_of = date(2026, 12, 20)
    assert compute_freshness_class("Daily", stale_as_of, has_published=True, now=now) == "Lapsed"
    fresh_as_of = (now - timedelta(hours=12)).date()
    assert compute_freshness_class("Daily", fresh_as_of, has_published=True, now=now) == "Daily"
    assert compute_freshness_class("Daily", fresh_as_of, has_published=False, now=now) == "None"
