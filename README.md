# Strata

**Multi-currency reserve composition, concentration, and DeFi risk-signal oracle for Stellar.**

Strata ingests reserve disclosures and CPA attestations across Stellar **stablecoins** (USDC, EURC, PYUSD, YLDS), **synthetic & bridged dollars** (USDe, USDT0), **tokenized funds** (BENJI, Ondo, JQQQ), and **regional fiat anchors** (EUR, BRL, NGN, ARS). It maps holdings into a canonical **17-category, 4-tier settlement taxonomy (v3)**, commits Ed25519-signed snapshots on-chain via Soroban, and exposes DeFi-safe risk signals and a **Composite SEP-40 oracle** for Blend v2.1 and other Stellar protocols.

---

## Why composition + risk signals matter

Coverage answers *is this asset 100% backed?* Strata answers:
1. **Settlement liquidity:** *What fraction liquidates at T+0 vs. T+1 vs. T+2 vs. variable/off-exchange?*
2. **Custodian & bridge concentration:** *Is >25% sitting at a single bank/custodian, or is 100% wrapped across a cross-chain bridge?*
3. **Protocol-safe reaction:** *Instead of dropping collateral factor to `0` on a late report (triggering cascading liquidations), should the lending market apply a bounded haircut and throttle or freeze **new** borrows?*

---

## Tier taxonomy (v3)

```
Tier 0 — T+0:  InsuredBankCash, ReposOvernight, CentralBankDeposit
Tier 1 — T+1:  TBillShort, NoteShort, SovereignBillShort
Tier 2 — T+2:  MMFGovt, MMFPrime, TokenizedFundShare, UninsuredBankCash, PerpHedgedCollateral, EquityETF
Tier 3 — Var:  TimeDeposits, CommercialPaper, Corporate, Other, ExchangeCustody
```

Supported `AssetClass` values: `Stablecoin`, `TokenizedFund`, `RegionalAnchor`, `SyntheticDollar`, `BridgedDollar`.
Tracked risk metrics per snapshot: `max_single_custodian_bps` and `bridge_exposure_bps`.

---

## How it works

```
Circle / PYUSD / USDe / USDT0 / YLDS / BENJI / stellar.toml / PDF / GENIUS
        │
        ▼ Python ingestion service + live poller
Issuer adapters & ML classifier → 17-category taxonomy (v3) → bps = 10,000 check
        │
        ▼ Canonicaliser
Deterministic JSON → SHA-256 (report_hash) → IPFS CID (dual anchor)
        │
        ▼ TypeScript relay (or permissionless attested submitter)
IPFS pin → Soroban CompositionRegistry.publish_snapshot()
        │
        ├──▶ On-chain Ed25519 verification + monotonic as_of replay guard
        ├──▶ CollateralPolicy.assess_asset() → RiskAssessment (haircuts & borrow caps)
        ├──▶ SEP40Adapter.lastprice() → Composite Reflector/Pyth/Chainlink × Strata
        └──▶ x402-gated Agent API & Strata MCP Server (stdio JSON-RPC 2.0)
```

---

## Components

| Component | Stack | Responsibility |
|---|---|---|
| `contracts/attestor-directory` | Rust/Soroban | CPA/BigFour/RegApproved Ed25519 attestor registry + TTLs |
| `contracts/composition-registry` | Rust/Soroban | Ed25519-verified snapshots, Taxonomy v3, `as_of` freshness, TTLs |
| `contracts/collateral-policy` | Rust/Soroban | `assess_asset()` gradual haircuts, borrow-cap multipliers, concentration & bridge caps |
| `contracts/sep40-adapter` | Rust/Soroban | Composite Reflector/Pyth/Chainlink + Strata SEP-40 oracle for Blend v2.1 |
| `ingestion/` | Python/FastAPI | Issuer adapters, `stellar.toml` live fetcher, PDF/ML classifier, Postgres store, `x402` API |
| `mcp/` | Python | Strata MCP Server (`list_covered_assets`, `get_asset_risk_report`, `compare_stellar_assets`) |
| `relay/` | TypeScript/Bun | Pinata IPFS pinner, Soroban submitter, 6-hour publication pipeline |
| `web/` | SvelteKit | Asset-class filter, tier stacked bars, concentration/bridge badges, history timeline |

