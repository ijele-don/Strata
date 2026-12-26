# Development & Deployment Setup

## Prerequisites

| Tool | Version / Install |
|---|---|
| Rust + wasm32 | `rustup target add wasm32-unknown-unknown` |
| Stellar CLI | `cargo install --locked stellar-cli --features opt` |
| Python | ≥ 3.12 |
| Node.js / Bun | ≥ 22 / ≥ 1.1 |
| PostgreSQL | 16 (optional; defaults to `InMemoryStore` if `DATABASE_URL` is unset) |

---

## 1. Soroban Contracts

```bash
# Run all 37 unit tests (attestor-directory, composition-registry, collateral-policy, sep40-adapter)
cargo test

# Build release WASM artifacts for deployment
cargo build --release --target wasm32-unknown-unknown
ls -lh target/wasm32-unknown-unknown/release/*.wasm
```

---

## 2. Python Ingestion Service, x402 & MCP

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r ingestion/requirements.txt

# Run all 31 Python tests from the repo root
PYTHONPATH=. pytest ingestion/tests

# Start API (InMemoryStore by default)
uvicorn ingestion.src.api.server:app --port 8000 --reload

# Optional: seed 9 demo Stellar assets
curl -X POST http://localhost:8000/demo/seed
```

### Using PostgreSQL (optional)

```bash
docker run --name strata-pg -e POSTGRES_USER=strata \
  -e POSTGRES_PASSWORD=strata -e POSTGRES_DB=strata \
  -p 5432:5432 -d postgres:16

export DATABASE_URL=postgres://strata:strata@localhost:5432/strata
psql "$DATABASE_URL" -f ingestion/sql/001_ingestion.sql
```

### Running the Live Poller & MCP Server

```bash
PYTHONPATH=. python -m ingestion.src.poller --config sources.json --api http://localhost:8000
PYTHONPATH=. python -m mcp.strata_mcp
```

---

## 3. TypeScript Relay

```bash
cd relay
bun install
bun test
bun run src/index.ts
```

---

## 4. SvelteKit Web Dashboard

```bash
cd web
bun install
bun test
npm run dev   # http://localhost:5173
```

---

## 5. Deploy Contracts (Testnet / Mainnet)

Deploys and initializes `AttestorDirectory`, `CompositionRegistry`, `CollateralPolicy`, and `SEP40Adapter`, writing contract IDs to `.env.contracts`:

```bash
export DEPLOYER_SECRET=S...
./scripts/deploy_contracts.sh testnet
```

---

## 6. Environment Variables Reference

### Ingestion & x402
| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string (omit for `InMemoryStore`) |
| `STRATA_CORS_ORIGINS` | Comma-separated allowed CORS origins (default `*`) |
| `STRATA_X402_PAY_TO` | Stellar `G...` address; enables HTTP 402 gate on `/agent/*` when set |
| `STRATA_X402_NETWORK` | `stellar:pubnet` (default) or `stellar:testnet` |
| `STRATA_X402_AMOUNT_STROOPS` | Price per agent query in stroops (default `10000` = 0.001 USDC) |
| `STRATA_X402_HORIZON_URL` | Optional Horizon URL for on-chain `txHash` payment verification |

### Relay
| Variable | Purpose |
|---|---|
| `STRATA_PINATA_API_KEY` | Pinata API key for IPFS pinning |
| `STRATA_PINATA_SECRET` | Pinata secret key |
| `STRATA_ADMIN_SECRET` | Stellar secret key (submitter oracle) |
| `STRATA_REGISTRY_CONTRACT_ID` | Deployed `CompositionRegistry` address |
| `STRATA_INGESTION_URL` | Python ingestion service base URL |
| `STRATA_HORIZON_URL` | Stellar Horizon endpoint |
| `STRATA_NETWORK_PASSPHRASE` | Testnet or Mainnet passphrase |
| `STRATA_PUBLISH_INTERVAL_MS` | Publication cadence (default 6h) |

### Web
| Variable | Purpose |
|---|---|
| `VITE_API_URL` | Ingestion API base URL (default `/api`) |
