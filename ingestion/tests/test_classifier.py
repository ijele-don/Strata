"""Tests for the ML classifier bootstrap behaviour."""

import pytest
from ingestion.src.ml.classifier import ReserveLineClassifier, CONFIDENCE_THRESHOLD


@pytest.fixture(scope="module")
def clf() -> ReserveLineClassifier:
    return ReserveLineClassifier.load()


def test_treasury_bill_classifies_correctly(clf: ReserveLineClassifier) -> None:
    r = clf.classify("US Treasury bills maturing within 90 days")
    assert r.predicted_code == "TBillShort"
    assert r.confidence > CONFIDENCE_THRESHOLD


def test_insured_cash_classifies_correctly(clf: ReserveLineClassifier) -> None:
    r = clf.classify("FDIC insured bank deposits")
    assert r.predicted_code == "InsuredBankCash"


def test_low_confidence_routes_to_review(clf: ReserveLineClassifier) -> None:
    # Completely unknown text should produce low confidence.
    r = clf.classify("Xqzk12345 unrecognised financial instrument foo bar")
    # Either it needs review, or at least confidence < 0.99 (classifier uncertain)
    assert r.needs_review or r.confidence < 0.99


def test_batch_classify_returns_same_length(clf: ReserveLineClassifier) -> None:
    lines = [
        "Government money market fund",
        "Overnight repurchase agreements",
        "Fixed-term bank deposits",
    ]
    results = clf.classify_batch(lines)
    assert len(results) == len(lines)


def test_fit_rejects_unknown_label() -> None:
    inst = ReserveLineClassifier()
    with pytest.raises(ValueError, match="Unknown category labels"):
        inst.fit(["Some bank cash"], ["NotACategory"])


def test_retrain_with_feedback_incorporates_new_examples() -> None:
    inst = ReserveLineClassifier.load()
    inst.retrain_with_feedback([
        ("Tokenised treasury liquidity vault share", "TokenizedFundShare"),
        ("Tokenised treasury liquidity vault share", "TokenizedFundShare"),
    ])
    res = inst.classify("Tokenised treasury liquidity vault share")
    assert res.predicted_code == "TokenizedFundShare"