---

## Key capabilities

- **On-chain Ed25519 attestation & replay protection.** Attested snapshots verify the registered attestor's Ed25519 signature over `report_hash` directly via `env.crypto().ed25519_verify` (allowing permissionless submission), enforce monotonic `as_of > prev.as_of`, and extend Soroban storage TTLs on every write.
- **DeFi-safe risk signals.** `CollateralPolicy.assess_asset()` returns a `RiskAssessment` (`collateral_factor_bps`, `borrow_cap_multiplier_bps`, `RiskAction`, `concentration_breach`, `bridge_breach`) so protocols throttle or freeze *new* borrows instead of causing liquidation cliffs.
- **Composite SEP-40 oracle.** `SEP40Adapter` optionally reads a live spot price from Reflector, Pyth, or Chainlink and multiplies it by Strata's `collateral_factor_bps / 10_000`.
- **Real Stellar issuer adapters & live `stellar.toml` poller.** Includes `CircleReserveAdapter` (USDC/EURC), `PyusdReserveAdapter` (PYUSD), `SyntheticDollarAdapter` (USDe), `BridgedDollarAdapter` (USDT0), `YieldStablecoinAdapter` (YLDS/MGUSD), `TokenizedFundAdapter` (BENJI/Ondo/JQQQ), `StellarAnchorAdapter` (regional anchors), `POST /ingest/live`, and `ingestion/src/poller.py`.
- **x402 & MCP Agent Surface.** `GET /agent/risk-report/{sac}` and `GET /agent/compare` support `x402` Stellar USDC micro-payments (with Horizon verification & `txHash` replay protection), and `mcp/strata_mcp.py` exposes a JSON-RPC 2.0 MCP server.

---

## Integration — two lines (Soroban)

```rust
let policy = CollateralPolicyClient::new(&env, &POLICY_ID);
let risk   = policy.assess_asset(&usdc_sac);
// risk.collateral_factor_bps, risk.borrow_cap_multiplier_bps, risk.action
```

Or use `SEP40Adapter` directly as a standard SEP-40 oracle (`lastprice`, `price`, `prices`).

---

## Honest scope limits

- **Not proof of possession.** Snapshots record an accountant's opinion or issuer disclosure at a point in time, not custody proof. `is_attested` and dual-anchoring (CID + SHA-256) make this boundary explicit.
- **Point-in-time freshness.** Freshness is measured from `as_of` (report date), not `published_at`.
- **Bootstrap ML classifier.** The PDF line classifier ships with synthetic bootstrap examples; low-confidence rows route to `/review-queue` for human resolution.

---

## Quick start

```bash
# 1. Soroban contracts (tests + wasm32 release artifacts)
cargo test
cargo build --release --target wasm32-unknown-unknown

# 2. Python ingestion service + tests (run from repo root)
pip install -r ingestion/requirements.txt
PYTHONPATH=. pytest ingestion/tests
uvicorn ingestion.src.api.server:app --port 8000 --reload

# 3. Seed 9 realistic Stellar demo assets (USDC, EURC, PYUSD, USDe, USDT0, YLDS, BENJI, JQQQ, BRLA)
curl -X POST http://localhost:8000/demo/seed

# 4. Relay & Web UI
cd relay && bun install && bun test
cd ../web && bun install && bun test && npm run dev
```

---

## Documentation

- [Architecture Overview](docs/architecture/overview.md) — system diagram, Taxonomy v3, trust model, and risk state machine
- [Soroban Contract Reference](docs/contracts/reference.md) — all 4 contracts, structs, invariants, and Blend/SEP-40 integration
- [API, x402 & MCP Guide](docs/guides/api-and-agents.md) — REST endpoints, `x402` micro-payments, MCP server, and live `stellar.toml` poller
- [Development & Deployment Setup](docs/guides/development-setup.md) — local setup, Postgres, env vars, CI, and Testnet/Mainnet deployment

---

## Contributing / Security / License

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md). Licensed under Apache 2.0 ([LICENSE](LICENSE)).
