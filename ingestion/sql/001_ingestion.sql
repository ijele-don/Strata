-- Strata ingestion schema

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- Covered assets
CREATE TABLE strata_assets (
    asset_sac        TEXT PRIMARY KEY,
    issuer_id        TEXT NOT NULL,
    display_name     TEXT NOT NULL,
    currency         TEXT NOT NULL DEFAULT 'USD',
    asset_class      TEXT NOT NULL DEFAULT 'Stablecoin',
    covenant_class   TEXT NOT NULL CHECK (covenant_class IN ('Daily', 'AttestedMonthly')),
    registered_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Raw source documents (PDF bytes stored separately; this table holds metadata)
CREATE TABLE source_documents (
    id               BIGSERIAL PRIMARY KEY,
    asset_sac        TEXT NOT NULL REFERENCES strata_assets (asset_sac),
    source_type      TEXT NOT NULL CHECK (source_type IN ('AttestationPDF', 'OCC_PS01', 'IssuerJSON', 'IssuerPush')),
    as_of            DATE NOT NULL,
    fetched_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source_url       TEXT,
    raw_hash         CHAR(64) NOT NULL,
    parse_status     TEXT NOT NULL DEFAULT 'pending' CHECK (parse_status IN ('pending', 'parsed', 'review', 'rejected'))
);

-- Extracted raw line items before ML classification
CREATE TABLE raw_line_items (
    id               BIGSERIAL PRIMARY KEY,
    document_id      BIGINT NOT NULL REFERENCES source_documents (id),
    line_text        TEXT NOT NULL,
    raw_amount_text  TEXT,
    raw_pct_text     TEXT
);

-- Classified composition rows (ML output)
CREATE TABLE classified_rows (
    id               BIGSERIAL PRIMARY KEY,
    document_id      BIGINT NOT NULL REFERENCES source_documents (id),
    category_code    TEXT NOT NULL,
    tier             INTEGER NOT NULL CHECK (tier BETWEEN 0 AND 3),
    bps              INTEGER NOT NULL CHECK (bps BETWEEN 0 AND 10000),
    confidence       REAL NOT NULL,
    needs_review     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Published snapshots (mirrors on-chain state)
CREATE TABLE published_snapshots (
    id               BIGSERIAL PRIMARY KEY,
    asset_sac        TEXT NOT NULL REFERENCES strata_assets (asset_sac),
    document_id      BIGINT REFERENCES source_documents (id),
    as_of            DATE NOT NULL,
    published_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    report_cid       TEXT NOT NULL,
    report_hash      CHAR(64) NOT NULL,
    attestor_id      TEXT NOT NULL DEFAULT '',
    is_attested      BOOLEAN NOT NULL DEFAULT FALSE,
    stellar_tx_hash  TEXT,
    composition_json         JSONB NOT NULL,
    total_reserve_usd_cents  NUMERIC NOT NULL,
    max_single_custodian_bps INTEGER NOT NULL DEFAULT 0,
    bridge_exposure_bps      INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX idx_snapshots_asset ON published_snapshots (asset_sac, published_at DESC);

-- Review queue for uncertain ML classifications
CREATE TABLE review_queue (
    id               BIGSERIAL PRIMARY KEY,
    document_id      BIGINT REFERENCES source_documents (id),
    asset_sac        TEXT NOT NULL DEFAULT '',
    line_text        TEXT NOT NULL DEFAULT '',
    predicted_code   TEXT NOT NULL DEFAULT '',
    confidence       REAL NOT NULL DEFAULT 0,
    reason           TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    resolved_at      TIMESTAMPTZ,
    resolution       TEXT
);
