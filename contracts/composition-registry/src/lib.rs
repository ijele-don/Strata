//! # CompositionRegistry
//!
//! The core Strata primitive. Stores signed, dated, tier-mapped composition
//! snapshots for covered stablecoin assets and answers the queries that
//! lending protocols need: "what % of this asset's reserve is in Tier-0
//! liquid assets, and how fresh is that figure?"
//!
//! ## Reserve tier taxonomy (v1)
//!
//! Tiers capture *settlement finality*, not credit quality. A lending
//! protocol's risk model cares about "can I liquidate this in a stress
//! scenario?" — which depends on how fast the reserve converts to cash.
//!
//! | Tier | Settlement | Category codes |
//! |------|-----------|----------------|
//! | 0 (immediate) | T+0 | `InsuredBankCash`, `ReposOvernight` |
//! | 1 (next-day) | T+1 | `TBillShort`, `NoteShort` |
//! | 2 (fund) | T+2/gated | `MMFGovt`, `MMFPrime`, `TokenizedFundShare` |
//! | 3 (other) | Variable | `TimeDeposits`, `CommercialPaper`, `Corporate`, `Other` |
//!
//! ## What a snapshot proves
//!
//! A snapshot is a commitment to a report's claim. It proves:
//! - The issuer (and optionally a registered attestor) signed this exact
//!   composition as of this date.
//! - The composition sums to 10 000 bps (the invariant is enforced at publish).
//! - The source document is content-addressed (CID + SHA-256 dual anchor).
//!
//! It does NOT prove that the underlying assets exist — that is an attestor's
//! job. The contract makes this distinction explicit via the `IsAttested` flag
//! and consumer-facing docs repeat it.
//!
//! ## Freshness classes
//!
//! Snapshots age out of their freshness class as follows:
//! - `Daily` — requires a snapshot published within 24h (OCC-registered issuers)
//! - `AttestedMonthly` — requires attested snapshot within 32 days
//! - `Lapsed` — no snapshot within the covenant window; queries return Unknown
//!
//! Consumer contracts call `freshness_class` before consuming a snapshot.

#![no_std]

use soroban_sdk::{
    contract, contractimpl, contracttype, symbol_short,
    Address, Bytes, BytesN, Env, Map, String, Symbol, Vec,
};

// ── Constants ─────────────────────────────────────────────────────────────────

const TAXONOMY_VERSION: u32 = 3;
const TOTAL_BPS: u32 = 10_000;
const MAX_CATEGORIES: u32 = 20;
const MAX_CATEGORY_ORDINAL: u32 = 16;
const DAILY_FRESHNESS_SECS: u64 = 26 * 3600;        // 26h grace
const MONTHLY_FRESHNESS_SECS: u64 = 32 * 24 * 3600; // 32-day grace
const MAX_HISTORY: u32 = 24;                          // snapshots retained per asset
const TTL_THRESHOLD: u32 = 17_280;                    // ~1 day at 5s ledgers
const TTL_BUMP: u32 = 518_400;                        // ~30 days at 5s ledgers

// ── Storage keys ─────────────────────────────────────────────────────────────

#[contracttype]
#[derive(Clone)]
pub enum DataKey {
    Admin,
    DirectoryAddress,
    AssetConfig(Address),          // asset SAC → AssetConfig
    LatestSnapshot(Address),       // asset SAC → CompositionSnapshot
    SnapshotHistory(Address),      // asset SAC → Vec<CompositionSnapshot>
    AllAssets,
}

// ── Types ─────────────────────────────────────────────────────────────────────

/// Canonical reserve category codes (taxonomy v2).
#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Category {
    // Tier 0 (T+0)
    InsuredBankCash,    // 0
    ReposOvernight,     // 1
    // Tier 1 (T+1)
    TBillShort,         // 2
    NoteShort,          // 3
    // Tier 2 (T+2 / gated)
    MMFGovt,            // 4
    MMFPrime,           // 5
    TokenizedFundShare, // 6
    // Tier 3 (Variable / other)
    TimeDeposits,       // 7
    CommercialPaper,    // 8
    Corporate,          // 9
    Other,              // 10
    // Taxonomy v2 additions (multi-currency, anchors, uninsured bank risk)
    SovereignBillShort, // 11 (Tier 1)
    CentralBankDeposit, // 12 (Tier 0)
    UninsuredBankCash,  // 13 (Tier 2)
    // Taxonomy v3 additions (2026 Stellar dollars & RWAs)
    PerpHedgedCollateral, // 14 (Tier 2) — e.g. USDe delta-neutral hedged
    ExchangeCustody,      // 15 (Tier 3) — CEX / off-exchange margin custody
    EquityETF,            // 16 (Tier 2) — tokenized equity/index ETF (e.g. JQQQ)
}

