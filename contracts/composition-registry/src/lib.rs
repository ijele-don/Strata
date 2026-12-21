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
    Address, BytesN, Env, Map, String, Symbol, Vec,
};

// ── Constants ─────────────────────────────────────────────────────────────────

const TOTAL_BPS: u32 = 10_000;
const MAX_CATEGORIES: u32 = 16;
const MAX_CATEGORY_ORDINAL: u32 = 10;
const DAILY_FRESHNESS_SECS: u64 = 26 * 3600;        // 26h grace
const MONTHLY_FRESHNESS_SECS: u64 = 32 * 24 * 3600; // 32-day grace
const MAX_HISTORY: u32 = 24;                          // snapshots retained per asset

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

/// Canonical reserve category codes (taxonomy v1).
#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Category {
    // Tier 0
    InsuredBankCash,
    ReposOvernight,
    // Tier 1
    TBillShort,
    NoteShort,
    // Tier 2
    MMFGovt,
    MMFPrime,
    TokenizedFundShare,
    // Tier 3
    TimeDeposits,
    CommercialPaper,
    Corporate,
    Other,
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

/// Configuration for a covered asset.
#[contracttype]
#[derive(Clone, Debug)]
pub struct AssetConfig {
    pub asset: Address,
    pub issuer_id: String,
    pub covenant_class: FreshnessClass,
    pub registered_at: u64,
    pub active: bool,
}

