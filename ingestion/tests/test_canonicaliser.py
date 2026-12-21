"""Tests for the canonicaliser module."""

from datetime import date

import pytest

from ingestion.src.canonicaliser.canonicaliser import canonicalise
from ingestion.src.canonicaliser.taxonomy import validate_bps_map


def sample_bps_map() -> dict[str, int]:
    return {
        "InsuredBankCash": 2_500,
        "TBillShort": 5_000,
        "MMFGovt": 2_500,
    }


def test_canonical_hash_is_deterministic() -> None:
    args = dict(
        asset_sac="GA_USDC",
        issuer_id="circle",
        as_of=date(2026, 11, 30),
        bps_map=sample_bps_map(),
        total_reserve_usd_cents=100_000_000_000_00,
        report_cid="bafybeicid1234",
        attestor_id="deloitte",
        issuer_sig_hex="aabbcc",
    )
    _, h1 = canonicalise(**args)
    _, h2 = canonicalise(**args)
    assert h1 == h2, "canonical hash must be deterministic"


def test_canonical_hash_changes_on_bps_mutation() -> None:
    base = dict(
        asset_sac="GA_USDC", issuer_id="circle",
        as_of=date(2026, 11, 30),
        bps_map=sample_bps_map(),
        total_reserve_usd_cents=100_000_000_000_00,
        report_cid="bafybeicid", attestor_id="", issuer_sig_hex="",
    )
    _, h1 = canonicalise(**base)
    mutated = dict(**base)
    mutated["bps_map"] = {"InsuredBankCash": 5_000, "TBillShort": 5_000}
    _, h2 = canonicalise(**mutated)
    assert h1 != h2


def test_validate_bps_map_rejects_noncanonical_code() -> None:
    with pytest.raises(ValueError, match="Unknown"):
        validate_bps_map({"FakeBond": 10_000})


def test_validate_bps_map_rejects_wrong_sum() -> None:
    with pytest.raises(ValueError, match="10000"):
        validate_bps_map({"InsuredBankCash": 9_000})


def test_snapshot_is_attested_flag() -> None:
    s, _ = canonicalise(
        asset_sac="GA_X", issuer_id="i",
        as_of=date(2026, 1, 1),
        bps_map={"InsuredBankCash": 10_000},
        total_reserve_usd_cents=100,
        report_cid="cid", attestor_id="deloitte", issuer_sig_hex="",
    )
    assert s.is_attested is True

    s2, _ = canonicalise(
        asset_sac="GA_X", issuer_id="i",
        as_of=date(2026, 1, 1),
        bps_map={"InsuredBankCash": 10_000},
        total_reserve_usd_cents=100,
        report_cid="cid", attestor_id="", issuer_sig_hex="",
    )
    assert s2.is_attested is False


def test_composition_entries_are_sorted_by_ordinal() -> None:
    bps = {"MMFGovt": 5_000, "InsuredBankCash": 5_000}
    s, _ = canonicalise(
        asset_sac="GA_X", issuer_id="i",
        as_of=date(2026, 1, 1),
        bps_map=bps,
        total_reserve_usd_cents=100,
        report_cid="cid", attestor_id="", issuer_sig_hex="",
    )
    ordinals = [e["ordinal"] for e in s.composition]
    assert ordinals == sorted(ordinals), "composition entries must be sorted by ordinal"


def test_validate_bps_map_rejects_empty_and_negative() -> None:
    with pytest.raises(ValueError, match="empty"):
        validate_bps_map({})
    with pytest.raises(ValueError, match="out of range"):
        validate_bps_map({"InsuredBankCash": 15_000, "TBillShort": -5_000})


def test_canonicalise_rejects_non_positive_reserve() -> None:
    with pytest.raises(ValueError, match="positive"):
        canonicalise(
            asset_sac="GA_X", issuer_id="i",
            as_of=date(2026, 1, 1),
            bps_map={"InsuredBankCash": 10_000},
            total_reserve_usd_cents=0,
            report_cid="cid", attestor_id="", issuer_sig_hex="",
        )