/// Asset classification for Stellar ecosystem coverage.
#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum AssetClass {
    Stablecoin,
    TokenizedFund,
    RegionalAnchor,
    SyntheticDollar,
    BridgedDollar,
}

/// Settlement tier — the consumer-facing aggregation.
#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Tier {
    Zero,  // T+0
    One,   // T+1
    Two,   // T+2 / gated fund
    Three, // Variable / other
}

/// Freshness classification of the latest snapshot for an asset.
#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum FreshnessClass {
    Daily,
    AttestedMonthly,
    Lapsed,
    None,
}

/// Risk & concentration metrics attached to a composition snapshot.
#[contracttype]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RiskMetrics {
    pub max_single_custodian_bps: u32,
    pub bridge_exposure_bps: u32,
}

/// Configuration for a covered asset.
#[contracttype]
#[derive(Clone, Debug)]
pub struct AssetConfig {
    pub asset: Address,
    pub issuer_id: String,
    pub currency: String,
    pub asset_class: AssetClass,
    pub covenant_class: FreshnessClass,
    pub registered_at: u64,
    pub active: bool,
}

/// A single signed composition snapshot.
#[contracttype]
#[derive(Clone, Debug)]
pub struct CompositionSnapshot {
    /// Taxonomy version used to interpret category ordinals.
    pub taxonomy_version: u32,
    /// Unix timestamp of the report's `as_of` date (not the publish time).
    pub as_of: u64,
    /// Unix timestamp when this snapshot was published on-chain.
    pub published_at: u64,
    /// Category → basis-points allocation. Must sum to exactly 10 000.
    pub composition: Map<u32, u32>, // u32 key = Category ordinal
    /// Total reserve in USD cents (avoids float; 100 = $1.00).
    pub total_reserve_usd_cents: u128,
    /// Largest single-custodian/bank concentration in bps (0..=10 000).
    pub max_single_custodian_bps: u32,
    /// Cross-chain bridge lockbox exposure in bps (0..=10 000, e.g. LayerZero/Axelar).
    pub bridge_exposure_bps: u32,
    /// IPFS CID of the source report (content-addressed).
    pub report_cid: String,
    /// SHA-256 of the canonical snapshot JSON — independent tamper check.
    pub report_hash: BytesN<32>,
    /// ID of the attestor from AttestorDirectory (empty = issuer-only).
    pub attestor_id: String,
    /// True iff the attestor_id refers to a non-Issuer class registered attestor
    /// whose Ed25519 signature over `report_hash` was verified on-chain.
    pub is_attested: bool,
    /// Issuer-signed payload hash (32 bytes).
    pub issuer_sig_hash: BytesN<32>,
}

#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum LicenseClass {
    CPA,
    BigFour,
    RegApproved,
    Issuer,
}

#[contracttype]
#[derive(Clone, Debug)]
pub struct AttestorRecord {
    pub attestor_id: String,
    pub display_name: String,
    pub public_key: BytesN<32>,
    pub license_class: LicenseClass,
    pub registered_at: u64,
    pub active: bool,
}

#[soroban_sdk::contractclient(name = "AttestorDirectoryClient")]
pub trait AttestorDirectoryInterface {
    fn get_attestor(env: Env, attestor_id: String) -> AttestorRecord;
}

// ── Events ────────────────────────────────────────────────────────────────────

const EVT_SNAPSHOT: Symbol = symbol_short!("SNAP");
const EVT_ASSET: Symbol = symbol_short!("ASSET");

// ── Contract ──────────────────────────────────────────────────────────────────

#[contract]
pub struct CompositionRegistry;

#[contractimpl]
impl CompositionRegistry {
    pub fn init(env: Env, admin: Address, directory: Address) {
        if env.storage().persistent().has(&DataKey::Admin) {
            panic!("already initialised");
        }
        env.storage().persistent().set(&DataKey::Admin, &admin);
        env.storage()
            .persistent()
            .set(&DataKey::DirectoryAddress, &directory);
        env.storage()
            .persistent()
            .set(&DataKey::AllAssets, &Vec::<Address>::new(&env));
        Self::bump_key(&env, &DataKey::Admin);
        Self::bump_key(&env, &DataKey::DirectoryAddress);
        Self::bump_key(&env, &DataKey::AllAssets);
        Self::bump_instance(&env);
    }

    pub fn taxonomy_version(_env: Env) -> u32 {
        TAXONOMY_VERSION
    }

    // ── Asset registration ────────────────────────────────────────────────────

