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

import io
import os
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from ..adapters.genius_disclosure import GeniusDisclosureAdapter
from ..adapters.pdf_attestation import PDFAttestationAdapter
from ..canonicaliser.canonicaliser import canonicalise
from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES
from ..db.store import SnapshotStore, create_store
from ..ml.classifier import ReserveLineClassifier
from ..review.queue import ReviewQueueService


class AssetRegisterRequest(BaseModel):
    asset_sac: str
    issuer_id: str
    display_name: str = ""
    covenant_class: str = "AttestedMonthly"


class GeniusIngestRequest(BaseModel):
    asset_sac: str
    issuer_id: str
    issuer_domain: str
    attestor_id: str = ""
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
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return {
            "assetSac": rec.asset_sac,
            "issuerId": rec.issuer_id,
            "displayName": rec.display_name,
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
        )
        saved = db.save_pending_snapshot(snapshot, sha256)

        return {
            "snapshot_id": saved.id,
            "snapshot": snapshot.model_dump(),
            "canonical_hash": sha256,
            "source": "genius_disclosure",
            "needs_review": False,
        }

    @app.post("/ingest/pdf")
    async def ingest_pdf(
        file: UploadFile,
        asset_sac: str = Query(default=""),
    ) -> dict:
        """
        Extract and classify reserve line items from an attestation PDF.
        Rows below the confidence threshold are routed to the review queue.
        """
        content = await file.read()
        result = pdf.extract(io.BytesIO(content))

        rows = []
        needs_review_count = 0
        review_item_ids: list[int] = []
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
            rows.append({
                "line_text": item.line_text,
                "predicted_code": c.predicted_code,
                "confidence": round(c.confidence, 4),
                "needs_review": c.needs_review,
                "raw_amount": item.raw_amount_text,
                "raw_pct": item.raw_pct_text,
            })

        return {
            "source_hash": result.source_hash,
            "as_of_text": result.as_of_text,
            "attestor_text": result.attestor_text,
            "total_reserve_text": result.total_reserve_text,
            "rows": rows,
            "needs_review_count": needs_review_count,
            "review_item_ids": review_item_ids,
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

    return app


app = create_app()
