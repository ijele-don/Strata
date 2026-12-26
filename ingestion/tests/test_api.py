"""Integration tests for the Strata ingestion FastAPI surface and review queue."""

from datetime import date
from fastapi.testclient import TestClient

from ingestion.src.adapters.genius_disclosure import GeniusDisclosureDocument
from ingestion.src.api.server import create_app
from ingestion.src.db.store import InMemoryStore
from ingestion.src.ml.classifier import ClassificationResult


class FakeGeniusAdapter:
    async def fetch(self, issuer_domain: str) -> GeniusDisclosureDocument:
        return GeniusDisclosureDocument.model_validate({
            "issuer_id": "circle",
            "as_of": date(2026, 11, 30),
            "total_reserve_usd": 42_000_000_000,
            "categories": [
                {"code": "InsuredBankCash", "amount_usd": 10_500_000_000, "pct_bps": 2500},
                {"code": "TBillShort", "amount_usd": 21_000_000_000, "pct_bps": 5000},
                {"code": "MMFGovt", "amount_usd": 10_500_000_000, "pct_bps": 2500},
            ],
            "issuer_sig_hex": "ab" * 32,
        })

    def to_bps_map(self, doc: GeniusDisclosureDocument) -> dict[str, int]:
        return {c.code: c.pct_bps for c in doc.categories}


def test_health_and_categories() -> None:
    app = create_app(store=InMemoryStore())
    client = TestClient(app)

    r_health = client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["status"] == "ok"

    r_cats = client.get("/categories")
    assert r_cats.status_code == 200
    assert len(r_cats.json()) == 14
    assert r_cats.json()["InsuredBankCash"]["tier"] == 0
    assert r_cats.json()["CentralBankDeposit"]["tier"] == 0
    assert r_cats.json()["SovereignBillShort"]["tier"] == 1
    assert r_cats.json()["UninsuredBankCash"]["tier"] == 2


def test_full_genius_ingest_publish_and_query_flow() -> None:
    store = InMemoryStore()
    app = create_app(store=store, genius_adapter=FakeGeniusAdapter())
    client = TestClient(app)

    # 1. Register asset
    r_reg = client.post("/assets", json={
        "asset_sac": "CD_USDC_SAC",
        "issuer_id": "circle",
        "display_name": "USD Coin",
        "covenant_class": "AttestedMonthly",
    })
    assert r_reg.status_code == 200

    # Initially no published snapshot -> freshnessClass == "None"
    r_assets = client.get("/assets")
    assert r_assets.status_code == 200
    assert r_assets.json()["assets"][0]["freshnessClass"] == "None"

    # 2. Ingest GENIUS disclosure -> creates pending snapshot
    r_ingest = client.post("/ingest/genius", json={
        "asset_sac": "CD_USDC_SAC",
        "issuer_id": "circle",
        "issuer_domain": "circle.com",
        "attestor_id": "deloitte",
    })
    assert r_ingest.status_code == 200
    sid = r_ingest.json()["snapshot_id"]

    # 3. Relay polls pending snapshots
    r_pending = client.get("/snapshots/pending")
    assert r_pending.status_code == 200
    pending = r_pending.json()["snapshots"]
    assert len(pending) == 1
    assert pending[0]["snapshotId"] == sid
    assert pending[0]["composition"] == [[0, 2500], [2, 5000], [4, 2500]]

    # 4. Relay marks snapshot published
    r_pub = client.patch(f"/snapshots/{sid}/published", json={
        "cid": "bafybeicid123",
        "reportHash": r_ingest.json()["canonical_hash"],
        "txHash": "stellar_tx_abc",
    })
    assert r_pub.status_code == 200
    assert r_pub.json()["txHash"] == "stellar_tx_abc"

    # Pending is now empty
    assert client.get("/snapshots/pending").json()["snapshots"] == []

    # 5. Web UI reads latest, history, and asset summary
    r_latest = client.get("/snapshots/CD_USDC_SAC/latest")
    assert r_latest.status_code == 200
    assert r_latest.json()["snapshot"]["reportCid"] == "bafybeicid123"
    assert r_latest.json()["snapshot"]["isAttested"] is True

    r_hist = client.get("/snapshots/CD_USDC_SAC/history")
    assert r_hist.status_code == 200
    assert len(r_hist.json()["snapshots"]) == 1

    r_assets_after = client.get("/assets").json()["assets"][0]
    assert r_assets_after["freshnessClass"] == "AttestedMonthly"
    assert r_assets_after["isAttested"] is True


def test_review_queue_workflow() -> None:
    store = InMemoryStore()
    store.add_review_item(
        asset_sac="CD_USDC_SAC",
        line_text="Ambiguous liquidity vehicle",
        predicted_code="Other",
        confidence=0.41,
        reason="low_confidence",
    )
    app = create_app(store=store)
    client = TestClient(app)

    r_list = client.get("/review-queue")
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) == 1
    item_id = items[0]["id"]

    # Invalid category rejected
    r_bad = client.patch(f"/review-queue/{item_id}", json={"category_code": "FakeCode"})
    assert r_bad.status_code == 400

    # Valid category resolves item
    r_ok = client.patch(f"/review-queue/{item_id}", json={"category_code": "MMFGovt"})
    assert r_ok.status_code == 200
    assert r_ok.json()["item"]["resolution"] == "MMFGovt"

    # Pending queue is now empty
    assert client.get("/review-queue").json()["items"] == []
    # Full queue still shows resolved item
    assert len(client.get("/review-queue?pending_only=false").json()["items"]) == 1


def test_stellar_issuer_ingest_and_demo_seed() -> None:
    store = InMemoryStore()
    app = create_app(store=store)
    client = TestClient(app)

    # Seed demo assets (idempotent)
    r_seed = client.post("/demo/seed")
    assert r_seed.status_code == 200
    assert r_seed.json()["total_assets"] == 5
    r_seed2 = client.post("/demo/seed")
    assert r_seed2.json()["seeded"] == []

    # Ingest a TokenizedFund payload (BENJI)
    r_fund = client.post("/ingest/stellar-issuer", json={
        "adapter": "tokenized_fund",
        "asset_sac": "CD_BENJI_TEST",
        "attestor_id": "pwc",
        "attestor_sig_hex": "aa" * 64,
        "payload": {
            "issuer_id": "franklin-templeton",
            "currency": "USD",
            "as_of": "2026-12-20",
            "holdings": [
                {"custodian": "BNY Mellon", "category": "TBillShort", "amount_usd": 80_000_000},
                {"custodian": "State Street", "category": "ReposOvernight", "amount_usd": 20_000_000},
            ],
        },
    })
    assert r_fund.status_code == 200
    snap = r_fund.json()["snapshot"]
    assert snap["max_single_custodian_bps"] == 8000
    assert snap["is_attested"] is True