    /// Register a stablecoin, tokenized fund, or regional anchor for tracking. Admin only.
    pub fn register_asset(
        env: Env,
        asset: Address,
        issuer_id: String,
        currency: String,
        asset_class: AssetClass,
        covenant_class: FreshnessClass,
    ) -> AssetConfig {
        Self::require_admin(&env);

        if currency.len() == 0 {
            panic!("currency must not be empty");
        }

        let cfg_key = DataKey::AssetConfig(asset.clone());
        if env.storage().persistent().has(&cfg_key) {
            panic!("asset already registered");
        }

        let config = AssetConfig {
            asset: asset.clone(),
            issuer_id,
            currency,
            asset_class,
            covenant_class,
            registered_at: env.ledger().timestamp(),
            active: true,
        };
        env.storage().persistent().set(&cfg_key, &config);
        Self::bump_key(&env, &cfg_key);

        let mut all: Vec<Address> = env
            .storage()
            .persistent()
            .get(&DataKey::AllAssets)
            .unwrap_or(Vec::new(&env));
        all.push_back(asset.clone());
        env.storage().persistent().set(&DataKey::AllAssets, &all);
        Self::bump_key(&env, &DataKey::AllAssets);
        Self::bump_instance(&env);

        env.events().publish((EVT_ASSET, asset), ());
        config
    }

    /// Activate or deactivate a registered asset. Admin only.
    pub fn set_asset_active(env: Env, asset: Address, active: bool) {
        Self::require_admin(&env);
        let cfg_key = DataKey::AssetConfig(asset.clone());
        let mut config: AssetConfig = env
            .storage()
            .persistent()
            .get(&cfg_key)
            .expect("asset not registered");
        config.active = active;
        env.storage().persistent().set(&cfg_key, &config);
        Self::bump_key(&env, &cfg_key);
        Self::bump_instance(&env);
    }

    /// Return the configuration for a registered asset.
    pub fn get_asset_config(env: Env, asset: Address) -> AssetConfig {
        env.storage()
            .persistent()
            .get(&DataKey::AssetConfig(asset))
            .expect("asset not registered")
    }

    // ── Snapshot publication ──────────────────────────────────────────────────

    /// Publish a composition snapshot.
    ///
    /// Attested snapshots carrying a valid Ed25519 signature over `report_hash`
    /// from an active non-Issuer attestor in `AttestorDirectory` can be
    /// submitted permissionlessly. Unattested (issuer-only) snapshots require
    /// admin authorization.
    pub fn publish_snapshot(
        env: Env,
        asset: Address,
        as_of: u64,
        composition: Map<u32, u32>,
        total_reserve_usd_cents: u128,
        risk_metrics: RiskMetrics,
        report_cid: String,
        report_hash: BytesN<32>,
        attestor_id: String,
        attestor_sig: BytesN<64>,
        issuer_sig_hash: BytesN<32>,
    ) -> CompositionSnapshot {
        // 1 — asset must be registered and active
        let config: AssetConfig = env
            .storage()
            .persistent()
            .get(&DataKey::AssetConfig(asset.clone()))
            .expect("asset not registered");
        if !config.active {
            panic!("asset is not active");
        }

        // 2 — as_of sanity & monotonic replay protection
        let now = env.ledger().timestamp();
        if as_of > now {
            panic!("as_of is in the future");
        }
        if now - as_of > MONTHLY_FRESHNESS_SECS + 2 * 24 * 3600 {
            panic!("as_of is too far in the past");
        }
        if let Some(prev) = env
            .storage()
            .persistent()
            .get::<DataKey, CompositionSnapshot>(&DataKey::LatestSnapshot(asset.clone()))
        {
            if as_of <= prev.as_of {
                panic!("as_of must be newer than latest snapshot");
            }
        }

        // 3 — composition bps invariant, canonical keys, & concentration/bridge bounds
        let max_single_custodian_bps = risk_metrics.max_single_custodian_bps;
        let bridge_exposure_bps = risk_metrics.bridge_exposure_bps;
        if composition.len() == 0 || composition.len() > MAX_CATEGORIES {
            panic!("composition must have 1–20 category entries");
        }
        if max_single_custodian_bps > TOTAL_BPS {
            panic!("max_single_custodian_bps must not exceed 10000");
        }
        if bridge_exposure_bps > TOTAL_BPS {
            panic!("bridge_exposure_bps must not exceed 10000");
        }
        let mut total_bps: u32 = 0;
        for (key, bps) in composition.iter() {
            if key > MAX_CATEGORY_ORDINAL {
                panic!("unknown category ordinal");
            }
            total_bps = total_bps
                .checked_add(bps)
                .expect("bps overflow");
        }
        if total_bps != TOTAL_BPS {
            panic!("composition shares must sum to exactly 10000 bps");
        }

        // 4 — total reserve & dual-anchor integrity
        if total_reserve_usd_cents == 0 {
            panic!("total_reserve_usd_cents must be positive");
        }
        if report_cid.len() == 0 {
            panic!("report_cid must not be empty");
        }
        if report_hash == BytesN::from_array(&env, &[0u8; 32]) {
            panic!("report_hash must be non-zero");
        }

        // 5 — attestor Ed25519 signature verification (or admin fallback for issuer-only)
        let dir_addr: Address = env
            .storage()
            .persistent()
            .get(&DataKey::DirectoryAddress)
            .expect("not initialised");
        let empty_id: String = String::from_str(&env, "");
        let is_attested = if attestor_id != empty_id {
            let dir = AttestorDirectoryClient::new(&env, &dir_addr);
            let record = dir.get_attestor(&attestor_id);
            if !record.active {
                panic!("attestor_id is not an active registered attestor");
            }
            let msg = Bytes::from_slice(&env, &report_hash.to_array());
            env.crypto()
                .ed25519_verify(&record.public_key, &msg, &attestor_sig);
            let attested = record.license_class != LicenseClass::Issuer;
            if !attested {
                Self::require_admin(&env);
            }
            attested
        } else {
            Self::require_admin(&env);
            false
        };

        let snapshot = CompositionSnapshot {
            taxonomy_version: TAXONOMY_VERSION,
            as_of,
            published_at: now,
            composition,
            total_reserve_usd_cents,
            max_single_custodian_bps,
            bridge_exposure_bps,
            report_cid: report_cid.clone(),
            report_hash,
            attestor_id,
            is_attested,
            issuer_sig_hash,
        };

        // Store latest and append to history (capped at MAX_HISTORY)
        let latest_key = DataKey::LatestSnapshot(asset.clone());
        env.storage().persistent().set(&latest_key, &snapshot);
        Self::bump_key(&env, &latest_key);

        let hist_key = DataKey::SnapshotHistory(asset.clone());
        let mut history: Vec<CompositionSnapshot> = env
            .storage()
            .persistent()
            .get(&hist_key)
            .unwrap_or(Vec::new(&env));
        history.push_back(snapshot.clone());
        if history.len() > MAX_HISTORY {
            // Drop oldest — Soroban Vecs are ordered; remove front by rebuilding
            let mut trimmed = Vec::new(&env);
            for i in 1..history.len() {
                trimmed.push_back(history.get(i).unwrap());
            }
            history = trimmed;
        }
        env.storage().persistent().set(&hist_key, &history);
        Self::bump_key(&env, &hist_key);
        Self::bump_instance(&env);

        env.events().publish((EVT_SNAPSHOT, asset), report_cid);
        snapshot
    }