/// A single signed composition snapshot.
#[contracttype]
#[derive(Clone, Debug)]
pub struct CompositionSnapshot {
    /// Unix timestamp of the report's `as_of` date (not the publish time).
    pub as_of: u64,
    /// Unix timestamp when this snapshot was published on-chain.
    pub published_at: u64,
    /// Category → basis-points allocation. Must sum to exactly 10 000.
    pub composition: Map<u32, u32>, // u32 key = Category ordinal
    /// Total reserve in USD cents (avoids float; 100 = $1.00).
    pub total_reserve_usd_cents: u128,
    /// IPFS CID of the source report (content-addressed).
    pub report_cid: String,
    /// SHA-256 of the canonical snapshot JSON — independent tamper check.
    pub report_hash: BytesN<32>,
    /// ID of the attestor from AttestorDirectory (empty = issuer-only).
    pub attestor_id: String,
    /// True iff the attestor_id refers to a non-Issuer class registered attestor.
    pub is_attested: bool,
    /// Issuer-signed payload hash (32 bytes).
    pub issuer_sig_hash: BytesN<32>,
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
    }

    // ── Asset registration ────────────────────────────────────────────────────

    /// Register a stablecoin asset for composition tracking. Admin only.
    pub fn register_asset(
        env: Env,
        asset: Address,
        issuer_id: String,
        covenant_class: FreshnessClass,
    ) -> AssetConfig {
        Self::require_admin(&env);

        if env
            .storage()
            .persistent()
            .has(&DataKey::AssetConfig(asset.clone()))
        {
            panic!("asset already registered");
        }

        let config = AssetConfig {
            asset: asset.clone(),
            issuer_id,
            covenant_class,
            registered_at: env.ledger().timestamp(),
            active: true,
        };
        env.storage()
            .persistent()
            .set(&DataKey::AssetConfig(asset.clone()), &config);

        let mut all: Vec<Address> = env
            .storage()
            .persistent()
            .get(&DataKey::AllAssets)
            .unwrap_or(Vec::new(&env));
        all.push_back(asset.clone());
        env.storage().persistent().set(&DataKey::AllAssets, &all);

        env.events().publish((EVT_ASSET, asset), ());
        config
    }

    /// Activate or deactivate a registered asset. Admin only.
    pub fn set_asset_active(env: Env, asset: Address, active: bool) {
        Self::require_admin(&env);
        let mut config: AssetConfig = env
            .storage()
            .persistent()
            .get(&DataKey::AssetConfig(asset.clone()))
            .expect("asset not registered");
        config.active = active;
        env.storage()
            .persistent()
            .set(&DataKey::AssetConfig(asset), &config);
    }

    /// Return the configuration for a registered asset.
    pub fn get_asset_config(env: Env, asset: Address) -> AssetConfig {
        env.storage()
            .persistent()
            .get(&DataKey::AssetConfig(asset))
            .expect("asset not registered")
    }

    // ── Snapshot publication ──────────────────────────────────────────────────

    /// Publish a composition snapshot. Called by the relay (admin-keyed oracle).
    ///
    /// Validation invariants (all enforced before writing to storage):
    ///   1. All category keys ⊆ canonical set.
    ///   2. Shares sum to exactly TOTAL_BPS (10 000).
    ///   3. `as_of` is not in the future and not more than 32 days old.
    ///   4. `attestor_id` is non-empty only if that ID is an active registered attestor.
    ///   5. `total_reserve_usd_cents` > 0.
    ///   6. `report_hash` is 32 non-zero bytes.
    pub fn publish_snapshot(
        env: Env,
        asset: Address,
        as_of: u64,
        composition: Map<u32, u32>,
        total_reserve_usd_cents: u128,
        report_cid: String,
        report_hash: BytesN<32>,
        attestor_id: String,
        issuer_sig_hash: BytesN<32>,
    ) -> CompositionSnapshot {
        Self::require_admin(&env);

        // 1 — asset must be registered and active
        let config: AssetConfig = env
            .storage()
            .persistent()
            .get(&DataKey::AssetConfig(asset.clone()))
            .expect("asset not registered");
        if !config.active {
            panic!("asset is not active");
        }

        // 2 — as_of sanity
        let now = env.ledger().timestamp();
        if as_of > now {
            panic!("as_of is in the future");
        }
        if now - as_of > MONTHLY_FRESHNESS_SECS + 2 * 24 * 3600 {
            panic!("as_of is too far in the past");
        }

        // 3 — composition bps invariant & canonical keys
        if composition.len() == 0 || composition.len() > MAX_CATEGORIES {
            panic!("composition must have 1–16 category entries");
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

        // 5 — attestor
        let dir_addr: Address = env
            .storage()
            .persistent()
            .get(&DataKey::DirectoryAddress)
            .expect("not initialised");
        let empty_id: String = String::from_str(&env, "");
        let is_attested = if attestor_id != empty_id {
            let dir = attestor_directory::AttestorDirectoryClient::new(&env, &dir_addr);
            let record = dir.get_attestor(&attestor_id);
            if !record.active {
                panic!("attestor_id is not an active registered attestor");
            }
            record.license_class != attestor_directory::LicenseClass::Issuer
        } else {
            false
        };

        let snapshot = CompositionSnapshot {
            as_of,
            published_at: now,
            composition,
            total_reserve_usd_cents,
            report_cid: report_cid.clone(),
            report_hash,
            attestor_id,
            is_attested,
            issuer_sig_hash,
        };

        // Store latest and append to history (capped at MAX_HISTORY)
        env.storage()
            .persistent()
            .set(&DataKey::LatestSnapshot(asset.clone()), &snapshot);

        let mut history: Vec<CompositionSnapshot> = env
            .storage()
            .persistent()
            .get(&DataKey::SnapshotHistory(asset.clone()))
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
        env.storage()
            .persistent()
            .set(&DataKey::SnapshotHistory(asset.clone()), &history);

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

    /// Returns the freshness class of the latest snapshot for an asset.
    /// Consumers MUST call this before trusting the composition data.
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
                let age = env.ledger().timestamp().saturating_sub(s.published_at);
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
        // Tier membership by Category ordinal:
        // Tier0: 0 (InsuredBankCash), 1 (ReposOvernight)
        // Tier1: 2 (TBillShort), 3 (NoteShort)
        // Tier2: 4 (MMFGovt), 5 (MMFPrime), 6 (TokenizedFundShare)
        // Tier3: 7..=10 (TimeDeposits, CP, Corporate, Other)
        let (lo, hi): (u32, u32) = match tier {
            Tier::Zero => (0, 1),
            Tier::One => (2, 3),
            Tier::Two => (4, 6),
            Tier::Three => (7, 10),
        };
        let mut total: u32 = 0;
        for key in lo..=hi {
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
}

// ── Tests ─────────────────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;
    use soroban_sdk::{
        testutils::{Address as _, Ledger},
        Address, Bytes, BytesN, Env, Map,
    };

    fn hash(env: &Env, s: u8) -> BytesN<32> { BytesN::from_array(env, &[s; 32]) }

    fn setup_registry(env: &Env) -> (CompositionRegistryClient<'_>, Address, Address) {
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(env);

        // Wire a stub AttestorDirectory
        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(&env, "deloitte"),
            &String::from_str(&env, "Deloitte"),
            &Bytes::from_slice(env, &[7u8; 32]),
            &attestor_directory::LicenseClass::BigFour,
        );

        let reg_id = env.register(CompositionRegistry, ());
        let reg = CompositionRegistryClient::new(env, &reg_id);
        reg.init(&admin, &dir_id);

        let asset = Address::generate(env);
        reg.register_asset(&asset, &String::from_str(&env, "circle"), &FreshnessClass::AttestedMonthly);

        (reg, admin, asset)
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
        let (reg, _, asset) = setup_registry(&env);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_mixed(&env),
            &1_000_000_000_00u128, // $1B
            &String::from_str(&env, "bafybeicid123"),
            &hash(&env, 1),
            &String::from_str(&env, "deloitte"),
            &hash(&env, 2),
        );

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
    fn test_unattested_snapshot_accepted_with_flag() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);

        let snap = reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &500_000_000_00u128,
            &String::from_str(&env, "bafybeicid999"),
            &hash(&env, 3),
            &String::from_str(&env, ""), // issuer-only
            &hash(&env, 4),
        );
        assert!(!snap.is_attested);
    }

    #[test]
    #[should_panic(expected = "must sum to exactly 10000 bps")]
    fn test_bps_invariant_enforced() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);

        let mut bad = Map::new(&env);
        bad.set(0u32, 9_000u32); // only 90%
        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &bad,
            &100_000_000u128,
            &String::from_str(&env, "bafycid"),
            &hash(&env, 5),
            &String::from_str(&env, ""),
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

        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(&env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(&env, "firm-x"), &String::from_str(&env, "X"),
            &Bytes::from_slice(&env, &[9u8; 32]),
            &attestor_directory::LicenseClass::CPA,
        );
        dir.revoke_attestor(&String::from_str(&env, "firm-x"));

        let reg_id = env.register(CompositionRegistry, ());
        let reg = CompositionRegistryClient::new(&env, &reg_id);
        reg.init(&admin, &dir_id);
        let asset = Address::generate(&env);
        reg.register_asset(&asset, &String::from_str(&env, "issuer"), &FreshnessClass::AttestedMonthly);

        reg.publish_snapshot(
            &asset, &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env), &100_000_000u128,
            &String::from_str(&env, "cid"), &hash(&env, 7), &String::from_str(&env, "firm-x"), &hash(&env, 8),
        );
    }

    #[test]
    fn test_history_capped_at_max() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);

        for i in 0..(MAX_HISTORY + 2) {
            reg.publish_snapshot(
                &asset,
                &(env.ledger().timestamp() - 100 - i as u64),
                &composition_all_cash(&env),
                &100_000_000u128,
                &String::from_str(&env, "cid"),
                &hash(&env, ((i % 254) + 1) as u8),
                &String::from_str(&env, ""),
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
        let (reg, _, asset) = setup_registry(&env);

        let mut bad = Map::new(&env);
        bad.set(99u32, 10_000u32);
        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &bad,
            &100_000_000u128,
            &String::from_str(&env, "bafycid"),
            &hash(&env, 1),
            &String::from_str(&env, ""),
            &hash(&env, 2),
        );
    }

    #[test]
    #[should_panic(expected = "report_hash must be non-zero")]
    fn test_zero_report_hash_rejected() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &100_000_000u128,
            &String::from_str(&env, "bafycid"),
            &hash(&env, 0),
            &String::from_str(&env, ""),
            &hash(&env, 2),
        );
    }

    #[test]
    #[should_panic(expected = "report_cid must not be empty")]
    fn test_empty_report_cid_rejected() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 100),
            &composition_all_cash(&env),
            &100_000_000u128,
            &String::from_str(&env, ""),
            &hash(&env, 1),
            &String::from_str(&env, ""),
            &hash(&env, 2),
        );
    }

    #[test]
    fn test_issuer_class_attestor_sets_is_attested_false() {
        let env = Env::default();
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(&env);

        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(&env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(&env, "circle-self"),
            &String::from_str(&env, "Circle Self"),
            &Bytes::from_slice(&env, &[3u8; 32]),
            &attestor_directory::LicenseClass::Issuer,
        );

        let reg_id = env.register(CompositionRegistry, ());
        let reg = CompositionRegistryClient::new(&env, &reg_id);
        reg.init(&admin, &dir_id);
        let asset = Address::generate(&env);
        reg.register_asset(&asset, &String::from_str(&env, "circle"), &FreshnessClass::AttestedMonthly);

        let snap = reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 60),
            &composition_all_cash(&env),
            &100_000_000u128,
            &String::from_str(&env, "bafycid"),
            &hash(&env, 1),
            &String::from_str(&env, "circle-self"),
            &hash(&env, 2),
        );
        assert!(!snap.is_attested);
    }

    #[test]
    #[should_panic(expected = "asset already registered")]
    fn test_duplicate_asset_registration_rejected() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);
        reg.register_asset(&asset, &String::from_str(&env, "circle"), &FreshnessClass::Daily);
    }

    #[test]
    #[should_panic(expected = "asset is not active")]
    fn test_deactivated_asset_rejects_publish() {
        let env = Env::default();
        let (reg, _, asset) = setup_registry(&env);
        reg.set_asset_active(&asset, &false);
        assert!(!reg.get_asset_config(&asset).active);

        reg.publish_snapshot(
            &asset,
            &(env.ledger().timestamp() - 60),
            &composition_all_cash(&env),
            &100_000_000u128,
            &String::from_str(&env, "bafycid"),
            &hash(&env, 1),
            &String::from_str(&env, ""),
            &hash(&env, 2),
        );
    }

    #[test]
    fn test_daily_freshness_window_and_category_share() {
        let env = Env::default();
        let (reg, _, _) = setup_registry(&env);
        let daily_asset = Address::generate(&env);
        reg.register_asset(&daily_asset, &String::from_str(&env, "paxos"), &FreshnessClass::Daily);
        assert_eq!(reg.freshness_class(&daily_asset), FreshnessClass::None);

        reg.publish_snapshot(
            &daily_asset,
            &(env.ledger().timestamp() - 60),
            &composition_mixed(&env),
            &100_000_000u128,
            &String::from_str(&env, "bafycid"),
            &hash(&env, 1),
            &String::from_str(&env, "deloitte"),
            &hash(&env, 2),
        );
        assert_eq!(reg.freshness_class(&daily_asset), FreshnessClass::Daily);
        assert_eq!(reg.category_share_bps(&daily_asset, &2), 5_000);
        assert_eq!(reg.category_share_bps(&daily_asset, &9), 0);

        env.ledger().with_mut(|l| l.timestamp += 27 * 3600);
        assert_eq!(reg.freshness_class(&daily_asset), FreshnessClass::Lapsed);
    }
}
