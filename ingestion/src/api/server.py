"""
Ingestion API — internal service surface consumed by the relay.

POST /ingest/genius          fetch and classify a GENIUS disclosure
POST /ingest/pdf             upload and extract an attestation PDF
POST /snapshots/publish      trigger relay publication of a snapshot
GET  /snapshots/:asset_sac   latest snapshot for an asset
GET  /review-queue           pending human-review items
PATCH /review-queue/:id      resolve a review item with a category assignment
"""

from fastapi import FastAPI, HTTPException, UploadFile
from pydantic import BaseModel
from typing import Optional
import hashlib
import io

from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES, validate_bps_map
from ..canonicaliser.canonicaliser import canonicalise
from ..adapters.genius_disclosure import GeniusDisclosureAdapter
from ..adapters.pdf_attestation import PDFAttestationAdapter
from ..ml.classifier import ReserveLineClassifier

app = FastAPI(
    title="Strata Ingestion Service",
    description=(
        "Internal pipeline for fetching, classifying, and canonicalising "
        "reserve composition data from issuer disclosures and attestation PDFs."
    ),
    version="0.1.0",
)

classifier = ReserveLineClassifier.load()
genius_adapter = GeniusDisclosureAdapter()
pdf_adapter = PDFAttestationAdapter()


class GeniusIngestRequest(BaseModel):
    asset_sac: str
    issuer_id: str
    issuer_domain: str
    attestor_id: str = ""
    issuer_sig_hex: str = ""


class PublishRequest(BaseModel):
    asset_sac: str
    snapshot_id: int


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "strata-ingestion"}


@app.post("/ingest/genius")
async def ingest_genius(req: GeniusIngestRequest) -> dict:
    """Fetch a GENIUS Act disclosure and return the classified bps map."""
    try:
        doc = await genius_adapter.fetch(req.issuer_domain)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Fetch failed: {e}")

    bps_map = genius_adapter.to_bps_map(doc)

    snapshot, sha256 = canonicalise(
        asset_sac=req.asset_sac,
        issuer_id=req.issuer_id,
        as_of=doc.as_of,
        bps_map=bps_map,
        total_reserve_usd_cents=int(doc.total_reserve_usd * 100),
        report_cid="",          # relay pins to IPFS and fills this in
        attestor_id=req.attestor_id,
        issuer_sig_hex=req.issuer_sig_hex or doc.issuer_sig_hex,
    )

    return {
        "snapshot": snapshot.model_dump(),
        "canonical_hash": sha256,
        "source": "genius_disclosure",
        "needs_review": False,
    }


@app.post("/ingest/pdf")
async def ingest_pdf(file: UploadFile) -> dict:
    """
    Extract and classify reserve line items from an attestation PDF.
    Returns classified rows; rows needing review are flagged.
    """
    content = await file.read()
    result = pdf_adapter.extract(io.BytesIO(content))

    rows = []
    needs_review_count = 0
    for item in result.line_items:
        c = classifier.classify(item.line_text)
        if c.needs_review:
            needs_review_count += 1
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
    }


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