    // ── Queries ───────────────────────────────────────────────────────────────

    /// Returns the latest snapshot for an asset.
    pub fn latest_snapshot(env: Env, asset: Address) -> CompositionSnapshot {
        env.storage()
            .persistent()
            .get(&DataKey::LatestSnapshot(asset))
            .expect("no snapshot for this asset")
    }

    /// Returns all retained snapshots (up to MAX_HISTORY) for an asset.
    pub fn snapshot_history(env: Env, asset: Address) -> Vec<CompositionSnapshot> {
        env.storage()
            .persistent()
            .get(&DataKey::SnapshotHistory(asset))
            .unwrap_or(Vec::new(&env))
    }

    /// Returns the basis-point share for a specific tier in the latest snapshot.
    /// This is the primary query for lending-protocol collateral policy.
    pub fn tier_share_bps(env: Env, asset: Address, tier: Tier) -> u32 {
        let snap: CompositionSnapshot = env
            .storage()
            .persistent()
            .get(&DataKey::LatestSnapshot(asset))
            .expect("no snapshot for this asset");
        Self::compute_tier_bps(&snap.composition, tier)
    }

    /// Returns the basis-point share for a single category in the latest snapshot.
    pub fn category_share_bps(env: Env, asset: Address, category: u32) -> u32 {
        let snap: CompositionSnapshot = env
            .storage()
            .persistent()
            .get(&DataKey::LatestSnapshot(asset))
            .expect("no snapshot for this asset");
        snap.composition.get(category).unwrap_or(0)
    }

    /// Returns the largest single-custodian concentration (bps) in the latest snapshot.
    pub fn max_custodian_bps(env: Env, asset: Address) -> u32 {
        let snap: CompositionSnapshot = env
            .storage()
            .persistent()
            .get(&DataKey::LatestSnapshot(asset))
            .expect("no snapshot for this asset");
        snap.max_single_custodian_bps
    }

    /// Returns the cross-chain bridge exposure (bps) in the latest snapshot.
    pub fn bridge_exposure_bps(env: Env, asset: Address) -> u32 {
        let snap: CompositionSnapshot = env
            .storage()
            .persistent()
            .get(&DataKey::LatestSnapshot(asset))
            .expect("no snapshot for this asset");
        snap.bridge_exposure_bps
    }

