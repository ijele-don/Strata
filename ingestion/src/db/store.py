"""
Persistence layer for Strata ingestion.

Provides an in-memory store (default for local dev and tests) and a
PostgreSQL-backed store (when DATABASE_URL is configured) matching
`ingestion/sql/001_ingestion.sql`.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Any, Protocol

from ..canonicaliser.canonicaliser import CanonicalSnapshot

DAILY_FRESHNESS_SECS = 26 * 3600
MONTHLY_FRESHNESS_SECS = 32 * 24 * 3600
VALID_COVENANT_CLASSES = {"Daily", "AttestedMonthly"}
VALID_ASSET_CLASSES = {
    "Stablecoin",
    "TokenizedFund",
    "RegionalAnchor",
    "SyntheticDollar",
    "BridgedDollar",
}


def compute_freshness_class(
    covenant_class: str,
    as_of: date | datetime | None,
    has_published: bool = True,
    now: datetime | None = None,
) -> str:
    """
    Mirror on-chain CompositionRegistry.freshness_class logic.

    Age is measured from `as_of` (report date), not `published_at`.
    """
    if not has_published or as_of is None:
        return "None"
    ref = now or datetime.now(timezone.utc)
    as_of_dt = (
        as_of
        if isinstance(as_of, datetime)
        else datetime.combine(as_of, time.min, tzinfo=timezone.utc)
    )
    age_secs = max(0.0, (ref - as_of_dt).total_seconds())
    if covenant_class == "Daily":
        return "Daily" if age_secs <= DAILY_FRESHNESS_SECS else "Lapsed"
    if covenant_class == "AttestedMonthly":
        return "AttestedMonthly" if age_secs <= MONTHLY_FRESHNESS_SECS else "Lapsed"
    return "Lapsed"


@dataclass
class AssetRecord:
    asset_sac: str
    issuer_id: str
    display_name: str
    covenant_class: str
    registered_at: datetime
    currency: str = "USD"
    asset_class: str = "Stablecoin"


@dataclass
class SnapshotRecord:
    id: int
    asset_sac: str
    issuer_id: str
    as_of: date
    composition: list[dict[str, Any]]
    total_reserve_usd_cents: int
    attestor_id: str
    is_attested: bool
    issuer_sig_hex: str
    canonical_hash: str
    canonical_json: dict[str, Any]
    currency: str = "USD"
    max_single_custodian_bps: int = 0
    bridge_exposure_bps: int = 0
    attestor_sig_hex: str = ""
    report_cid: str = ""
    report_hash: str = ""
    stellar_tx_hash: str = ""
    published_at: datetime | None = None

    def to_web_dict(self) -> dict[str, Any]:
        """Shape expected by `web/src/lib/api.ts` Snapshot interface."""
        return {
            "currency": self.currency,
            "asOf": self.as_of.isoformat(),
            "publishedAt": (
                self.published_at.isoformat() if self.published_at else ""
            ),
            "composition": self.composition,
            "totalReserveUsdCents": self.total_reserve_usd_cents,
            "maxSingleCustodianBps": self.max_single_custodian_bps,
            "bridgeExposureBps": self.bridge_exposure_bps,
            "reportCid": self.report_cid,
            "reportHash": self.report_hash or self.canonical_hash,
            "attestorId": self.attestor_id,
            "isAttested": self.is_attested,
        }

    def to_relay_pending_dict(self) -> dict[str, Any]:
        """Shape expected by `relay/src/pipeline/publish.ts` PendingSnapshot."""
        as_of_dt = datetime.combine(self.as_of, time.min, tzinfo=timezone.utc)
        return {
            "snapshotId": self.id,
            "assetSac": self.asset_sac,
            "asOfUnix": int(as_of_dt.timestamp()),
            "composition": [[int(c["ordinal"]), int(c["bps"])] for c in self.composition],
            "totalReserveUsdCents": str(self.total_reserve_usd_cents),
            "maxSingleCustodianBps": self.max_single_custodian_bps,
            "bridgeExposureBps": self.bridge_exposure_bps,
            "attestorId": self.attestor_id,
            "attestorSigHex": self.attestor_sig_hex,
            "issuerSigHex": self.issuer_sig_hex,
            "canonicalJson": self.canonical_json,
        }


@dataclass
class ReviewItemRecord:
    id: int
    asset_sac: str
    line_text: str
    predicted_code: str
    confidence: float
    reason: str
    created_at: datetime
    resolved_at: datetime | None = None
    resolution: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "asset_sac": self.asset_sac,
            "line_text": self.line_text,
            "predicted_code": self.predicted_code,
            "confidence": round(self.confidence, 4),
            "reason": self.reason,
            "created_at": self.created_at.isoformat(),
            "resolved_at": self.resolved_at.isoformat() if self.resolved_at else None,
            "resolution": self.resolution,
        }


class SnapshotStore(Protocol):
    def register_asset(
        self,
        asset_sac: str,
        issuer_id: str,
        display_name: str,
        covenant_class: str,
        currency: str = "USD",
        asset_class: str = "Stablecoin",
    ) -> AssetRecord: ...

    def list_assets(self) -> list[dict[str, Any]]: ...

    def save_pending_snapshot(
        self, snapshot: CanonicalSnapshot, canonical_hash: str
    ) -> SnapshotRecord: ...

    def list_pending_snapshots(self) -> list[dict[str, Any]]: ...

    def mark_snapshot_published(
        self, snapshot_id: int, cid: str, report_hash: str, tx_hash: str
    ) -> SnapshotRecord: ...

    def get_latest_snapshot(self, asset_sac: str) -> SnapshotRecord | None: ...

    def get_snapshot_history(
        self, asset_sac: str, limit: int = 24
    ) -> list[SnapshotRecord]: ...

    def add_review_item(
        self,
        asset_sac: str,
        line_text: str,
        predicted_code: str,
        confidence: float,
        reason: str,
    ) -> ReviewItemRecord: ...

    def list_review_items(self, only_pending: bool = True) -> list[ReviewItemRecord]: ...

    def resolve_review_item(
        self, item_id: int, resolved_code: str
    ) -> ReviewItemRecord: ...


class InMemoryStore:
    """Thread-safe in-memory store for development, CI, and unit tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._assets: dict[str, AssetRecord] = {}
        self._snapshots: dict[int, SnapshotRecord] = {}
        self._review_items: dict[int, ReviewItemRecord] = {}
        self._next_snapshot_id = 1
        self._next_review_id = 1

    def register_asset(
        self,
        asset_sac: str,
        issuer_id: str,
        display_name: str,
        covenant_class: str,
        currency: str = "USD",
        asset_class: str = "Stablecoin",
    ) -> AssetRecord:
        if covenant_class not in VALID_COVENANT_CLASSES:
            raise ValueError(
                f"covenant_class must be one of {sorted(VALID_COVENANT_CLASSES)}"
            )
        if asset_class not in VALID_ASSET_CLASSES:
            raise ValueError(
                f"asset_class must be one of {sorted(VALID_ASSET_CLASSES)}"
            )
        if not currency.strip():
            raise ValueError("currency must not be empty")
        with self._lock:
            record = AssetRecord(
                asset_sac=asset_sac,
                issuer_id=issuer_id,
                display_name=display_name or asset_sac,
                covenant_class=covenant_class,
                registered_at=datetime.now(timezone.utc),
                currency=currency.upper(),
                asset_class=asset_class,
            )
            self._assets[asset_sac] = record
            return record

    def list_assets(self) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for asset in self._assets.values():
                latest = self.get_latest_snapshot(asset.asset_sac)
                freshness = compute_freshness_class(
                    asset.covenant_class,
                    latest.as_of if latest else None,
                    has_published=latest is not None,
                )
                out.append({
                    "assetSac": asset.asset_sac,
                    "issuerId": asset.issuer_id,
                    "displayName": asset.display_name,
                    "currency": asset.currency,
                    "assetClass": asset.asset_class,
                    "freshnessClass": freshness,
                    "isAttested": latest.is_attested if latest else False,
                })
            return out

    def save_pending_snapshot(
        self, snapshot: CanonicalSnapshot, canonical_hash: str
    ) -> SnapshotRecord:
        with self._lock:
            sid = self._next_snapshot_id
            self._next_snapshot_id += 1
            rec = SnapshotRecord(
                id=sid,
                asset_sac=snapshot.asset_sac,
                issuer_id=snapshot.issuer_id,
                as_of=date.fromisoformat(snapshot.as_of),
                composition=list(snapshot.composition),
                total_reserve_usd_cents=snapshot.total_reserve_usd_cents,
                attestor_id=snapshot.attestor_id,
                is_attested=snapshot.is_attested,
                issuer_sig_hex=snapshot.issuer_sig_hex,
                canonical_hash=canonical_hash,
                canonical_json=snapshot.model_dump(),
                currency=snapshot.currency,
                max_single_custodian_bps=snapshot.max_single_custodian_bps,
                bridge_exposure_bps=snapshot.bridge_exposure_bps,
                attestor_sig_hex=snapshot.attestor_sig_hex,
            )
            self._snapshots[sid] = rec
            return rec

    def list_pending_snapshots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                s.to_relay_pending_dict()
                for s in self._snapshots.values()
                if s.published_at is None
            ]

    def mark_snapshot_published(
        self, snapshot_id: int, cid: str, report_hash: str, tx_hash: str
    ) -> SnapshotRecord:
        with self._lock:
            rec = self._snapshots.get(snapshot_id)
            if rec is None:
                raise KeyError(f"Snapshot {snapshot_id} not found")
            rec.report_cid = cid
            rec.report_hash = report_hash
            rec.stellar_tx_hash = tx_hash
            rec.published_at = datetime.now(timezone.utc)
            return rec

    def get_latest_snapshot(self, asset_sac: str) -> SnapshotRecord | None:
        with self._lock:
            published = [
                s
                for s in self._snapshots.values()
                if s.asset_sac == asset_sac and s.published_at is not None
            ]
            if not published:
                return None
            return max(published, key=lambda s: (s.published_at, s.id))

    def get_snapshot_history(
        self, asset_sac: str, limit: int = 24
    ) -> list[SnapshotRecord]:
        with self._lock:
            published = [
                s
                for s in self._snapshots.values()
                if s.asset_sac == asset_sac and s.published_at is not None
            ]
            published.sort(key=lambda s: (s.published_at, s.id), reverse=True)
            return published[:limit]

    def add_review_item(
        self,
        asset_sac: str,
        line_text: str,
        predicted_code: str,
        confidence: float,
        reason: str,
    ) -> ReviewItemRecord:
        with self._lock:
            rid = self._next_review_id
            self._next_review_id += 1
            item = ReviewItemRecord(
                id=rid,
                asset_sac=asset_sac,
                line_text=line_text,
                predicted_code=predicted_code,
                confidence=confidence,
                reason=reason,
                created_at=datetime.now(timezone.utc),
            )
            self._review_items[rid] = item
            return item

    def list_review_items(self, only_pending: bool = True) -> list[ReviewItemRecord]:
        with self._lock:
            items = list(self._review_items.values())
            if only_pending:
                items = [i for i in items if i.resolved_at is None]
            return items

    def resolve_review_item(
        self, item_id: int, resolved_code: str
    ) -> ReviewItemRecord:
        with self._lock:
            item = self._review_items.get(item_id)
            if item is None:
                raise KeyError(f"Review item {item_id} not found")
            item.resolution = resolved_code
            item.resolved_at = datetime.now(timezone.utc)
            return item


