# Development Setup

## Prerequisites

| Tool | Version |
|---|---|
| Rust + wasm32 | `rustup target add wasm32-unknown-unknown` |
| stellar CLI | `cargo install --locked stellar-cli --features opt` |
| Python | ≥ 3.12 |
| Node.js / Bun | ≥ 22 / ≥ 1.1 |
| PostgreSQL | 16 (Docker) |

## Contracts

```bash
cargo test
cargo build --release --target wasm32-unknown-unknown
```

## Ingestion service

```bash
docker run --name strata-pg -e POSTGRES_USER=strata \
  -e POSTGRES_PASSWORD=strata -e POSTGRES_DB=strata \
  -p 5432:5432 -d postgres:16

psql postgres://strata:strata@localhost:5432/strata \
  -f ingestion/sql/001_ingestion.sql

cd ingestion
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest tests/
uvicorn ingestion.src.api.server:app --port 8000 --reload
```

## Relay

```bash
export STRATA_PINATA_API_KEY=...
export STRATA_PINATA_SECRET=...
export STRATA_ADMIN_SECRET=S...
export STRATA_REGISTRY_CONTRACT_ID=C...
export STRATA_INGESTION_URL=http://localhost:8000

cd relay
bun install
bun run src/index.ts
```

## Web

```bash
cd web
npm install
npm run dev  # http://localhost:5173
```

## Deploy contracts

```bash
export DEPLOYER_SECRET=S...
./scripts/deploy_contracts.sh testnet
```

## Environment variables (relay)

| Variable | Purpose |
|---|---|
| `STRATA_PINATA_API_KEY` | Pinata API key for IPFS pinning |
| `STRATA_PINATA_SECRET` | Pinata secret key |
| `STRATA_ADMIN_SECRET` | Stellar secret key (submitter oracle) |
| `STRATA_REGISTRY_CONTRACT_ID` | Deployed CompositionRegistry address |
| `STRATA_INGESTION_URL` | Python ingestion service base URL |
| `STRATA_HORIZON_URL` | Stellar Horizon endpoint |
| `STRATA_NETWORK_PASSPHRASE` | testnet or mainnet passphrase |
| `STRATA_PUBLISH_INTERVAL_MS` | publication cadence (default 6h) |
