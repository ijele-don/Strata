"""
Strata canonical reserve category taxonomy v1.

This is the single source of truth for all category codes, tier assignments,
and the vocabulary the ML classifier is trained on. Any change to this file
is a taxonomy version bump — the on-chain contracts store the taxonomy version
alongside each snapshot so consumers can reason about version migrations.
"""

from __future__ import annotations

from enum import IntEnum

TAXONOMY_VERSION = 3


class Tier(IntEnum):
    ZERO = 0   # T+0  — immediate liquidity
    ONE = 1    # T+1  — next-day settlement
    TWO = 2    # T+2  — fund redemption gated
    THREE = 3  # Variable / other


# Canonical category code → (tier, sort_key, description)
CANONICAL_CATEGORIES: dict[str, tuple[Tier, int, str]] = {
    # Tier 0
    "InsuredBankCash":    (Tier.ZERO, 0,  "FDIC/NCUA insured bank deposits"),
    "ReposOvernight":     (Tier.ZERO, 1,  "Overnight repurchase agreements"),
    # Tier 1
    "TBillShort":         (Tier.ONE,  2,  "US Treasury bills ≤ 3 months maturity"),
    "NoteShort":          (Tier.ONE,  3,  "US Treasury notes ≤ 12 months residual"),
    # Tier 2
    "MMFGovt":            (Tier.TWO,  4,  "Government money market fund shares"),
    "MMFPrime":           (Tier.TWO,  5,  "Prime / general money market fund shares"),
    "TokenizedFundShare": (Tier.TWO,  6,  "Shares of tokenized money market / Treasury funds"),
    # Tier 3
    "TimeDeposits":       (Tier.THREE, 7, "Fixed-term bank deposits"),
    "CommercialPaper":    (Tier.THREE, 8, "Short-term commercial paper"),
    "Corporate":          (Tier.THREE, 9, "Corporate bonds / notes"),
    "Other":              (Tier.THREE, 10, "Other or unclassified reserve assets"),
    # Taxonomy v2 additions (multi-currency, anchors, uninsured bank risk)
    "SovereignBillShort": (Tier.ONE,   11, "Non-US sovereign treasury bills ≤ 3 months"),
    "CentralBankDeposit": (Tier.ZERO,  12, "Central bank reserve or CBDC deposit"),
    "UninsuredBankCash":  (Tier.TWO,   13, "Uninsured commercial bank deposits"),
    # Taxonomy v3 additions (2026 Stellar dollars & RWAs)
    "PerpHedgedCollateral": (Tier.TWO,   14, "Delta-neutral perp-hedged collateral (e.g. USDe)"),
    "ExchangeCustody":      (Tier.THREE, 15, "CEX or off-exchange margin custody"),
    "EquityETF":            (Tier.TWO,   16, "Tokenized equity or index ETF shares (e.g. JQQQ)"),
}

# Reverse mapping: ordinal → code
ORDINAL_TO_CODE: dict[int, str] = {v[1]: k for k, v in CANONICAL_CATEGORIES.items()}
CODE_TO_ORDINAL: dict[str, int] = {k: v[1] for k, v in CANONICAL_CATEGORIES.items()}


def to_tier(code: str) -> Tier:
    """Return the tier for a canonical category code."""
    info = CANONICAL_CATEGORIES.get(code)
    if info is None:
        raise ValueError(f"Unknown category code: {code!r}")
    return info[0]


def bps_map_to_on_chain(bps_map: dict[str, int]) -> list[tuple[int, int]]:
    """
    Convert a {code → bps} dict to [(ordinal, bps)] sorted by ordinal,
    ready for submission to the CompositionRegistry.publish_snapshot contract call.
    """
    result = []
    for code, bps in bps_map.items():
        ordinal = CODE_TO_ORDINAL.get(code)
        if ordinal is None:
            raise ValueError(f"Unknown category code: {code!r}")
        result.append((ordinal, bps))
    return sorted(result, key=lambda x: x[0])


def validate_bps_map(bps_map: dict[str, int]) -> None:
    """Raise ValueError if the bps map is invalid."""
    if not bps_map:
        raise ValueError("BPS map must not be empty")
    for code, bps in bps_map.items():
        if code not in CANONICAL_CATEGORIES:
            raise ValueError(f"Unknown category code: {code!r}")
        if bps < 0 or bps > 10_000:
            raise ValueError(f"BPS for {code!r} out of range [0, 10000]: {bps}")
    total = sum(bps_map.values())
    if total != 10_000:
        raise ValueError(f"BPS must sum to 10000, got {total}")
