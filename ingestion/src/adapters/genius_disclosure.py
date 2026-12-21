"""
GENIUS Act monthly composition disclosure adapter.

The GENIUS Act mandates that permitted payment stablecoin issuers publish
monthly reserve composition on their website including amount and category
breakdown. This adapter fetches the issuer's well-known disclosure URL
(registered per asset in Strata's config), parses the structured JSON
format, and returns a RawDocument ready for the classifier.

Well-known URL convention:
  https://<issuer_domain>/.well-known/strata-composition.json

Document format (issuer-published, not yet attested):
{
  "issuer_id": "circle",
  "as_of": "2026-11-30",
  "total_reserve_usd": 42000000000,
  "categories": [
    {"code": "InsuredBankCash", "amount_usd": 2100000000, "pct_bps": 500},
    {"code": "TBillShort",      "amount_usd": 29400000000, "pct_bps": 7000},
    {"code": "ReposOvernight",  "amount_usd": 10500000000, "pct_bps": 2500}
  ],
  "issuer_sig_hex": "..."
}

The adapter validates that bps sum to 10 000 and that all codes are in the
canonical taxonomy before returning. Documents failing validation are routed
to the review queue.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES, to_tier


# ── Models ────────────────────────────────────────────────────────────────────

class CategoryItem(BaseModel):
    code: str
    amount_usd: float
    pct_bps: int = Field(ge=0, le=10_000)


class GeniusDisclosureDocument(BaseModel):
    issuer_id: str
    as_of: date
    total_reserve_usd: float = Field(gt=0)
    categories: list[CategoryItem]
    issuer_sig_hex: str = ""

    @field_validator("categories")
    @classmethod
    def bps_sum_to_10000(cls, v: list[CategoryItem]) -> list[CategoryItem]:
        total = sum(c.pct_bps for c in v)
        if total != 10_000:
            raise ValueError(f"category bps sum to {total}, must be 10000")
        return v

    @field_validator("categories")
    @classmethod
    def all_codes_canonical_and_unique(cls, v: list[CategoryItem]) -> list[CategoryItem]:
        seen: set[str] = set()
        for item in v:
            if item.code not in CANONICAL_CATEGORIES:
                raise ValueError(f"unknown category code: {item.code!r}")
            if item.code in seen:
                raise ValueError(f"duplicate category code: {item.code!r}")
            seen.add(item.code)
        return v


# ── Adapter ───────────────────────────────────────────────────────────────────

class GeniusDisclosureAdapter:
    def __init__(self, timeout: float = 15.0) -> None:
        self._client = httpx.AsyncClient(timeout=timeout)

    async def fetch(self, issuer_domain: str) -> GeniusDisclosureDocument:
        url = f"https://{issuer_domain}/.well-known/strata-composition.json"
        resp = await self._client.get(url)
        resp.raise_for_status()
        return GeniusDisclosureDocument.model_validate(resp.json())

    def to_bps_map(self, doc: GeniusDisclosureDocument) -> dict[str, int]:
        """Return {category_code → bps} from the validated document."""
        return {c.code: c.pct_bps for c in doc.categories}

    async def close(self) -> None:
        await self._client.aclose()
