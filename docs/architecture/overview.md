# Architecture Overview

## Why composition and risk signals matter

Coverage answers a scalar: *is this asset backed?* Strata answers a vector:
*of the reserve behind this asset, what fraction sits in each settlement tier, how concentrated is it at a single custodian or bridge, and how should a lending protocol adjust its risk parameters?*

- **Composition drifts without coverage changing.** Rotating from T-bills into prime MMF shares, uninsured bank deposits, or perp-hedged exchange margin materially changes stress liquidity while keeping headline backing at 100%.
- **DeFi-safe degradation.** Dropping a collateral factor to `0` on a late PDF report causes cascading liquidations. Strata's `CollateralPolicy.assess_asset()` applies bounded haircuts and issues `borrow_cap_multiplier_bps` + `RiskAction` signals (`Normal`, `ThrottleBorrows`, `FreezeNewBorrows`, `EmergencyReview`).

---

## System diagram

```
Circle / PYUSD / USDe / USDT0 / YLDS / BENJI / JQQQ / stellar.toml / PDF / GENIUS
         │
         ▼
┌──────────────────────────────────────────────────────────────────────┐
│                    Python Ingestion Service                          │
│                                                                      │
│  Adapters: Circle, PYUSD, USDe, USDT0, YLDS, TokenizedFund,          │
│            StellarAnchor (stellar.toml), GENIUS JSON, PDF            │
│      ↓ raw line items                                                │
│  ML Classifier (TF-IDF + LR, 17 categories, confidence gate)         │
│      ↓ classified rows / review-queue overflow                       │
│  Canonicaliser (deterministic JSON, bps = 10 000, SHA-256)           │
│      ↓ CanonicalSnapshot + report_hash                               │
│  PostgreSQL / InMemoryStore + x402 Agent API + MCP Server            │
└──────────────────────────┬───────────────────────┬───────────────────┘
                           │ pending snapshots     │ x402 / MCP reads
                           ▼                       ▼
┌──────────────────────────────────┐    ┌──────────────────────────────┐
│        TypeScript Relay          │    │  AI Agents / Treasury Bots   │
│  Pinata IPFS → CID               │    │  GET /agent/risk-report/{id} │
│  Soroban publish_snapshot()      │    │  GET /agent/compare          │
└──────────────────────────┬───────┘    │  mcp/strata_mcp.py (stdio)   │
                           │            └──────────────────────────────┘
                           ▼
┌──────────────────────────────────────────────────────────────────────┐
│                         Stellar Soroban                              │
│                                                                      │
│  AttestorDirectory   ← Ed25519 keys (BytesN<32>), CPA/BigFour/Reg    │
│  CompositionRegistry ← Ed25519 verify, monotonic as_of, Taxonomy v3  │
│  CollateralPolicy    ← assess_asset() → RiskAssessment               │
│  SEP40Adapter        ← Composite (Reflector/Pyth/Chainlink × Strata) │
└──────────────────────────┬───────────────────────────────────────────┘
                           │ public reads
                           ▼
                  SvelteKit Dashboard
    (asset-class filter, tier bars, concentration/bridge badges, history)
```

---

## Reserve tier taxonomy (v3)