    /// Returns the freshness class of the latest snapshot for an asset.
    /// Consumers MUST call this before trusting the composition data.
    ///
    /// Age is measured from `as_of` (the report date) rather than `published_at`
    /// so re-publishing an old report cannot spoof freshness.
    pub fn freshness_class(env: Env, asset: Address) -> FreshnessClass {
        let config: AssetConfig = env
            .storage()
            .persistent()
            .get(&DataKey::AssetConfig(asset.clone()))
            .expect("asset not registered");

        let snap: Option<CompositionSnapshot> = env
            .storage()
            .persistent()
            .get(&DataKey::LatestSnapshot(asset));

        match snap {
            None => FreshnessClass::None,
            Some(s) => {
                let age = env.ledger().timestamp().saturating_sub(s.as_of);
                match config.covenant_class {
                    FreshnessClass::Daily => {
                        if age <= DAILY_FRESHNESS_SECS {
                            FreshnessClass::Daily
                        } else {
                            FreshnessClass::Lapsed
                        }
                    }
                    FreshnessClass::AttestedMonthly => {
                        if age <= MONTHLY_FRESHNESS_SECS {
                            FreshnessClass::AttestedMonthly
                        } else {
                            FreshnessClass::Lapsed
                        }
                    }
                    _ => FreshnessClass::Lapsed,
                }
            }
        }
    }

    pub fn all_assets(env: Env) -> Vec<Address> {
        env.storage()
            .persistent()
            .get(&DataKey::AllAssets)
            .unwrap_or(Vec::new(&env))
    }

    // ── Internal ──────────────────────────────────────────────────────────────

    /// Aggregate bps for all categories in a given tier.
    fn compute_tier_bps(composition: &Map<u32, u32>, tier: Tier) -> u32 {
        // Tier membership by Category ordinal (taxonomy v3):
        // Tier0: 0 (InsuredBankCash), 1 (ReposOvernight), 12 (CentralBankDeposit)
        // Tier1: 2 (TBillShort), 3 (NoteShort), 11 (SovereignBillShort)
        // Tier2: 4 (MMFGovt), 5 (MMFPrime), 6 (TokenizedFundShare), 13 (UninsuredBankCash),
        //        14 (PerpHedgedCollateral), 16 (EquityETF)
        // Tier3: 7 (TimeDeposits), 8 (CommercialPaper), 9 (Corporate), 10 (Other),
        //        15 (ExchangeCustody)
        let keys: &[u32] = match tier {
            Tier::Zero => &[0, 1, 12],
            Tier::One => &[2, 3, 11],
            Tier::Two => &[4, 5, 6, 13, 14, 16],
            Tier::Three => &[7, 8, 9, 10, 15],
        };
        let mut total: u32 = 0;
        for &key in keys {
            total += composition.get(key).unwrap_or(0);
        }
        total
    }

    fn require_admin(env: &Env) {
        let admin: Address = env
            .storage()
            .persistent()
            .get(&DataKey::Admin)
            .expect("not initialised");
        admin.require_auth();
    }

    fn bump_key(env: &Env, key: &DataKey) {
        env.storage()
            .persistent()
            .extend_ttl(key, TTL_THRESHOLD, TTL_BUMP);
    }

    fn bump_instance(env: &Env) {
        env.storage()
            .instance()
            .extend_ttl(TTL_THRESHOLD, TTL_BUMP);
    }
}

