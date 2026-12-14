# Architecture Overview

## Why composition and not just coverage

Plimsoll answers a scalar: *is this asset backed?* Strata answers a vector:
*of the reserve behind this asset, what fraction sits in each settlement
tier right now?*

The distinction matters because:

- **Composition changes without coverage changing.** An issuer can stay 100%
  covered while rotating from T-bills into prime MMF shares. Same coverage,
  materially different liquidity in a stress scenario.
- **Composition is what collateral policy consumes.** A lending protocol prices
  not "is it covered" but "how much of this reserve liquidates at T+0 vs T+2
  vs gated behind redemptions." Tier shares feed haircut arithmetic directly.

## System diagram

```
GENIUS monthly disclosures  OCC Form PS-01 (daily)  Attestation PDFs
         │                           │                      │
         ▼                           ▼                      ▼
┌─────────────────────────────────────────────────────────────────┐
│                  Python Ingestion Service                        │
│                                                                  │
│  Adapters: GeniusDisclosureAdapter, PDFAttestationAdapter        │
│      ↓ raw line items                                            │
│  ML Classifier (TF-IDF + LR, 11 categories, confidence gate)    │
│      ↓ classified rows / review-queue overflow                   │
│  Canonicaliser (deterministic JSON, bps invariant, SHA-256)      │
│      ↓ CanonicalSnapshot + sha256 hash                           │
│  PostgreSQL (append-only evidence trail + review queue)          │
└──────────────────────────────┬──────────────────────────────────┘
                               │  pending snapshots (HTTP poll)
                               ▼
┌─────────────────────────────────────────────────────────────────┐
│                  TypeScript Relay                                 │
│                                                                  │
│  IPFS Pinner (Pinata) → CID                                      │
│  SHA-256(canonical JSON) → report_hash                           │
│  SorobanRelayClient.publishSnapshot() → tx hash                  │
└──────────────────────────────┬──────────────────────────────────┘
                               │  publish_snapshot()
                               ▼
┌─────────────────────────────────────────────────────────────────┐
│                    Stellar Soroban                                │
│                                                                  │
│  AttestorDirectory  ← register CPA/BigFour/RegApproved firms     │
│  CompositionRegistry ← indexed snapshots, freshness classes      │
│      tier_share_bps(asset, Tier::Zero) → u32                     │
│      freshness_class(asset) → Daily|AttestedMonthly|Lapsed|None  │
│  CollateralPolicy  ← tier-weighted collateral_factor(asset) → u32│
│      factor = Σ(tier_weight × tier_share) / 10000                │
│      recalculates automatically on every new snapshot            │
└──────────────────────────────┬──────────────────────────────────┘
                               │  public reads
                               ▼
                    SvelteKit Dashboard
              (tier bars, history timeline, anchor links)
```

## Reserve tier taxonomy

```
Tier 0 (T+0):  InsuredBankCash, ReposOvernight
Tier 1 (T+1):  TBillShort, NoteShort
Tier 2 (T+2):  MMFGovt, MMFPrime, TokenizedFundShare
Tier 3 (Var):  TimeDeposits, CommercialPaper, Corporate, Other
```

## What a snapshot proves — and what it doesn't

A published snapshot proves:
- An issuer (and optionally a registered CPA) signed this exact composition
  as of this date.
- The composition sums to 10 000 bps — the invariant is enforced before
  any snapshot reaches the chain.
- The source document is content-addressed (CID) with an independent tamper
  check (SHA-256), both committed on-chain.

It does **not** prove that the underlying assets exist or are unencumbered.
That is an attestor's job. The `is_attested` flag and the dual-anchor design
make this boundary explicit. User-facing copy must state this clearly.

## Collateral factor computation

```
factor_bps = Σ (tier_weight_bps[t] × tier_share_bps(asset, t)) / 10000
```

Default weights: Tier0=10000, Tier1=9800, Tier2=9600, Tier3=8500.

The factor recalculates the moment a new snapshot is published — no
governance vote, no committee decision, no manual update. This is what
"lender-consumable" means in practice.

## Freshness gates

| Class | Grace window | Source cadence |
|---|---|---|
| `Daily` | 26 hours | OCC Form PS-01 issuers |
| `AttestedMonthly` | 32 days | GENIUS Act monthly + attestation |
| `Lapsed` | Exceeded window | Query returns unknown / zero |
| `None` | No snapshot ever | Query returns unknown / zero |

Consumer contracts call `freshness_class(asset)` before consuming
composition data. Lapsed assets return 0 from `collateral_factor`.