class PostgresStore:
    """PostgreSQL store backed by `ingestion/sql/001_ingestion.sql`."""

    def __init__(self, database_url: str) -> None:
        import psycopg2

        self._database_url = database_url
        self._psycopg2 = psycopg2

    def _conn(self) -> Any:
        return self._psycopg2.connect(self._database_url)

    def register_asset(
        self,
        asset_sac: str,
        issuer_id: str,
        display_name: str,
        covenant_class: str,
        currency: str = "USD",
        asset_class: str = "Stablecoin",
    ) -> AssetRecord:
        if covenant_class not in VALID_COVENANT_CLASSES:
            raise ValueError(
                f"covenant_class must be one of {sorted(VALID_COVENANT_CLASSES)}"
            )
        if asset_class not in VALID_ASSET_CLASSES:
            raise ValueError(
                f"asset_class must be one of {sorted(VALID_ASSET_CLASSES)}"
            )
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO strata_assets (asset_sac, issuer_id, display_name, currency, asset_class, covenant_class)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (asset_sac) DO UPDATE
                    SET issuer_id = EXCLUDED.issuer_id,
                        display_name = EXCLUDED.display_name,
                        currency = EXCLUDED.currency,
                        asset_class = EXCLUDED.asset_class,
                        covenant_class = EXCLUDED.covenant_class
                RETURNING registered_at
                """,
                (asset_sac, issuer_id, display_name or asset_sac, currency.upper(), asset_class, covenant_class),
            )
            (registered_at,) = cur.fetchone()
        return AssetRecord(
            asset_sac=asset_sac,
            issuer_id=issuer_id,
            display_name=display_name or asset_sac,
            covenant_class=covenant_class,
            registered_at=registered_at,
            currency=currency.upper(),
            asset_class=asset_class,
        )

    def list_assets(self) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT a.asset_sac, a.issuer_id, a.display_name, a.currency, a.asset_class,
                       a.covenant_class, s.as_of, COALESCE(s.is_attested, FALSE)
                FROM strata_assets a
                LEFT JOIN LATERAL (
                    SELECT as_of, is_attested
                    FROM published_snapshots
                    WHERE asset_sac = a.asset_sac AND stellar_tx_hash IS NOT NULL
                    ORDER BY published_at DESC
                    LIMIT 1
                ) s ON TRUE
                ORDER BY a.registered_at ASC
                """
            )
            rows = cur.fetchall()
        return [
            {
                "assetSac": r[0],
                "issuerId": r[1],
                "displayName": r[2],
                "currency": r[3],
                "assetClass": r[4],
                "freshnessClass": compute_freshness_class(r[5], r[6], has_published=r[6] is not None),
                "isAttested": bool(r[7]),
            }
            for r in rows
        ]

    def save_pending_snapshot(
        self, snapshot: CanonicalSnapshot, canonical_hash: str
    ) -> SnapshotRecord:
        payload = snapshot.model_dump()
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO published_snapshots (
                    asset_sac, as_of, report_cid, report_hash,
                    attestor_id, is_attested, stellar_tx_hash,
                    composition_json, total_reserve_usd_cents
                )
                VALUES (%s, %s, %s, %s, %s, %s, NULL, %s::jsonb, %s)
                RETURNING id
                """,
                (
                    snapshot.asset_sac,
                    snapshot.as_of,
                    snapshot.report_cid,
                    canonical_hash,
                    snapshot.attestor_id,
                    snapshot.is_attested,
                    json.dumps(payload),
                    snapshot.total_reserve_usd_cents,
                ),
            )
            (sid,) = cur.fetchone()
        return SnapshotRecord(
            id=sid,
            asset_sac=snapshot.asset_sac,
            issuer_id=snapshot.issuer_id,
            as_of=date.fromisoformat(snapshot.as_of),
            composition=list(snapshot.composition),
            total_reserve_usd_cents=snapshot.total_reserve_usd_cents,
            attestor_id=snapshot.attestor_id,
            is_attested=snapshot.is_attested,
            issuer_sig_hex=snapshot.issuer_sig_hex,
            canonical_hash=canonical_hash,
            canonical_json=payload,
        )

    def list_pending_snapshots(self) -> list[dict[str, Any]]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, asset_sac, as_of, composition_json,
                       total_reserve_usd_cents, attestor_id, max_single_custodian_bps,
                       bridge_exposure_bps
                FROM published_snapshots
                WHERE stellar_tx_hash IS NULL
                ORDER BY id ASC
                """
            )
            rows = cur.fetchall()
        out = []
        for sid, asset_sac, as_of, comp_json, total_cents, attestor_id, max_cust, bridge_bps in rows:
            canonical_json = comp_json if isinstance(comp_json, dict) else json.loads(comp_json)
            as_of_dt = datetime.combine(as_of, time.min, tzinfo=timezone.utc)
            out.append({
                "snapshotId": sid,
                "assetSac": asset_sac,
                "asOfUnix": int(as_of_dt.timestamp()),
                "composition": [
                    [int(c["ordinal"]), int(c["bps"])]
                    for c in canonical_json.get("composition", [])
                ],
                "totalReserveUsdCents": str(int(total_cents)),
                "maxSingleCustodianBps": int(max_cust or 0),
                "bridgeExposureBps": int(bridge_bps or 0),
                "attestorId": attestor_id,
                "attestorSigHex": canonical_json.get("attestor_sig_hex", ""),
                "issuerSigHex": canonical_json.get("issuer_sig_hex", ""),
                "canonicalJson": canonical_json,
            })
        return out

    def mark_snapshot_published(
        self, snapshot_id: int, cid: str, report_hash: str, tx_hash: str
    ) -> SnapshotRecord:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE published_snapshots
                SET report_cid = %s,
                    report_hash = %s,
                    stellar_tx_hash = %s,
                    published_at = NOW()
                WHERE id = %s
                RETURNING asset_sac, as_of, published_at, attestor_id,
                          is_attested, composition_json, total_reserve_usd_cents
                """,
                (cid, report_hash, tx_hash, snapshot_id),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(f"Snapshot {snapshot_id} not found")
        canonical_json = row[5] if isinstance(row[5], dict) else json.loads(row[5])
        return SnapshotRecord(
            id=snapshot_id,
            asset_sac=row[0],
            issuer_id=canonical_json.get("issuer_id", ""),
            as_of=row[1],
            composition=canonical_json.get("composition", []),
            total_reserve_usd_cents=int(row[6]),
            attestor_id=row[3],
            is_attested=bool(row[4]),
            issuer_sig_hex=canonical_json.get("issuer_sig_hex", ""),
            canonical_hash=report_hash,
            canonical_json=canonical_json,
            report_cid=cid,
            report_hash=report_hash,
            stellar_tx_hash=tx_hash,
            published_at=row[2],
        )

    def get_latest_snapshot(self, asset_sac: str) -> SnapshotRecord | None:
        history = self.get_snapshot_history(asset_sac, limit=1)
        return history[0] if history else None

    def get_snapshot_history(
        self, asset_sac: str, limit: int = 24
    ) -> list[SnapshotRecord]:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, as_of, published_at, report_cid, report_hash,
                       attestor_id, is_attested, stellar_tx_hash,
                       composition_json, total_reserve_usd_cents
                FROM published_snapshots
                WHERE asset_sac = %s AND stellar_tx_hash IS NOT NULL
                ORDER BY published_at DESC, id DESC
                LIMIT %s
                """,
                (asset_sac, limit),
            )
            rows = cur.fetchall()
        out = []
        for r in rows:
            canonical_json = r[8] if isinstance(r[8], dict) else json.loads(r[8])
            out.append(
                SnapshotRecord(
                    id=r[0],
                    asset_sac=asset_sac,
                    issuer_id=canonical_json.get("issuer_id", ""),
                    as_of=r[1],
                    composition=canonical_json.get("composition", []),
                    total_reserve_usd_cents=int(r[9]),
                    attestor_id=r[5],
                    is_attested=bool(r[6]),
                    issuer_sig_hex=canonical_json.get("issuer_sig_hex", ""),
                    canonical_hash=r[4],
                    canonical_json=canonical_json,
                    report_cid=r[3],
                    report_hash=r[4],
                    stellar_tx_hash=r[7],
                    published_at=r[2],
                )
            )
        return out

    def add_review_item(
        self,
        asset_sac: str,
        line_text: str,
        predicted_code: str,
        confidence: float,
        reason: str,
    ) -> ReviewItemRecord:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO review_queue (
                    asset_sac, line_text, predicted_code, confidence, reason
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, created_at
                """,
                (asset_sac, line_text, predicted_code, confidence, reason),
            )
            rid, created_at = cur.fetchone()
        return ReviewItemRecord(
            id=rid,
            asset_sac=asset_sac,
            line_text=line_text,
            predicted_code=predicted_code,
            confidence=confidence,
            reason=reason,
            created_at=created_at,
        )

    def list_review_items(self, only_pending: bool = True) -> list[ReviewItemRecord]:
        where = "WHERE resolved_at IS NULL" if only_pending else ""
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, asset_sac, line_text, predicted_code, confidence,
                       reason, created_at, resolved_at, resolution
                FROM review_queue
                {where}
                ORDER BY id ASC
                """
            )
            rows = cur.fetchall()
        return [
            ReviewItemRecord(
                id=r[0],
                asset_sac=r[1],
                line_text=r[2],
                predicted_code=r[3],
                confidence=float(r[4]),
                reason=r[5],
                created_at=r[6],
                resolved_at=r[7],
                resolution=r[8],
            )
            for r in rows
        ]

    def resolve_review_item(
        self, item_id: int, resolved_code: str
    ) -> ReviewItemRecord:
        with self._conn() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE review_queue
                SET resolution = %s,
                    resolved_at = NOW()
                WHERE id = %s
                RETURNING id, asset_sac, line_text, predicted_code, confidence,
                          reason, created_at, resolved_at, resolution
                """,
                (resolved_code, item_id),
            )
            row = cur.fetchone()
            if row is None:
                raise KeyError(f"Review item {item_id} not found")
        return ReviewItemRecord(
            id=row[0],
            asset_sac=row[1],
            line_text=row[2],
            predicted_code=row[3],
            confidence=float(row[4]),
            reason=row[5],
            created_at=row[6],
            resolved_at=row[7],
            resolution=row[8],
        )


def create_store(database_url: str | None = None) -> SnapshotStore:
    """Create a PostgresStore when DATABASE_URL is set, otherwise InMemoryStore."""
    url = database_url if database_url is not None else os.environ.get("DATABASE_URL")
    if url:
        return PostgresStore(url)
    return InMemoryStore()