// ── Tests ─────────────────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;
    use ed25519_dalek::{Signer, SigningKey};
    use soroban_sdk::{
        testutils::{Address as _, Ledger},
        Address, BytesN, Env, Map,
    };

    fn hash(env: &Env, s: u8) -> BytesN<32> {
        BytesN::from_array(env, &[s; 32])
    }

    fn zero_sig(env: &Env) -> BytesN<64> {
        BytesN::from_array(env, &[0u8; 64])
    }

    fn metrics(max_single_custodian_bps: u32, bridge_exposure_bps: u32) -> RiskMetrics {
        RiskMetrics {
            max_single_custodian_bps,
            bridge_exposure_bps,
        }
    }

    fn attestor_keypair() -> SigningKey {
        SigningKey::from_bytes(&[42u8; 32])
    }

    fn sign_hash(env: &Env, key: &SigningKey, report_hash: &BytesN<32>) -> BytesN<64> {
        let sig = key.sign(&report_hash.to_array());
        BytesN::from_array(env, &sig.to_bytes())
    }

    fn setup_registry(env: &Env) -> (CompositionRegistryClient<'_>, Address, Address, SigningKey) {
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(env);
        let sk = attestor_keypair();
        let pk = BytesN::from_array(env, sk.verifying_key().as_bytes());

        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(env, "deloitte"),
            &String::from_str(env, "Deloitte"),
            &pk,
            &attestor_directory::LicenseClass::BigFour,
        );

        let reg_id = env.register(CompositionRegistry, ());
        let reg = CompositionRegistryClient::new(env, &reg_id);
        reg.init(&admin, &dir_id);

        let asset = Address::generate(env);
        reg.register_asset(
            &asset,
            &String::from_str(env, "circle"),
            &String::from_str(env, "USD"),
            &AssetClass::Stablecoin,
            &FreshnessClass::AttestedMonthly,
        );

        (reg, admin, asset, sk)
    }

    fn composition_all_cash(env: &Env) -> Map<u32, u32> {
        let mut m = Map::new(env);
        m.set(0u32, 10_000u32); // 100% InsuredBankCash
        m
    }

    fn composition_mixed(env: &Env) -> Map<u32, u32> {
        let mut m = Map::new(env);
        m.set(0u32, 2_500u32); // InsuredBankCash 25%
        m.set(2u32, 5_000u32); // TBillShort      50%
        m.set(4u32, 2_500u32); // MMFGovt         25%
        m
    }

    #[test]
    fn test_publish_and_query_tier_bps() {
        let env = Env::default();
        let (reg, _, asset, sk) = setup_registry(&env);
        let rhash = hash(&env, 1);
        let sig = sign_hash(&env, &sk, &rhash);

        let snap = reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_mixed(&env),
            &1_000_000_000_00u128, // $1B
            &metrics(1_500, 0),
            &String::from_str(&env, "bafybeicid123"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sig,
            &hash(&env, 2),
        );

        assert!(snap.is_attested);
        assert_eq!(snap.taxonomy_version, 3);
        assert_eq!(reg.taxonomy_version(), 3);
        assert_eq!(reg.max_custodian_bps(&asset), 1_500);
        assert_eq!(reg.bridge_exposure_bps(&asset), 0);
        assert_eq!(reg.tier_share_bps(&asset, &Tier::Zero), 2_500);
        assert_eq!(reg.tier_share_bps(&asset, &Tier::One), 5_000);
        assert_eq!(reg.tier_share_bps(&asset, &Tier::Two), 2_500);
        assert_eq!(reg.tier_share_bps(&asset, &Tier::Three), 0);
        assert_eq!(
            reg.freshness_class(&asset),
            FreshnessClass::AttestedMonthly
        );
    }

    #[test]
    fn test_permissionless_attested_publish_without_admin_auth() {
        let env = Env::default();
        let (reg, _, asset, sk) = setup_registry(&env);

        // Clear mocked auths — an attested snapshot with a valid Ed25519
        // signature should succeed without admin auth.
        env.set_auths(&[]);
        let rhash = hash(&env, 9);
        let sig = sign_hash(&env, &sk, &rhash);

        let snap = reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 60),
            &composition_all_cash(&env),
            &500_000_000_00u128,
            &metrics(2_000, 0),
            &String::from_str(&env, "bafybeicid_perm"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sig,
            &hash(&env, 2),
        );
        assert!(snap.is_attested);
    }

    #[test]
    #[should_panic]
    fn test_forged_attestor_signature_rejected() {
        let env = Env::default();
        let (reg, _, asset, _sk) = setup_registry(&env);
        let wrong_sk = SigningKey::from_bytes(&[99u8; 32]);
        let rhash = hash(&env, 11);
        let bad_sig = sign_hash(&env, &wrong_sk, &rhash);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 60),
            &composition_all_cash(&env),
            &500_000_000_00u128,
            &metrics(2_000, 0),
            &String::from_str(&env, "bafybeicid_bad"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &bad_sig,
            &hash(&env, 2),
        );
    }

    #[test]
    #[should_panic(expected = "as_of must be newer than latest snapshot")]
    fn test_replay_older_as_of_rejected() {
        let env = Env::default();
        let (reg, _, asset, sk) = setup_registry(&env);
        let t1 = env.ledger().timestamp() - 100;
        let r1 = hash(&env, 1);
        reg.publish_snapshot(
            &asset,
            &t1,
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid1"),
            &r1,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &sk, &r1),
            &hash(&env, 2),
        );

        let r2 = hash(&env, 2);
        reg.publish_snapshot(
            &asset,
            &t1, // same timestamp -> replay rejected
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid2"),
            &r2,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &sk, &r2),
            &hash(&env, 3),
        );
    }

    #[test]
    fn test_taxonomy_v2_categories_and_anchor_metadata() {
        let env = Env::default();
        let (reg, _, _, _) = setup_registry(&env);
        let brl_anchor = Address::generate(&env);
        let cfg = reg.register_asset(
            &brl_anchor,
            &String::from_str(&env, "brla-anchor"),
            &String::from_str(&env, "BRL"),
            &AssetClass::RegionalAnchor,
            &FreshnessClass::Daily,
        );
        assert_eq!(cfg.currency, String::from_str(&env, "BRL"));
        assert_eq!(cfg.asset_class, AssetClass::RegionalAnchor);

        let mut comp = Map::new(&env);
        comp.set(12u32, 3_000u32); // CentralBankDeposit -> Tier 0
        comp.set(11u32, 5_000u32); // SovereignBillShort -> Tier 1
        comp.set(13u32, 2_000u32); // UninsuredBankCash  -> Tier 2

        reg.publish_snapshot(
            &brl_anchor,
            &(env.ledger().timestamp() - 60),
            &comp,
            &50_000_000_00u128,
            &metrics(3_500, 0),
            &String::from_str(&env, "bafybeibrl"),
            &hash(&env, 5),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 6),
        );

        assert_eq!(reg.tier_share_bps(&brl_anchor, &Tier::Zero), 3_000);
        assert_eq!(reg.tier_share_bps(&brl_anchor, &Tier::One), 5_000);
        assert_eq!(reg.tier_share_bps(&brl_anchor, &Tier::Two), 2_000);
        assert_eq!(reg.max_custodian_bps(&brl_anchor), 3_500);
    }

    #[test]
    fn test_unattested_snapshot_accepted_with_flag() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);

        let snap = reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &500_000_000_00u128,
            &metrics(2_000, 0),
            &String::from_str(&env, "bafybeicid999"),
            &hash(&env, 3),
            &String::from_str(&env, ""), // issuer-only
            &zero_sig(&env),
            &hash(&env, 4),
        );
        assert!(!snap.is_attested);
    }

    #[test]
    #[should_panic(expected = "must sum to exactly 10000 bps")]
    fn test_bps_invariant_enforced() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);

        let mut bad = Map::new(&env);
        bad.set(0u32, 9_000u32); // only 90%
        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &bad,
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "bafycid"),
            &hash(&env, 5),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 6),
        );
    }

    #[test]
    #[should_panic(expected = "not an active registered attestor")]
    fn test_revoked_attestor_rejected() {
        let env = Env::default();
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(&env);
        let sk = attestor_keypair();
        let pk = BytesN::from_array(&env, sk.verifying_key().as_bytes());

        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(&env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(&env, "firm-x"),
            &String::from_str(&env, "X"),
            &pk,
            &attestor_directory::LicenseClass::CPA,
        );
        dir.revoke_attestor(&String::from_str(&env, "firm-x"));

        let reg_id = env.register(CompositionRegistry, ());
        let reg = CompositionRegistryClient::new(&env, &reg_id);
        reg.init(&admin, &dir_id);
        let asset = Address::generate(&env);
        reg.register_asset(
            &asset,
            &String::from_str(&env, "issuer"),
            &String::from_str(&env, "USD"),
            &AssetClass::Stablecoin,
            &FreshnessClass::AttestedMonthly,
        );

        let rhash = hash(&env, 7);
        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid"),
            &rhash,
            &String::from_str(&env, "firm-x"),
            &sign_hash(&env, &sk, &rhash),
            &hash(&env, 8),
        );
    }

    #[test]
    fn test_history_capped_at_max() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);

        for i in 0..(MAX_HISTORY + 2) {
            reg.publish_snapshot(
                &asset,
                &(env.ledger().timestamp() - 1000 + i as u64),
                &composition_all_cash(&env),
                &100_000_000u128,
                &metrics(1_000, 0),
                &String::from_str(&env, "cid"),
                &hash(&env, ((i % 254) + 1) as u8),
                &String::from_str(&env, ""),
                &zero_sig(&env),
                &hash(&env, 1),
            );
        }
        let history = reg.snapshot_history(&asset);
        assert!(history.len() <= MAX_HISTORY);
    }

    #[test]
    #[should_panic(expected = "unknown category ordinal")]
    fn test_unknown_category_ordinal_rejected() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);

        let mut bad = Map::new(&env);
        bad.set(99u32, 10_000u32);
        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &bad,
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "bafycid"),
            &hash(&env, 1),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 2),
        );
    }

    #[test]
    #[should_panic(expected = "report_hash must be non-zero")]
    fn test_zero_report_hash_rejected() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "bafycid"),
            &hash(&env, 0),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 2),
        );
    }

    #[test]
    #[should_panic(expected = "report_cid must not be empty")]
    fn test_empty_report_cid_rejected() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, ""),
            &hash(&env, 1),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 2),
        );
    }

    #[test]
    fn test_issuer_class_attestor_sets_is_attested_false() {
        let env = Env::default();
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(&env);
        let sk = attestor_keypair();
        let pk = BytesN::from_array(&env, sk.verifying_key().as_bytes());

        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(&env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(&env, "circle-self"),
            &String::from_str(&env, "Circle Self"),
            &pk,
            &attestor_directory::LicenseClass::Issuer,
        );

        let reg_id = env.register(CompositionRegistry, ());
        let reg = CompositionRegistryClient::new(&env, &reg_id);
        reg.init(&admin, &dir_id);
        let asset = Address::generate(&env);
        reg.register_asset(
            &asset,
            &String::from_str(&env, "circle"),
            &String::from_str(&env, "USD"),
            &AssetClass::Stablecoin,
            &FreshnessClass::AttestedMonthly,
        );

        let rhash = hash(&env, 1);
        let snap = reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 60),
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "bafycid"),
            &rhash,
            &String::from_str(&env, "circle-self"),
            &sign_hash(&env, &sk, &rhash),
            &hash(&env, 2),
        );
        assert!(!snap.is_attested);
    }

    #[test]
    #[should_panic(expected = "asset already registered")]
    fn test_duplicate_asset_registration_rejected() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);
        reg.register_asset(
            &asset,
            &String::from_str(&env, "circle"),
            &String::from_str(&env, "USD"),
            &AssetClass::Stablecoin,
            &FreshnessClass::Daily,
        );
    }

    #[test]
    #[should_panic(expected = "asset is not active")]
    fn test_deactivated_asset_rejects_publish() {
        let env = Env::default();
        let (reg, _, asset, _) = setup_registry(&env);
        reg.set_asset_active(&asset, &false);
        assert!(!reg.get_asset_config(&asset).active);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 60),
            &composition_all_cash(&env),
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "bafycid"),
            &hash(&env, 1),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 2),
        );
    }

    #[test]
    fn test_daily_freshness_window_measured_from_as_of() {
        let env = Env::default();
        let (reg, _, _, sk) = setup_registry(&env);
        let daily_asset = Address::generate(&env);
        reg.register_asset(
            &daily_asset,
            &String::from_str(&env, "paxos"),
            &String::from_str(&env, "USD"),
            &AssetClass::Stablecoin,
            &FreshnessClass::Daily,
        );
        assert_eq!(reg.freshness_class(&daily_asset), FreshnessClass::None);

        // Published now, but report `as_of` was 25 hours ago -> still Daily (<= 26h)
        let rhash = hash(&env, 1);
        reg.publish_snapshot(
            &daily_asset,
            &(env.ledger().timestamp() - 25 * 3600),
            &composition_mixed(&env),
            &100_000_000u128,
            &metrics(1_500, 0),
            &String::from_str(&env, "bafycid"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &sk, &rhash),
            &hash(&env, 2),
        );
        assert_eq!(reg.freshness_class(&daily_asset), FreshnessClass::Daily);
        assert_eq!(reg.category_share_bps(&daily_asset, &2), 5_000);
        assert_eq!(reg.category_share_bps(&daily_asset, &9), 0);

        // Advance 2 hours -> 27h since `as_of` -> Lapsed
        env.ledger().with_mut(|l| l.timestamp += 2 * 3600);
        assert_eq!(reg.freshness_class(&daily_asset), FreshnessClass::Lapsed);
    }

    #[test]
    fn test_taxonomy_v3_synthetic_and_bridged_dollars() {
        let env = Env::default();
        let (reg, _, _, _) = setup_registry(&env);

        let usde = Address::generate(&env);
        let cfg_usde = reg.register_asset(
            &usde,
            &String::from_str(&env, "ethena"),
            &String::from_str(&env, "USD"),
            &AssetClass::SyntheticDollar,
            &FreshnessClass::Daily,
        );
        assert_eq!(cfg_usde.asset_class, AssetClass::SyntheticDollar);

        let mut comp = Map::new(&env);
        comp.set(14u32, 7_500u32); // PerpHedgedCollateral -> Tier 2
        comp.set(15u32, 1_500u32); // ExchangeCustody -> Tier 3
        comp.set(16u32, 1_000u32); // EquityETF -> Tier 2
        reg.publish_snapshot(
            &usde,
            &(env.ledger().timestamp() - 60),
            &comp,
            &3_000_000_000_00u128,
            &metrics(2_000, 10_000), // 100% bridged
            &String::from_str(&env, "bafybeiusde"),
            &hash(&env, 21),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 22),
        );
        assert_eq!(reg.tier_share_bps(&usde, &Tier::Two), 8_500);
        assert_eq!(reg.tier_share_bps(&usde, &Tier::Three), 1_500);
        assert_eq!(reg.bridge_exposure_bps(&usde), 10_000);
    }
}
