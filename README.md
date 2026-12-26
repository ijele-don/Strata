# Strata

**Reserve composition oracle for Stellar stablecoins.**

Strata ingests issuer attestations and regulatory disclosures, maps them into
a canonical tier taxonomy, commits signed snapshots on-chain via Soroban, and
lets any contract query "what % of this stablecoin's reserve is T+0 liquid
vs T+2 gated fund shares — and how fresh is that figure?"

The result is a **tier-weighted collateral factor that recalculates itself
the moment a new snapshot is published** — no governance vote, no committee
decision, no manual update.

---

## The gap this fills

[Plimsoll](https://github.com/plimsoll) answers: *is this asset backed, by whom,
how recently?* Strata answers: *of the reserve behind this asset, what fraction
sits in each settlement tier right now?*

Coverage and composition are complementary, not redundant. The March 2023 SVB
episode demonstrated this exactly: USDC was covered until it wasn't — the
failure was **composition** (a large fraction in a single bank's deposits), not
coverage.

The GENIUS Act (effective January 2027) mandates monthly composition
disclosures. The OCC Form PS-01 requires daily reserve breakdowns from
registered issuers. That is the data exhaust Strata turns into on-chain
infrastructure.

---

## Tier taxonomy (v3)

```
Tier 0 — T+0:  InsuredBankCash, ReposOvernight, CentralBankDeposit
Tier 1 — T+1:  TBillShort, NoteShort, SovereignBillShort
Tier 2 — T+2:  MMFGovt, MMFPrime, TokenizedFundShare, UninsuredBankCash, PerpHedgedCollateral, EquityETF
Tier 3 — Var:  TimeDeposits, CommercialPaper, Corporate, Other, ExchangeCustody
```

Supports multi-currency Stellar assets (`Stablecoin`, `TokenizedFund`, `RegionalAnchor`, `SyntheticDollar`, `BridgedDollar`) and tracks `max_single_custodian_bps` and `bridge_exposure_bps` to detect bank concentration and cross-chain bridge risk.

---

## How it works

```
Issuer disclosure JSON / Attestation PDF / OCC PS-01
        │
        ▼ Python ingestion pipeline
ML classifier → 11-category taxonomy → bps invariant check
        │
        ▼ Canonicaliser
deterministic JSON → SHA-256 → IPFS CID (dual anchor)
        │
        ▼ TypeScript relay
IPFS pin → Soroban CompositionRegistry.publish_snapshot()
        │
        ▼ On-chain queries
tier_share_bps(asset, Tier::Zero) → u32          ← lending protocol gate
collateral_factor(asset) → u32                   ← tier-weighted haircut
freshness_class(asset) → Daily|AttestedMonthly   ← staleness guard
```

---

## Components

| Component | Stack | Responsibility |
|---|---|---|
| `contracts/attestor-directory` | Rust/Soroban | CPA/BigFour/RegApproved attestor registry |
| `contracts/composition-registry` | Rust/Soroban | Signed tier snapshots, freshness classes, tier/category queries |
| `contracts/collateral-policy` | Rust/Soroban | Tier-weighted collateral factor, `assess_asset()` risk signals |
| `contracts/sep40-adapter` | Rust/Soroban | Composite Reflector/Pyth/Chainlink + Strata SEP-40 oracle adapter for Blend v2.1 |
| `ingestion/` | Python/FastAPI | GENIUS/Circle/PYUSD/USDe/USDT0/YLDS/BENJI/`stellar.toml` fetchers, x402 agent API |
| `mcp/` | Python | Strata MCP Server (`list_covered_assets`, `get_asset_risk_report`, `compare_stellar_assets`) |
| `relay/` | TypeScript/Bun | IPFS pinner, Soroban submitter, 6-hour publication pipeline |
| `web/` | SvelteKit | Tier stacked bar, composition table, snapshot history timeline |

---

## Integration — two lines

```rust
// In any Soroban consumer contract:
let registry = CompositionRegistryClient::new(&env, &REGISTRY_ID);
let policy   = CollateralPolicyClient::new(&env, &POLICY_ID);

// Gate on risk assessment (gradual haircuts, borrow-cap multiplier, concentration check):
let risk = policy.assess_asset(&usdc_sac); // RiskAction::Normal | ThrottleBorrows | FreezeNewBorrows
let factor = risk.collateral_factor_bps;
```

---

## Honest scope limits

- **On-chain Ed25519 attestation & TTL management.** Attested snapshots verify
  the attestor's Ed25519 signature over `report_hash` directly via
  `env.crypto().ed25519_verify` and enforce monotonic `as_of` replay protection
  and Soroban storage TTL extensions.
- **Not proof of possession.** Snapshots record an accountant's opinion at a
  point in time, not custody proof. The `is_attested` flag and dual-anchor
  design make this boundary explicit; user-facing copy states it clearly.
- **Point-in-time freshness.** Freshness is measured from `as_of` (report date),
  not `published_at`. Lapsed snapshots trigger `FreezeNewBorrows` with a bounded
  haircut rather than an abrupt LTV cliff to 0.
- **Real Stellar issuer adapters & live `stellar.toml` poller.** Includes
  `CircleReserveAdapter` (USDC/EURC), `PyusdReserveAdapter` (Paxos PYUSD),
  `SyntheticDollarAdapter` (USDe), `BridgedDollarAdapter` (USDT0),
  `YieldStablecoinAdapter` (YLDS/MGUSD), `TokenizedFundAdapter` (BENJI/Ondo/JQQQ),
  `StellarAnchorAdapter` (EUR, BRL, NGN, ARS regional anchors), `LiveIssuerFetcher`
  (`POST /ingest/live`), `ingestion/src/poller.py`, and `/demo/seed`.
- **Composite SEP-40 oracle compatibility.** `contracts/sep40-adapter` exposes
  standard `lastprice`, `price`, `prices`, `assets`, `base`, `decimals`, and
  `resolution`, optionally multiplying live spot prices from Reflector/Pyth/Chainlink
  by Strata's `assess_asset()` haircut for Blend v2.1.
- **x402 & MCP Agent Surface.** `GET /agent/risk-report/{sac}` and
  `GET /agent/compare` support `x402` Stellar USDC micro-payments, and
  `mcp/strata_mcp.py` exposes a JSON-RPC 2.0 MCP server for autonomous agents.

---

## Quick start

```bash
cargo test

psql $DATABASE_URL -f ingestion/sql/001_ingestion.sql
cd ingestion && pip install -r requirements.txt && pytest

export DEPLOYER_SECRET=S...
./scripts/deploy_contracts.sh testnet

cd relay && bun run src/index.ts &
cd web   && npm run dev
```

---

## Contributing / Security

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
Taxonomy changes and canonicaliser invariant changes require two approvals.

## License

Apache 2.0 — see [LICENSE](LICENSE).
