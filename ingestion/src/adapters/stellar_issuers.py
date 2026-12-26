"""
Real-world Stellar ecosystem reserve adapters.

Covers the three primary asset classes on Stellar:
  1. CircleReserveAdapter — USDC / EURC reserve transparency breakdowns
     (Circle Reserve Fund T-bills, overnight repos, insured vs. uninsured bank cash).
  2. TokenizedFundAdapter — Tokenized Treasury / MMF funds (Franklin Templeton
     BENJI/FOBXX, Ondo USDY/OUSG).
  3. StellarAnchorAdapter — Regional fiat anchors (EUR, BRL, NGN, ARS, etc.)
     combining `stellar.toml` metadata with reserve disclosure payloads.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, Field

from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES


def _normalise_amounts_to_bps(amounts: dict[str, float]) -> dict[str, int]:
    """
    Convert non-negative {category_code: usd_amount} into integer bps summing
    to exactly 10 000 using largest-remainder allocation.
    """
    positive = {k: v for k, v in amounts.items() if v > 0}
    if not positive:
        raise ValueError("At least one positive reserve holding is required")
    for k in positive:
        if k not in CANONICAL_CATEGORIES:
            raise ValueError(f"Unknown category code: {k!r}")

    total = sum(positive.values())
    raw = {k: (v / total) * 10_000 for k, v in positive.items()}
    floored = {k: int(val) for k, val in raw.items()}
    remainder = 10_000 - sum(floored.values())

    # Distribute remaining bps by largest fractional remainder
    by_frac = sorted(raw.keys(), key=lambda k: raw[k] - floored[k], reverse=True)
    for k in by_frac[:remainder]:
        floored[k] += 1
    return floored


class CustodianHolding(BaseModel):
    custodian: str
    category: str
    amount_usd: float = Field(ge=0)


class NormalisedReserveReport(BaseModel):
    issuer_id: str
    currency: str
    asset_class: str
    as_of: date
    total_reserve_usd_cents: int
    bps_map: dict[str, int]
    max_single_custodian_bps: int
    bridge_exposure_bps: int = 0


# ── 1. Circle USDC / EURC Adapter ─────────────────────────────────────────────

class CircleReservePayload(BaseModel):
    issuer_id: str = "circle"
    currency: str = "USD"
    as_of: date
    treasury_bills_usd: float = Field(ge=0, default=0)
    overnight_repos_usd: float = Field(ge=0, default=0)
    insured_bank_cash_usd: float = Field(ge=0, default=0)
    uninsured_bank_cash_usd: float = Field(ge=0, default=0)
    custodian_cash_usd: dict[str, float] = Field(default_factory=dict)


class CircleReserveAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = CircleReservePayload.model_validate(payload)
        amounts = {
            "TBillShort": doc.treasury_bills_usd,
            "ReposOvernight": doc.overnight_repos_usd,
            "InsuredBankCash": doc.insured_bank_cash_usd,
            "UninsuredBankCash": doc.uninsured_bank_cash_usd,
        }
        total_usd = sum(amounts.values())
        if total_usd <= 0:
            raise ValueError("Circle reserve total must be positive")

        bps_map = _normalise_amounts_to_bps(amounts)

        max_cust_usd = max(doc.custodian_cash_usd.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="Stablecoin",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
        )


# ── 1b. Paxos PYUSD Adapter ───────────────────────────────────────────────────

class PyusdReservePayload(BaseModel):
    issuer_id: str = "paxos"
    currency: str = "USD"
    as_of: date
    us_treasury_repos_usd: float = Field(ge=0, default=0)
    us_treasury_bills_usd: float = Field(ge=0, default=0)
    insured_bank_cash_usd: float = Field(ge=0, default=0)
    uninsured_bank_cash_usd: float = Field(ge=0, default=0)
    custodian_cash_usd: dict[str, float] = Field(default_factory=dict)


class PyusdReserveAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = PyusdReservePayload.model_validate(payload)
        amounts = {
            "ReposOvernight": doc.us_treasury_repos_usd,
            "TBillShort": doc.us_treasury_bills_usd,
            "InsuredBankCash": doc.insured_bank_cash_usd,
            "UninsuredBankCash": doc.uninsured_bank_cash_usd,
        }
        total_usd = sum(amounts.values())
        if total_usd <= 0:
            raise ValueError("PYUSD reserve total must be positive")

        bps_map = _normalise_amounts_to_bps(amounts)
        max_cust_usd = max(doc.custodian_cash_usd.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="Stablecoin",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
        )


# ── 2. Tokenized Fund Adapter (BENJI / Ondo) ──────────────────────────────────

class TokenizedFundPayload(BaseModel):
    issuer_id: str
    currency: str = "USD"
    as_of: date
    holdings: list[CustodianHolding]


class TokenizedFundAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = TokenizedFundPayload.model_validate(payload)
        if not doc.holdings:
            raise ValueError("Tokenized fund holdings must not be empty")

        by_cat: dict[str, float] = {}
        by_custodian: dict[str, float] = {}
        total_usd = 0.0
        for h in doc.holdings:
            by_cat[h.category] = by_cat.get(h.category, 0.0) + h.amount_usd
            by_custodian[h.custodian] = by_custodian.get(h.custodian, 0.0) + h.amount_usd
            total_usd += h.amount_usd

        if total_usd <= 0:
            raise ValueError("Tokenized fund total must be positive")

        bps_map = _normalise_amounts_to_bps(by_cat)
        max_cust_usd = max(by_custodian.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="TokenizedFund",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
        )


# ── 3. Stellar Regional Anchor Adapter ────────────────────────────────────────

class StellarAnchorPayload(BaseModel):
    issuer_id: str
    currency: str
    as_of: date
    home_domain: str = ""
    holdings: list[CustodianHolding]


class StellarAnchorAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = StellarAnchorPayload.model_validate(payload)
        if not doc.currency.strip():
            raise ValueError("Regional anchor currency must not be empty")
        if not doc.holdings:
            raise ValueError("Regional anchor holdings must not be empty")

        by_cat: dict[str, float] = {}
        by_custodian: dict[str, float] = {}
        total_usd = 0.0
        for h in doc.holdings:
            by_cat[h.category] = by_cat.get(h.category, 0.0) + h.amount_usd
            by_custodian[h.custodian] = by_custodian.get(h.custodian, 0.0) + h.amount_usd
            total_usd += h.amount_usd

        if total_usd <= 0:
            raise ValueError("Regional anchor reserve total must be positive")

        bps_map = _normalise_amounts_to_bps(by_cat)
        max_cust_usd = max(by_custodian.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="RegionalAnchor",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
        )


# ── 4. Synthetic Dollar Adapter (USDe) ────────────────────────────────────────

class SyntheticDollarPayload(BaseModel):
    issuer_id: str = "ethena"
    currency: str = "USD"
    as_of: date
    perp_hedged_collateral_usd: float = Field(ge=0, default=0)
    exchange_custody_usd: float = Field(ge=0, default=0)
    liquid_stablecoin_usd: float = Field(ge=0, default=0)
    custodian_usd: dict[str, float] = Field(default_factory=dict)
    bridge_exposure_bps: int = Field(ge=0, le=10_000, default=0)


class SyntheticDollarAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = SyntheticDollarPayload.model_validate(payload)
        amounts = {
            "PerpHedgedCollateral": doc.perp_hedged_collateral_usd,
            "ExchangeCustody": doc.exchange_custody_usd,
            "InsuredBankCash": doc.liquid_stablecoin_usd,
        }
        total_usd = sum(amounts.values())
        if total_usd <= 0:
            raise ValueError("Synthetic dollar reserve total must be positive")

        bps_map = _normalise_amounts_to_bps(amounts)
        max_cust_usd = max(doc.custodian_usd.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="SyntheticDollar",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
            bridge_exposure_bps=doc.bridge_exposure_bps,
        )


# ── 5. Bridged Dollar Adapter (USDT0 via LayerZero / Axelar) ──────────────────

class BridgedDollarPayload(BaseModel):
    issuer_id: str = "tether-usdt0"
    currency: str = "USD"
    as_of: date
    bridge_exposure_bps: int = Field(ge=0, le=10_000, default=10_000)
    holdings: list[CustodianHolding]


class BridgedDollarAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = BridgedDollarPayload.model_validate(payload)
        if not doc.holdings:
            raise ValueError("Bridged dollar holdings must not be empty")

        by_cat: dict[str, float] = {}
        by_custodian: dict[str, float] = {}
        total_usd = 0.0
        for h in doc.holdings:
            by_cat[h.category] = by_cat.get(h.category, 0.0) + h.amount_usd
            by_custodian[h.custodian] = by_custodian.get(h.custodian, 0.0) + h.amount_usd
            total_usd += h.amount_usd

        if total_usd <= 0:
            raise ValueError("Bridged dollar reserve total must be positive")

        bps_map = _normalise_amounts_to_bps(by_cat)
        max_cust_usd = max(by_custodian.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="BridgedDollar",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
            bridge_exposure_bps=doc.bridge_exposure_bps,
        )


# ── 6. Yield-Bearing Stablecoin Adapter (YLDS / MGUSD) ────────────────────────

class YieldStablecoinPayload(BaseModel):
    issuer_id: str = "figure-ylds"
    currency: str = "USD"
    as_of: date
    holdings: list[CustodianHolding]


class YieldStablecoinAdapter:
    def parse(self, payload: dict[str, Any]) -> NormalisedReserveReport:
        doc = YieldStablecoinPayload.model_validate(payload)
        if not doc.holdings:
            raise ValueError("Yield stablecoin holdings must not be empty")

        by_cat: dict[str, float] = {}
        by_custodian: dict[str, float] = {}
        total_usd = 0.0
        for h in doc.holdings:
            by_cat[h.category] = by_cat.get(h.category, 0.0) + h.amount_usd
            by_custodian[h.custodian] = by_custodian.get(h.custodian, 0.0) + h.amount_usd
            total_usd += h.amount_usd

        if total_usd <= 0:
            raise ValueError("Yield stablecoin reserve total must be positive")

        bps_map = _normalise_amounts_to_bps(by_cat)
        max_cust_usd = max(by_custodian.values(), default=0.0)
        max_cust_bps = min(10_000, int(round((max_cust_usd / total_usd) * 10_000)))

        return NormalisedReserveReport(
            issuer_id=doc.issuer_id,
            currency=doc.currency.upper(),
            asset_class="Stablecoin",
            as_of=doc.as_of,
            total_reserve_usd_cents=int(round(total_usd * 100)),
            bps_map=bps_map,
            max_single_custodian_bps=max_cust_bps,
        )
