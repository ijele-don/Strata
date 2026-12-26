"""
Ingestion API — internal and read-surface HTTP API consumed by the relay and web UI.

GET   /health
GET   /categories
POST  /assets
GET   /assets
POST  /ingest/genius
POST  /ingest/pdf
GET   /snapshots/pending
PATCH /snapshots/{snapshot_id}/published
GET   /snapshots/{asset_sac}/latest
GET   /snapshots/{asset_sac}/history
GET   /review-queue
PATCH /review-queue/{item_id}
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import io
import os
import re
from typing import Any, Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from ..adapters.genius_disclosure import GeniusDisclosureAdapter
from ..adapters.live_fetchers import LiveIssuerFetcher, LiveSource
from ..adapters.pdf_attestation import PDFAttestationAdapter
from ..adapters.stellar_issuers import (
    BridgedDollarAdapter,
    CircleReserveAdapter,
    PyusdReserveAdapter,
    StellarAnchorAdapter,
    SyntheticDollarAdapter,
    TokenizedFundAdapter,
    YieldStablecoinAdapter,
    _normalise_amounts_to_bps,
)
from ..canonicaliser.canonicaliser import canonicalise
from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES
from ..db.store import SnapshotStore, create_store
from ..ml.classifier import ReserveLineClassifier
from ..review.queue import ReviewQueueService
from .x402 import X402Config, require_x402


class AssetRegisterRequest(BaseModel):
    asset_sac: str
    issuer_id: str
    display_name: str = ""
    currency: str = "USD"
    asset_class: str = "Stablecoin"
    covenant_class: str = "AttestedMonthly"


class GeniusIngestRequest(BaseModel):
    asset_sac: str
    issuer_id: str
    issuer_domain: str
    currency: str = "USD"
    max_single_custodian_bps: int = 0
    attestor_id: str = ""
    attestor_sig_hex: str = ""
    issuer_sig_hex: str = ""


class StellarIssuerIngestRequest(BaseModel):
    adapter: Literal[
        "circle",
        "pyusd",
        "tokenized_fund",
        "stellar_anchor",
        "synthetic_dollar",
        "bridged_dollar",
        "yield_stablecoin",
    ]
    asset_sac: str
    issuer_id: str = ""
    currency: str = ""
    attestor_id: str = ""
    attestor_sig_hex: str = ""
    issuer_sig_hex: str = ""
    payload: dict[str, Any]


class LiveIngestRequest(BaseModel):
    source: LiveSource
    asset_sac: str
    url: str = ""
    home_domain: str = ""
    currency: str = ""
    issuer_id: str = ""
    attestor_id: str = ""
    attestor_sig_hex: str = ""
    issuer_sig_hex: str = ""


class MarkPublishedRequest(BaseModel):
    cid: str
    reportHash: str
    txHash: str


class ReviewResolutionRequest(BaseModel):
    category_code: str


def create_app(
    store: Optional[SnapshotStore] = None,
    classifier: Optional[ReserveLineClassifier] = None,
    genius_adapter: Optional[GeniusDisclosureAdapter] = None,
    pdf_adapter: Optional[PDFAttestationAdapter] = None,
    live_fetcher: Optional[LiveIssuerFetcher] = None,
    x402_config: Optional[X402Config] = None,
) -> FastAPI:
    app = FastAPI(
        title="Strata Ingestion Service",
        description=(
            "Internal pipeline for fetching, classifying, and canonicalising "
            "reserve composition data from issuer disclosures and attestation PDFs."
        ),
        version="0.1.0",
    )

    cors_raw = os.environ.get("STRATA_CORS_ORIGINS", "*")
    allow_origins = [o.strip() for o in cors_raw.split(",") if o.strip()] or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    db = store or create_store()
    clf = classifier or ReserveLineClassifier.load()
    genius = genius_adapter or GeniusDisclosureAdapter()
    pdf = pdf_adapter or PDFAttestationAdapter()
    live = live_fetcher or LiveIssuerFetcher()
    x402 = x402_config or X402Config.from_env()
    review_queue = ReviewQueueService(db)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "service": "strata-ingestion"}

    @app.get("/categories")
    async def list_categories() -> dict:
        """Return the canonical taxonomy for integration reference."""
        return {
            code: {
                "tier": info[0].value,
                "ordinal": info[1],
                "description": info[2],
            }
            for code, info in CANONICAL_CATEGORIES.items()
        }

    @app.post("/assets")
    async def register_asset(req: AssetRegisterRequest) -> dict:
        try:
            rec = db.register_asset(
                asset_sac=req.asset_sac,
                issuer_id=req.issuer_id,
                display_name=req.display_name,
                covenant_class=req.covenant_class,
                currency=req.currency,
                asset_class=req.asset_class,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {
            "assetSac": rec.asset_sac,
            "issuerId": rec.issuer_id,
            "displayName": rec.display_name,
            "currency": rec.currency,
            "assetClass": rec.asset_class,
            "covenantClass": rec.covenant_class,
        }

    @app.get("/assets")
    async def list_assets() -> dict:
        return {"assets": db.list_assets()}

    @app.post("/ingest/genius")
    async def ingest_genius(req: GeniusIngestRequest) -> dict:
        """Fetch a GENIUS Act disclosure, canonicalise it, and queue for publication."""
        try:
            doc = await genius.fetch(req.issuer_domain)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Fetch failed: {e}")

        bps_map = genius.to_bps_map(doc)
        snapshot, sha256 = canonicalise(
            asset_sac=req.asset_sac,
            issuer_id=req.issuer_id,
            as_of=doc.as_of,
            bps_map=bps_map,
            total_reserve_usd_cents=int(round(doc.total_reserve_usd * 100)),
            report_cid="",
            attestor_id=req.attestor_id,
            issuer_sig_hex=req.issuer_sig_hex or doc.issuer_sig_hex,
            currency=req.currency,
            max_single_custodian_bps=req.max_single_custodian_bps,
            attestor_sig_hex=req.attestor_sig_hex,
        )
        saved = db.save_pending_snapshot(snapshot, sha256)

        return {
            "snapshot_id": saved.id,
            "snapshot": snapshot.model_dump(),
            "canonical_hash": sha256,
            "source": "genius_disclosure",
            "needs_review": False,
        }

    @app.post("/ingest/stellar-issuer")
    async def ingest_stellar_issuer(req: StellarIssuerIngestRequest) -> dict:
        """Normalise a Circle, PYUSD, TokenizedFund (BENJI/Ondo), or RegionalAnchor payload."""
        adapters = {
            "circle": CircleReserveAdapter(),
            "pyusd": PyusdReserveAdapter(),
            "tokenized_fund": TokenizedFundAdapter(),
            "stellar_anchor": StellarAnchorAdapter(),
            "synthetic_dollar": SyntheticDollarAdapter(),
            "bridged_dollar": BridgedDollarAdapter(),
            "yield_stablecoin": YieldStablecoinAdapter(),
        }
        try:
            report = adapters[req.adapter].parse(req.payload)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Invalid {req.adapter} payload: {e}")

        snapshot, sha256 = canonicalise(
            asset_sac=req.asset_sac,
            issuer_id=req.issuer_id or report.issuer_id,
            as_of=report.as_of,
            bps_map=report.bps_map,
            total_reserve_usd_cents=report.total_reserve_usd_cents,
            report_cid="",
            attestor_id=req.attestor_id,
            issuer_sig_hex=req.issuer_sig_hex,
            currency=req.currency or report.currency,
            max_single_custodian_bps=report.max_single_custodian_bps,
            bridge_exposure_bps=report.bridge_exposure_bps,
            attestor_sig_hex=req.attestor_sig_hex,
        )
        saved = db.save_pending_snapshot(snapshot, sha256)
        return {
            "snapshot_id": saved.id,
            "snapshot": snapshot.model_dump(),
            "canonical_hash": sha256,
            "source": req.adapter,
            "asset_class": report.asset_class,
            "needs_review": False,
        }

    @app.post("/ingest/live")
    async def ingest_live(req: LiveIngestRequest) -> dict:
        """Fetch live reserve data via HTTP or stellar.toml discovery and queue a snapshot."""
        try:
            report = await live.fetch(
                req.source,
                url=req.url,
                home_domain=req.home_domain,
                currency=req.currency,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Live fetch failed: {e}")

        snapshot, sha256 = canonicalise(
            asset_sac=req.asset_sac,
            issuer_id=req.issuer_id or report.issuer_id,
            as_of=report.as_of,
            bps_map=report.bps_map,
            total_reserve_usd_cents=report.total_reserve_usd_cents,
            report_cid="",
            attestor_id=req.attestor_id,
            issuer_sig_hex=req.issuer_sig_hex,
            currency=req.currency or report.currency,
            max_single_custodian_bps=report.max_single_custodian_bps,
            attestor_sig_hex=req.attestor_sig_hex,
        )
        saved = db.save_pending_snapshot(snapshot, sha256)
        return {
            "snapshot_id": saved.id,
            "snapshot": snapshot.model_dump(),
            "canonical_hash": sha256,
            "source": req.source,
            "asset_class": report.asset_class,
            "needs_review": False,
        }

    def _parse_number(raw: str) -> float:
        cleaned = re.sub(r"[^0-9.]", "", raw)
        return float(cleaned) if cleaned else 0.0

    @app.post("/ingest/pdf")
    async def ingest_pdf(
        file: UploadFile,
        asset_sac: str = Query(default=""),
        issuer_id: str = Query(default=""),
        as_of: Optional[date] = Query(default=None),
        currency: str = Query(default="USD"),
        attestor_id: str = Query(default=""),
        auto_queue: bool = Query(default=False),
    ) -> dict:
        """
        Extract and classify reserve line items from an attestation PDF.
        Rows below the confidence threshold are routed to the review queue.
        When `auto_queue=True` and all rows are high-confidence, normalises
        extracted amounts/percentages to 10 000 bps and saves a pending snapshot.
        """
        content = await file.read()
        result = pdf.extract(io.BytesIO(content))

        rows = []
        needs_review_count = 0
        review_item_ids: list[int] = []
        cat_amounts: dict[str, float] = {}
        for item in result.line_items:
            c = clf.classify(item.line_text)
            if c.needs_review:
                needs_review_count += 1
                queued = review_queue.enqueue_uncertain(
                    asset_sac=asset_sac,
                    classification=c,
                    reason="low_confidence",
                )
                review_item_ids.append(queued.id)
            amt = _parse_number(item.raw_amount_text) or _parse_number(item.raw_pct_text)
            if amt > 0:
                cat_amounts[c.predicted_code] = cat_amounts.get(c.predicted_code, 0.0) + amt
            rows.append({
                "line_text": item.line_text,
                "predicted_code": c.predicted_code,
                "confidence": round(c.confidence, 4),
                "needs_review": c.needs_review,
                "raw_amount": item.raw_amount_text,
                "raw_pct": item.raw_pct_text,
            })

        snapshot_id: Optional[int] = None
        if auto_queue and needs_review_count == 0 and cat_amounts and asset_sac:
            bps_map = _normalise_amounts_to_bps(cat_amounts)
            total_usd = _parse_number(result.total_reserve_text) or sum(
                _parse_number(r["raw_amount"]) for r in rows
            )
            total_cents = max(100, int(round(total_usd * 100)))
            snap_date = as_of or datetime.now(timezone.utc).date()
            snapshot, sha256 = canonicalise(
                asset_sac=asset_sac,
                issuer_id=issuer_id or "pdf-issuer",
                as_of=snap_date,
                bps_map=bps_map,
                total_reserve_usd_cents=total_cents,
                report_cid="",
                attestor_id=attestor_id or result.attestor_text.lower(),
                issuer_sig_hex="",
                currency=currency.upper(),
            )
            saved = db.save_pending_snapshot(snapshot, sha256)
            snapshot_id = saved.id

        return {
            "source_hash": result.source_hash,
            "as_of_text": result.as_of_text,
            "attestor_text": result.attestor_text,
            "total_reserve_text": result.total_reserve_text,
            "rows": rows,
            "needs_review_count": needs_review_count,
            "review_item_ids": review_item_ids,
            "snapshot_id": snapshot_id,
        }

    @app.get("/snapshots/pending")
    async def list_pending_snapshots() -> dict:
        return {"snapshots": db.list_pending_snapshots()}

    @app.patch("/snapshots/{snapshot_id}/published")
    async def mark_snapshot_published(
        snapshot_id: int, req: MarkPublishedRequest
    ) -> dict:
        try:
            rec = db.mark_snapshot_published(
                snapshot_id=snapshot_id,
                cid=req.cid,
                report_hash=req.reportHash,
                tx_hash=req.txHash,
            )
        except KeyError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"snapshot": rec.to_web_dict(), "txHash": rec.stellar_tx_hash}

    @app.get("/snapshots/{asset_sac}/latest")
    async def get_latest_snapshot(asset_sac: str) -> dict:
        rec = db.get_latest_snapshot(asset_sac)
        if rec is None:
            raise HTTPException(status_code=404, detail="No published snapshot for asset")
        return {"snapshot": rec.to_web_dict()}

    @app.get("/snapshots/{asset_sac}/history")
    async def get_snapshot_history(asset_sac: str) -> dict:
        records = db.get_snapshot_history(asset_sac)
        return {"snapshots": [r.to_web_dict() for r in records]}

    @app.get("/review-queue")
    async def list_review_queue(
        pending_only: bool = Query(default=True),
    ) -> dict:
        items = review_queue.list_items(only_pending=pending_only)
        return {"items": [i.to_dict() for i in items]}

    @app.patch("/review-queue/{item_id}")
    async def resolve_review_item(
        item_id: int, req: ReviewResolutionRequest
    ) -> dict:
        try:
            item = review_queue.resolve(item_id, req.category_code)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except KeyError as e:
            raise HTTPException(status_code=404, detail=str(e))
        return {"item": item.to_dict()}

    @app.post("/demo/seed")
    async def seed_demo_assets() -> dict:
        """Idempotently seed realistic Stellar ecosystem assets & snapshots for demo/dev."""
        existing = {a["assetSac"] for a in db.list_assets()}
        today = datetime.now(timezone.utc).date()

        fixtures = [
            {
                "asset_sac": "CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75",
                "issuer_id": "circle",
                "display_name": "USD Coin (USDC)",
                "currency": "USD",
                "asset_class": "Stablecoin",
                "covenant_class": "AttestedMonthly",
                "bps_map": {
                    "TBillShort": 7_200,
                    "ReposOvernight": 1_800,
                    "InsuredBankCash": 800,
                    "UninsuredBankCash": 200,
                },
                "total_cents": 42_000_000_000_00,
                "max_custodian_bps": 1_200,
                "attestor_id": "deloitte",
                "cid": "bafybeiusdc20261201strata",
            },
            {
                "asset_sac": "CDTKPWPLOURQA2SGTKTUQOWRCBZEORB4BWBOMJ3D3ZTQQSGE5F6JBQLV",
                "issuer_id": "circle",
                "display_name": "Euro Coin (EURC)",
                "currency": "EUR",
                "asset_class": "Stablecoin",
                "covenant_class": "AttestedMonthly",
                "bps_map": {
                    "CentralBankDeposit": 4_500,
                    "SovereignBillShort": 4_500,
                    "UninsuredBankCash": 1_000,
                },
                "total_cents": 185_000_000_00,
                "max_custodian_bps": 2_200,
                "attestor_id": "deloitte",
                "cid": "bafybeieurc20261201strata",
            },
            {
                "asset_sac": "CBENJIFOBXXSTELLARTOKENIZEDTREASURYFUND0000000000000001",
                "issuer_id": "franklin-templeton",
                "display_name": "Franklin OnChain US Gov Money Fund (BENJI)",
                "currency": "USD",
                "asset_class": "TokenizedFund",
                "covenant_class": "Daily",
                "bps_map": {
                    "TBillShort": 8_200,
                    "ReposOvernight": 1_600,
                    "InsuredBankCash": 200,
                },
                "total_cents": 680_000_000_00,
                "max_custodian_bps": 1_800,
                "attestor_id": "pwc",
                "cid": "bafybeibenji20261201strata",
            },
            {
                "asset_sac": "CBRLANCHORSTELLARREGIONALFIAT00000000000000000000000002",
                "issuer_id": "brla-digital",
                "display_name": "BRLA Regional Anchor (BRL)",
                "currency": "BRL",
                "asset_class": "RegionalAnchor",
                "covenant_class": "Daily",
                "bps_map": {
                    "SovereignBillShort": 6_000,
                    "UninsuredBankCash": 3_200,
                    "InsuredBankCash": 800,
                },
                "total_cents": 24_000_000_00,
                "max_custodian_bps": 3_400,  # Triggers concentration warning (>25%)
                "attestor_id": "",
                "cid": "bafybeibrla20261201strata",
            },
            {
                "asset_sac": "CPYUSDPAXOSSTELLARSTABLECOIN0000000000000000000000000003",
                "issuer_id": "paxos",
                "display_name": "PayPal USD (PYUSD)",
                "currency": "USD",
                "asset_class": "Stablecoin",
                "covenant_class": "AttestedMonthly",
                "bps_map": {
                    "ReposOvernight": 5_800,
                    "TBillShort": 3_900,
                    "InsuredBankCash": 300,
                },
                "total_cents": 920_000_000_00,
                "max_custodian_bps": 1_500,
                "attestor_id": "kpmg",
                "cid": "bafybeipyusd20261201strata",
            },
            {
                "asset_sac": "CUSDEETHENASTELLARSYNTHETICDOLLAR000000000000000000000004",
                "issuer_id": "ethena",
                "display_name": "Ethena USDe",
                "currency": "USD",
                "asset_class": "SyntheticDollar",
                "covenant_class": "Daily",
                "bps_map": {
                    "PerpHedgedCollateral": 7_500,
                    "ExchangeCustody": 1_500,
                    "InsuredBankCash": 1_000,
                },
                "total_cents": 5_400_000_000_00,
                "max_custodian_bps": 2_400,
                "bridge_exposure_bps": 10_000,
                "attestor_id": "",
                "cid": "bafybeiusde20261201strata",
            },
            {
                "asset_sac": "CUSDT0LAYERZEROSTELLARBRIDGEDDOLLAR00000000000000000000005",
                "issuer_id": "tether-usdt0",
                "display_name": "Tether Omnichain (USDT0)",
                "currency": "USD",
                "asset_class": "BridgedDollar",
                "covenant_class": "AttestedMonthly",
                "bps_map": {
                    "TBillShort": 8_100,
                    "ReposOvernight": 1_100,
                    "UninsuredBankCash": 800,
                },
                "total_cents": 3_100_000_000_00,
                "max_custodian_bps": 1_800,
                "bridge_exposure_bps": 10_000,
                "attestor_id": "bdo",
                "cid": "bafybeiusdt020261201strata",
            },
            {
                "asset_sac": "CYLDSFIGUREYIELDSTABLECOINSTELLAR000000000000000000000006",
                "issuer_id": "figure-ylds",
                "display_name": "Figure YLDS",
                "currency": "USD",
                "asset_class": "Stablecoin",
                "covenant_class": "Daily",
                "bps_map": {
                    "MMFGovt": 6_500,
                    "TBillShort": 3_000,
                    "InsuredBankCash": 500,
                },
                "total_cents": 450_000_000_00,
                "max_custodian_bps": 1_400,
                "attestor_id": "deloitte",
                "cid": "bafybeiylds20261201strata",
            },
            {
                "asset_sac": "CJQQQJANUSTOKENIZEDEQUITYETFSTELLAR0000000000000000000007",
                "issuer_id": "janus-henderson",
                "display_name": "Tokenized Equity ETF (JQQQ)",
                "currency": "USD",
                "asset_class": "TokenizedFund",
                "covenant_class": "Daily",
                "bps_map": {
                    "EquityETF": 9_700,
                    "InsuredBankCash": 300,
                },
                "total_cents": 190_000_000_00,
                "max_custodian_bps": 2_000,
                "attestor_id": "pwc",
                "cid": "bafybeijqqq20261201strata",
            },
        ]

        seeded = []
        for fx in fixtures:
            if fx["asset_sac"] in existing:
                continue
            db.register_asset(
                asset_sac=fx["asset_sac"],
                issuer_id=fx["issuer_id"],
                display_name=fx["display_name"],
                covenant_class=fx["covenant_class"],
                currency=fx["currency"],
                asset_class=fx["asset_class"],
            )
            snap, sha = canonicalise(
                asset_sac=fx["asset_sac"],
                issuer_id=fx["issuer_id"],
                as_of=today,
                bps_map=fx["bps_map"],
                total_reserve_usd_cents=fx["total_cents"],
                report_cid=fx["cid"],
                attestor_id=fx["attestor_id"],
                issuer_sig_hex="ab" * 32,
                currency=fx["currency"],
                max_single_custodian_bps=fx["max_custodian_bps"],
                bridge_exposure_bps=fx.get("bridge_exposure_bps", 0),
                attestor_sig_hex="cd" * 64 if fx["attestor_id"] else "",
            )
            rec = db.save_pending_snapshot(snap, sha)
            db.mark_snapshot_published(
                snapshot_id=rec.id,
                cid=fx["cid"],
                report_hash=sha,
                tx_hash=f"demo_tx_{rec.id}",
            )
            seeded.append(fx["asset_sac"])

        return {"seeded": seeded, "total_assets": len(db.list_assets())}

    @app.get("/agent/risk-report/{asset_sac}")
    async def agent_risk_report(
        asset_sac: str,
        x_payment: Optional[str] = Header(default=None, alias="X-PAYMENT"),
    ) -> dict:
        """x402-gated AI-agent risk report for a single Stellar asset SAC."""
        await require_x402(x402, f"/agent/risk-report/{asset_sac}", x_payment)
        from mcp.strata_mcp import build_risk_report

        report = build_risk_report(db, asset_sac)
        if "error" in report:
            raise HTTPException(status_code=404, detail=report["error"])
        return report

    @app.get("/agent/compare")
    async def agent_compare_assets(
        assets: str = Query(description="Comma-separated asset SACs"),
        x_payment: Optional[str] = Header(default=None, alias="X-PAYMENT"),
    ) -> dict:
        """x402-gated AI-agent comparison across multiple Stellar assets."""
        await require_x402(x402, "/agent/compare", x_payment)
        from mcp.strata_mcp import build_risk_report

        sacs = [s.strip() for s in assets.split(",") if s.strip()]
        if not sacs:
            raise HTTPException(status_code=400, detail="Provide at least one asset SAC")
        return {"comparisons": [build_risk_report(db, s) for s in sacs]}

    return app


app = create_app()
