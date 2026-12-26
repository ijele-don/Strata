"""
Canonicaliser — produces a deterministic, schema-valid composition snapshot
ready for IPFS pinning and on-chain publication.

Inputs:
  - bps_map: {category_code → bps} from the adapter or ML classifier
  - as_of: date
  - total_reserve_usd_cents: int
  - report_cid: IPFS CID
  - report_hash: hex SHA-256 of source document
  - attestor_id: registered attestor ID or "" for issuer-only
  - issuer_sig_hex: hex Ed25519 signature

Outputs:
  - CanonicalSnapshot (Pydantic model, json-serialisable)
  - sha256 of the canonical JSON (the report_hash committed on-chain)

Determinism contract:
  - JSON keys are in alphabetical order.
  - Category entries are sorted by ordinal ascending.
  - No floating-point values — all amounts in integer cents.
  - Taxonomy version is embedded.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from typing import Any

from pydantic import BaseModel

from .taxonomy import (
    CANONICAL_CATEGORIES,
    ORDINAL_TO_CODE,
    TAXONOMY_VERSION,
    bps_map_to_on_chain,
    validate_bps_map,
)


class CanonicalSnapshot(BaseModel):
    taxonomy_version: int
    asset_sac: str
    issuer_id: str
    currency: str = "USD"
    as_of: str                    # ISO 8601 date string
    total_reserve_usd_cents: int
    max_single_custodian_bps: int = 0
    bridge_exposure_bps: int = 0
    composition: list[dict[str, Any]]  # [{ordinal, code, bps, tier}]
    report_cid: str
    attestor_id: str
    is_attested: bool
    attestor_sig_hex: str = ""
    issuer_sig_hex: str


def canonicalise(
    *,
    asset_sac: str,
    issuer_id: str,
    as_of: date,
    bps_map: dict[str, int],
    total_reserve_usd_cents: int,
    report_cid: str,
    attestor_id: str,
    issuer_sig_hex: str,
    currency: str = "USD",
    max_single_custodian_bps: int = 0,
    bridge_exposure_bps: int = 0,
    attestor_sig_hex: str = "",
) -> tuple[CanonicalSnapshot, str]:
    """
    Build and hash a canonical snapshot.

    Returns (snapshot, sha256_hex).
    The sha256_hex is the report_hash committed on-chain alongside the CID.
    """
    validate_bps_map(bps_map)
    if total_reserve_usd_cents <= 0:
        raise ValueError(
            f"total_reserve_usd_cents must be positive, got {total_reserve_usd_cents}"
        )
    if max_single_custodian_bps < 0 or max_single_custodian_bps > 10_000:
        raise ValueError(
            f"max_single_custodian_bps must be in [0, 10000], got {max_single_custodian_bps}"
        )
    if bridge_exposure_bps < 0 or bridge_exposure_bps > 10_000:
        raise ValueError(
            f"bridge_exposure_bps must be in [0, 10000], got {bridge_exposure_bps}"
        )

    pairs = bps_map_to_on_chain(bps_map)
    composition = [
        {
            "ordinal": ordinal,
            "code": (code := ORDINAL_TO_CODE[ordinal]),
            "bps": bps,
            "tier": CANONICAL_CATEGORIES[code][0].value,
        }
        for ordinal, bps in pairs
    ]

    snapshot = CanonicalSnapshot(
        taxonomy_version=TAXONOMY_VERSION,
        asset_sac=asset_sac,
        issuer_id=issuer_id,
        currency=currency,
        as_of=as_of.isoformat(),
        total_reserve_usd_cents=total_reserve_usd_cents,
        max_single_custodian_bps=max_single_custodian_bps,
        bridge_exposure_bps=bridge_exposure_bps,
        composition=composition,
        report_cid=report_cid,
        attestor_id=attestor_id,
        is_attested=bool(attestor_id),
        attestor_sig_hex=attestor_sig_hex,
        issuer_sig_hex=issuer_sig_hex,
    )

    # Deterministic serialisation: sorted keys, no indentation
    canonical_json = snapshot.model_dump_json(indent=None)
    parsed = json.loads(canonical_json)
    canonical_str = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
    sha256 = hashlib.sha256(canonical_str.encode()).hexdigest()

    return snapshot, sha256