| Ordinal | Code | Tier | Settlement | Typical Holdings |
|---:|---|---|---:|---|
| `0` | `InsuredBankCash` | Tier 0 | T+0 | FDIC/NCUA insured bank deposits |
| `1` | `ReposOvernight` | Tier 0 | T+0 | Overnight Treasury reverse repos |
| `12` | `CentralBankDeposit` | Tier 0 | T+0 | Central bank reserve / ECB deposit facility |
| `2` | `TBillShort` | Tier 1 | T+1 | US Treasury bills ≤ 3 months |
| `3` | `NoteShort` | Tier 1 | T+1 | US Treasury notes ≤ 12 months residual |
| `11` | `SovereignBillShort` | Tier 1 | T+1 | Non-US sovereign T-bills ≤ 3 months (EUR/BRL/NGN) |
| `4` | `MMFGovt` | Tier 2 | T+2 / gated | Government money market fund shares |
| `5` | `MMFPrime` | Tier 2 | T+2 / gated | Prime money market fund shares |
| `6` | `TokenizedFundShare` | Tier 2 | T+2 / gated | Tokenized Treasury/MMF shares (BENJI, Ondo) |
| `13` | `UninsuredBankCash` | Tier 2 | T+2 / bank risk | Commercial bank cash above deposit insurance |
| `14` | `PerpHedgedCollateral` | Tier 2 | T+2 / unwind | Delta-neutral perp-hedged collateral (USDe) |
| `16` | `EquityETF` | Tier 2 | T+2 / market | Tokenized equity/index ETF shares (JQQQ) |
| `7` | `TimeDeposits` | Tier 3 | Variable | Fixed-term bank deposits / CDs |
| `8` | `CommercialPaper` | Tier 3 | Variable | Short-term corporate commercial paper |
| `9` | `Corporate` | Tier 3 | Variable | Investment-grade corporate bonds |
| `10` | `Other` | Tier 3 | Variable | Unclassified reserve assets |
| `15` | `ExchangeCustody` | Tier 3 | Variable | CEX / off-exchange derivatives margin custody |

---

## Cryptographic trust model & Soroban hardening

1. **On-chain Ed25519 verification:** When `attestor_id` is non-empty, `CompositionRegistry.publish_snapshot` fetches the attestor's `BytesN<32>` key from `AttestorDirectory`, verifies `record.active`, and executes `env.crypto().ed25519_verify(&record.public_key, &report_hash, &attestor_sig)`. Validly attested snapshots can be submitted permissionlessly.
2. **Monotonic replay protection:** Every new snapshot must satisfy `as_of > prev.as_of` and `as_of <= ledger_timestamp`.
3. **True `as_of` freshness:** `freshness_class` measures `ledger_timestamp - snap.as_of` (never `published_at`), preventing stale report re-publication from spoofing freshness.
4. **TTL management:** All 4 contracts call `extend_ttl(17_280, 518_400)` (~1 day threshold, ~30 day bump) on persistent and instance storage on every write.

---

## Collateral factor & DeFi-safe risk state machine

```
base_factor_bps = Σ (tier_weight_bps[t] × tier_share_bps(asset, t)) / 10_000
```

Default weights: `Tier0 = 10_000`, `Tier1 = 9_800`, `Tier2 = 9_600`, `Tier3 = 8_500`.

`CollateralPolicy.assess_asset(asset)` evaluates freshness, tier bounds, attestation, single-custodian concentration (`max_single_custodian_bps`), and cross-chain bridge exposure (`bridge_exposure_bps`):

| Condition | `RiskAction` | `borrow_cap_multiplier_bps` | Collateral Factor Adjustment |
|---|---|---:|---|
| `FreshnessClass::None` | `FreezeNewBorrows` | `0` | `0` |
| `FreshnessClass::Lapsed` | `FreezeNewBorrows` | `0` | `base_factor - lapsed_haircut_bps` (default `500`) |
| Tier bounds / attestation failed | `EmergencyReview` | `0` | `base_factor - lapsed_haircut_bps` |
| Custodian or bridge breach | `ThrottleBorrows` | `5_000` (50%) | `base_factor - concentration/bridge haircuts` |
| All checks pass | `Normal` | `10_000` (100%) | `base_factor` |

---

## Composite SEP-40 Oracle (`SEP40Adapter`)

`SEP40Adapter` implements the standard SEP-40 interface (`base`, `decimals`, `resolution`, `assets`, `lastprice`, `price`, `prices`). When initialized with an external `spot_oracle` (Reflector, Pyth, or Chainlink), `lastprice(asset)` computes:

```
composite_price = (spot_price_scaled × assessment.collateral_factor_bps) / 10_000
timestamp       = min(spot.timestamp, snap.as_of)
```
