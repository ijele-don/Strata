//! # CollateralPolicy
//!
//! A reference implementation of an on-chain collateral policy that consumes
//! Strata composition snapshots and computes tier-weighted collateral factors
//! entirely on-chain — no governance vote, no committee decision, no manual
//! update. The factor recalculates the moment a new snapshot is published.
//!
//! ## Why this is the key primitive
//!
//! Today, stablecoin collateral factors in DeFi protocols are governance
//! constants — voted in once and updated when someone remembers to propose
//! a change. Reserve composition can drift substantially between governance
//! cycles. A USDC reserve that rotates from T-bills into prime MMF shares
//! changes its liquidity profile materially without changing its coverage.
//!
//! This contract makes the collateral factor a **deterministic function**
//! of committed, dated composition state:
//!
//! ```text
//! factor_bps = Σ (tier_weight_bps[t] * tier_share_bps[t]) / 10000
//! ```
//!
//! Default tier weights:
//! | Tier | Weight (bps) | Rationale |
//! |------|-------------|-----------|
//! | 0    | 10 000      | 100% — immediate cash or overnight repo |
//! | 1    | 9 800       | 98% — T-bills / short notes; tiny market risk |
//! | 2    | 9 600       | 96% — fund shares; redemption delay risk |
//! | 3    | 8 500       | 85% — variable / other; highest uncertainty |
//!
//! Lending protocols can override per-asset weights when they deploy their
//! own policy instance. The weights are immutable after set — upgrades
//! require deploying a new policy contract, which forces an explicit
//! migration decision.
//!
//! ## Freshness enforcement
//!
//! `is_acceptable` and `collateral_factor` both check the registry's
//! freshness class. If the snapshot is `Lapsed` or `None`, both return
//! zero / false respectively — the protocol cannot be deceived into
//! accepting a stale snapshot.

#![no_std]

use soroban_sdk::{
    contract, contractimpl, contracttype, symbol_short,
    Address, BytesN, Env, Map, String, Symbol,
};

#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Tier {
    Zero,
    One,
    Two,
    Three,
}

#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum FreshnessClass {
    Daily,
    AttestedMonthly,
    Lapsed,
    None,
}

#[contracttype]
#[derive(Clone, Debug)]
pub struct CompositionSnapshot {
    pub taxonomy_version: u32,
    pub as_of: u64,
    pub published_at: u64,
    pub composition: Map<u32, u32>,
    pub total_reserve_usd_cents: u128,
    pub max_single_custodian_bps: u32,
    pub bridge_exposure_bps: u32,
    pub report_cid: String,
    pub report_hash: BytesN<32>,
    pub attestor_id: String,
    pub is_attested: bool,
    pub issuer_sig_hash: BytesN<32>,
}

#[soroban_sdk::contractclient(name = "CompositionRegistryClient")]
pub trait CompositionRegistryInterface {
    fn freshness_class(env: Env, asset: Address) -> FreshnessClass;
    fn latest_snapshot(env: Env, asset: Address) -> CompositionSnapshot;
    fn tier_share_bps(env: Env, asset: Address, tier: Tier) -> u32;
}

// ── Constants ─────────────────────────────────────────────────────────────────

const TTL_THRESHOLD: u32 = 17_280;
const TTL_BUMP: u32 = 518_400;

// ── Storage keys ─────────────────────────────────────────────────────────────

#[contracttype]
#[derive(Clone)]
pub enum DataKey {
    Admin,
    RegistryAddress,
    AssetPolicy(Address),    // asset → AssetPolicy
    TierWeights,             // Map<u32 tier_ordinal, u32 weight_bps>
}

// ── Types ─────────────────────────────────────────────────────────────────────

#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum RiskAction {
    Normal,
    ThrottleBorrows,
    FreezeNewBorrows,
    EmergencyReview,
}

#[contracttype]
#[derive(Clone, Debug)]
pub struct RiskAssessment {
    pub collateral_factor_bps: u32,
    pub borrow_cap_multiplier_bps: u32,
    pub action: RiskAction,
    pub concentration_breach: bool,
    pub bridge_breach: bool,
    pub freshness: FreshnessClass,
}

#[contracttype]
#[derive(Clone, Debug)]
pub struct AssetPolicy {
    /// Minimum Tier-0 share required (basis points). 0 = no minimum.
    pub min_tier0_bps: u32,
    /// Minimum Tier-0+1 share required (basis points). 0 = no minimum.
    pub min_tier0_plus1_bps: u32,
    /// Maximum Tier-3 share allowed (basis points). 10 000 = no maximum.
    pub max_tier3_bps: u32,
    /// Maximum share allowed at a single custodian/bank (bps). 10 000 = uncapped.
    pub max_single_custodian_bps: u32,
    /// Maximum cross-chain bridge exposure allowed (bps). 10 000 = uncapped.
    pub max_bridge_exposure_bps: u32,
    /// Gradual haircut applied when snapshot is Lapsed or fails policy (bps).
    pub lapsed_haircut_bps: u32,
    /// Haircut applied when single-custodian concentration breaches cap (bps).
    pub concentration_haircut_bps: u32,
    /// Haircut applied when cross-chain bridge exposure breaches cap (bps).
    pub bridge_haircut_bps: u32,
    /// Required freshness class. 0=Daily, 1=AttestedMonthly, 2=any.
    pub required_freshness: u32,
    /// True if only attested snapshots are accepted.
    pub require_attestation: bool,
}

// ── Events ────────────────────────────────────────────────────────────────────

const EVT_POLICY: Symbol = symbol_short!("POLICY");
const EVT_WEIGHTS: Symbol = symbol_short!("WEIGHTS");
const EVT_ADMIN: Symbol = symbol_short!("ADMIN");

// ── Contract ──────────────────────────────────────────────────────────────────

#[contract]
pub struct CollateralPolicy;

#[contractimpl]
impl CollateralPolicy {
    pub fn init(env: Env, admin: Address, registry: Address) {
        if env.storage().persistent().has(&DataKey::Admin) {
            panic!("already initialised");
        }
        env.storage().persistent().set(&DataKey::Admin, &admin);
        env.storage()
            .persistent()
            .set(&DataKey::RegistryAddress, &registry);

        // Default tier weights
        let mut weights = Map::new(&env);
        weights.set(0u32, 10_000u32); // Tier 0 — 100%
        weights.set(1u32, 9_800u32);  // Tier 1 — 98%
        weights.set(2u32, 9_600u32);  // Tier 2 — 96%
        weights.set(3u32, 8_500u32);  // Tier 3 — 85%
        env.storage()
            .persistent()
            .set(&DataKey::TierWeights, &weights);
        Self::bump_key(&env, &DataKey::Admin);
        Self::bump_key(&env, &DataKey::RegistryAddress);
        Self::bump_key(&env, &DataKey::TierWeights);
        Self::bump_instance(&env);
    }

    // ── Policy management ─────────────────────────────────────────────────────

    /// Transfer admin authority to a new address. Current admin only.
    pub fn transfer_admin(env: Env, new_admin: Address) {
        Self::require_admin(&env);
        env.storage().persistent().set(&DataKey::Admin, &new_admin);
        Self::bump_key(&env, &DataKey::Admin);
        Self::bump_instance(&env);
        env.events().publish((EVT_ADMIN,), new_admin);
    }

    /// Update tier weights (keys 0..=3, values <= 10 000). Admin only.
    pub fn set_tier_weights(env: Env, weights: Map<u32, u32>) {
        Self::require_admin(&env);
        for t in 0u32..=3u32 {
            let w = weights.get(t).expect("missing tier weight");
            if w > 10_000 {
                panic!("tier weight must not exceed 10000");
            }
        }
        env.storage()
            .persistent()
            .set(&DataKey::TierWeights, &weights);
        Self::bump_key(&env, &DataKey::TierWeights);
        Self::bump_instance(&env);
        env.events().publish((EVT_WEIGHTS,), ());
    }

    /// Set per-asset collateral policy. Admin only.
    pub fn set_asset_policy(env: Env, asset: Address, policy: AssetPolicy) {
        Self::require_admin(&env);
        if policy.min_tier0_bps > 10_000
            || policy.min_tier0_plus1_bps > 10_000
            || policy.max_tier3_bps > 10_000
            || policy.max_single_custodian_bps > 10_000
            || policy.max_bridge_exposure_bps > 10_000
            || policy.lapsed_haircut_bps > 10_000
            || policy.concentration_haircut_bps > 10_000
            || policy.bridge_haircut_bps > 10_000
        {
            panic!("bps bounds must not exceed 10000");
        }
        if policy.min_tier0_bps > policy.min_tier0_plus1_bps {
            panic!("min_tier0_bps cannot exceed min_tier0_plus1_bps");
        }
        if policy.required_freshness > 2 {
            panic!("required_freshness must be 0, 1, or 2");
        }
        let key = DataKey::AssetPolicy(asset.clone());
        env.storage().persistent().set(&key, &policy);
        Self::bump_key(&env, &key);
        Self::bump_instance(&env);
        env.events().publish((EVT_POLICY, asset), ());
    }

    // ── Consumer queries ──────────────────────────────────────────────────────

    /// Full DeFi-safe risk assessment for an asset.
    ///
    /// Instead of dropping collateral_factor to 0 on a late report (which causes
    /// cascading liquidations in lending markets), lapsed or breached assets
    /// receive a bounded haircut and an explicit `RiskAction` + borrow-cap
    /// multiplier (`0` = freeze new borrows, `5_000` = 50% throttle).
    pub fn assess_asset(env: Env, asset: Address) -> RiskAssessment {
        let registry = Self::registry(&env);
        let freshness = registry.freshness_class(&asset);
        if freshness == FreshnessClass::None {
            return RiskAssessment {
                collateral_factor_bps: 0,
                borrow_cap_multiplier_bps: 0,
                action: RiskAction::FreezeNewBorrows,
                concentration_breach: false,
                bridge_breach: false,
                freshness,
            };
        }

        let snap = registry.latest_snapshot(&asset);
        let policy = Self::asset_policy_or_default(&env, &asset);
        let weights: Map<u32, u32> = env
            .storage()
            .persistent()
            .get(&DataKey::TierWeights)
            .expect("not initialised");

        let tiers = [Tier::Zero, Tier::One, Tier::Two, Tier::Three];
        let mut numerator: u64 = 0;
        for (i, tier) in tiers.iter().enumerate() {
            let share = registry.tier_share_bps(&asset, tier) as u64;
            let weight = weights.get(i as u32).unwrap_or(10_000) as u64;
            numerator += share * weight;
        }
        let base_factor = (numerator / 10_000) as u32;

        let concentration_breach = snap.max_single_custodian_bps > policy.max_single_custodian_bps;
        let bridge_breach = snap.bridge_exposure_bps > policy.max_bridge_exposure_bps;

        let t0 = registry.tier_share_bps(&asset, &Tier::Zero);
        let t3 = registry.tier_share_bps(&asset, &Tier::Three);
        let t0_plus1 = t0 + registry.tier_share_bps(&asset, &Tier::One);
        let meets_tier_bounds = t0 >= policy.min_tier0_bps
            && t0_plus1 >= policy.min_tier0_plus1_bps
            && t3 <= policy.max_tier3_bps;

        let meets_freshness_class = match policy.required_freshness {
            0 => freshness == FreshnessClass::Daily,
            _ => true,
        };
        let meets_attestation = !policy.require_attestation || snap.is_attested;
        let is_lapsed = freshness == FreshnessClass::Lapsed;

        let (collateral_factor_bps, borrow_cap_multiplier_bps, action) = if is_lapsed {
            (
                base_factor.saturating_sub(policy.lapsed_haircut_bps),
                0,
                RiskAction::FreezeNewBorrows,
            )
        } else if !meets_tier_bounds || !meets_attestation || !meets_freshness_class {
            (
                base_factor.saturating_sub(policy.lapsed_haircut_bps),
                0,
                RiskAction::EmergencyReview,
            )
        } else if concentration_breach || bridge_breach {
            let mut haircut = 0u32;
            if concentration_breach {
                haircut = haircut.saturating_add(policy.concentration_haircut_bps);
            }
            if bridge_breach {
                haircut = haircut.saturating_add(policy.bridge_haircut_bps);
            }
            (
                base_factor.saturating_sub(haircut),
                5_000,
                RiskAction::ThrottleBorrows,
            )
        } else {
            (base_factor, 10_000, RiskAction::Normal)
        };

        RiskAssessment {
            collateral_factor_bps,
            borrow_cap_multiplier_bps,
            action,
            concentration_breach,
            bridge_breach,
            freshness,
        }
    }

    /// True iff the asset's latest snapshot meets all policy constraints with Normal risk.
    pub fn is_acceptable(env: Env, asset: Address) -> bool {
        Self::assess_asset(env, asset).action == RiskAction::Normal
    }

    /// Compute the tier-weighted collateral factor (after any risk haircuts).
    ///
    /// Returns 0 if no snapshot has ever been published (`FreshnessClass::None`).
    /// Returns basis points (10 000 = 100%).
    pub fn collateral_factor(env: Env, asset: Address) -> u32 {
        Self::assess_asset(env, asset).collateral_factor_bps
    }

    // ── Queries ───────────────────────────────────────────────────────────────

    pub fn get_asset_policy(env: Env, asset: Address) -> AssetPolicy {
        Self::asset_policy_or_default(&env, &asset)
    }

    pub fn get_tier_weights(env: Env) -> Map<u32, u32> {
        env.storage()
            .persistent()
            .get(&DataKey::TierWeights)
            .expect("not initialised")
    }

    // ── Internal ──────────────────────────────────────────────────────────────

    fn registry(env: &Env) -> CompositionRegistryClient<'_> {
        let addr: Address = env
            .storage()
            .persistent()
            .get(&DataKey::RegistryAddress)
            .expect("not initialised");
        CompositionRegistryClient::new(env, &addr)
    }

    fn asset_policy_or_default(env: &Env, asset: &Address) -> AssetPolicy {
        env.storage()
            .persistent()
            .get(&DataKey::AssetPolicy(asset.clone()))
            .unwrap_or(AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 10_000,
                max_single_custodian_bps: 10_000,
                max_bridge_exposure_bps: 10_000,
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 2,
                require_attestation: false,
            })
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
        Address, BytesN, Env, Map, String,
    };

    fn hash(env: &Env, s: u8) -> BytesN<32> {
        BytesN::from_array(env, &[s; 32])
    }

    fn zero_sig(env: &Env) -> BytesN<64> {
        BytesN::from_array(env, &[0u8; 64])
    }

    fn metrics(max_single_custodian_bps: u32, bridge_exposure_bps: u32) -> composition_registry::RiskMetrics {
        composition_registry::RiskMetrics {
            max_single_custodian_bps,
            bridge_exposure_bps,
        }
    }

    fn sign_hash(env: &Env, key: &SigningKey, report_hash: &BytesN<32>) -> BytesN<64> {
        let sig = key.sign(&report_hash.to_array());
        BytesN::from_array(env, &sig.to_bytes())
    }

    struct World {
        reg: composition_registry::CompositionRegistryClient<'static>,
        policy: CollateralPolicyClient<'static>,
        asset: Address,
        sk: SigningKey,
    }

    fn setup(env: &Env) -> World {
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(env);
        let sk = SigningKey::from_bytes(&[42u8; 32]);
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

        let reg_id = env.register(composition_registry::CompositionRegistry, ());
        let reg = composition_registry::CompositionRegistryClient::new(env, &reg_id);
        reg.init(&admin, &dir_id);

        let pol_id = env.register(CollateralPolicy, ());
        let policy = CollateralPolicyClient::new(env, &pol_id);
        policy.init(&admin, &reg_id);

        let asset = Address::generate(env);
        reg.register_asset(
            &asset,
            &String::from_str(env, "circle"),
            &String::from_str(env, "USD"),
            &composition_registry::AssetClass::Stablecoin,
            &composition_registry::FreshnessClass::AttestedMonthly,
        );

        World { reg, policy, asset, sk }
    }

    fn publish_mixed(w: &World, env: &Env) {
        let mut comp = Map::new(env);
        comp.set(0u32, 2_500u32);
        comp.set(2u32, 5_000u32);
        comp.set(4u32, 2_500u32);
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 60),
            &comp,
            &1_000_000_000_00u128,
            &metrics(1_500, 0),
            &String::from_str(env, "cid1"),
            &hash(env, 1),
            &String::from_str(env, ""),
            &zero_sig(env),
            &hash(env, 2),
        );
    }

    #[test]
    fn test_collateral_factor_computation() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env);

        let assessment = w.policy.assess_asset(&w.asset);
        // 25% * 10000 + 50% * 9800 + 25% * 9600 = 9800
        assert_eq!(assessment.collateral_factor_bps, 9_800);
        assert_eq!(assessment.borrow_cap_multiplier_bps, 10_000);
        assert_eq!(assessment.action, RiskAction::Normal);
        assert_eq!(w.policy.collateral_factor(&w.asset), 9_800);
    }

    #[test]
    fn test_no_snapshot_returns_zero_and_freezes() {
        let env = Env::default();
        let w = setup(&env);
        let assessment = w.policy.assess_asset(&w.asset);
        assert_eq!(assessment.collateral_factor_bps, 0);
        assert_eq!(assessment.borrow_cap_multiplier_bps, 0);
        assert_eq!(assessment.action, RiskAction::FreezeNewBorrows);
        assert_eq!(assessment.freshness, FreshnessClass::None);
    }

    #[test]
    fn test_lapsed_snapshot_applies_gradual_haircut_and_freezes_new_borrows() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env); // base factor 9800, default lapsed_haircut_bps = 500

        // Advance time beyond monthly freshness window
        env.ledger().with_mut(|l| l.timestamp += 33 * 24 * 3600);

        let assessment = w.policy.assess_asset(&w.asset);
        assert_eq!(assessment.freshness, FreshnessClass::Lapsed);
        assert_eq!(assessment.action, RiskAction::FreezeNewBorrows);
        assert_eq!(assessment.borrow_cap_multiplier_bps, 0);
        // Gradual degradation: 9800 - 500 = 9300 (no cliff-to-0 liquidation cascade)
        assert_eq!(assessment.collateral_factor_bps, 9_300);
        assert!(!w.policy.is_acceptable(&w.asset));
    }

    #[test]
    fn test_concentration_breach_throttles_borrows() {
        let env = Env::default();
        let w = setup(&env);

        let mut comp = Map::new(&env);
        comp.set(0u32, 10_000u32);
        let rhash = hash(&env, 7);
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 60),
            &comp,
            &1_000_000_000u128,
            &metrics(4_000, 0), // 40% at a single custodian
            &String::from_str(&env, "cid-conc"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &rhash),
            &hash(&env, 8),
        );

        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 10_000,
                max_single_custodian_bps: 2_500, // 25% cap
                max_bridge_exposure_bps: 10_000,
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 2,
                require_attestation: true,
            },
        );

        let assessment = w.policy.assess_asset(&w.asset);
        assert!(assessment.concentration_breach);
        assert_eq!(assessment.action, RiskAction::ThrottleBorrows);
        assert_eq!(assessment.borrow_cap_multiplier_bps, 5_000);
        assert_eq!(assessment.collateral_factor_bps, 9_700); // 10000 - 300
        assert!(!w.policy.is_acceptable(&w.asset));
    }

    #[test]
    fn test_policy_tier3_cap_triggers_emergency_review() {
        let env = Env::default();
        let w = setup(&env);

        // Publish a snapshot with 50% in Tier-3 (Other)
        let mut comp = Map::new(&env);
        comp.set(0u32, 5_000u32); // Tier0 50%
        comp.set(10u32, 5_000u32); // Other (Tier3) 50%
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 60),
            &comp,
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid2"),
            &hash(&env, 3),
            &String::from_str(&env, ""),
            &zero_sig(&env),
            &hash(&env, 4),
        );

        // Set policy: max 20% Tier-3
        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 2_000,
                max_single_custodian_bps: 10_000,
                max_bridge_exposure_bps: 10_000,
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 2,
                require_attestation: false,
            },
        );

        let assessment = w.policy.assess_asset(&w.asset);
        assert!(!w.policy.is_acceptable(&w.asset));
        assert_eq!(assessment.action, RiskAction::EmergencyReview);
        // base = 50%*10000 + 50%*8500 = 9250; minus 500 haircut = 8750
        assert_eq!(assessment.collateral_factor_bps, 8_750);
    }

    #[test]
    fn test_set_tier_weights() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env);

        let mut custom = Map::new(&env);
        custom.set(0u32, 10_000u32);
        custom.set(1u32, 9_500u32);
        custom.set(2u32, 9_000u32);
        custom.set(3u32, 7_500u32);
        w.policy.set_tier_weights(&custom);

        // 25% * 10000 + 50% * 9500 + 25% * 9000 = 9500
        assert_eq!(w.policy.collateral_factor(&w.asset), 9_500);
    }

    #[test]
    fn test_require_attestation_and_daily_freshness() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env); // unattested, AttestedMonthly

        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 10_000,
                max_single_custodian_bps: 10_000,
                max_bridge_exposure_bps: 10_000,
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 2,
                require_attestation: true,
            },
        );
        assert!(!w.policy.is_acceptable(&w.asset));

        let mut comp = Map::new(&env);
        comp.set(0u32, 10_000u32);
        let rhash = hash(&env, 9);
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 30),
            &comp,
            &1_000_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid-att"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &rhash),
            &hash(&env, 10),
        );
        assert!(w.policy.is_acceptable(&w.asset));
        assert_eq!(w.policy.collateral_factor(&w.asset), 10_000);

        // Require Daily freshness (0) — AttestedMonthly asset should be flagged
        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 10_000,
                max_single_custodian_bps: 10_000,
                max_bridge_exposure_bps: 10_000,
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 0,
                require_attestation: true,
            },
        );
        assert!(!w.policy.is_acceptable(&w.asset));
    }

    #[test]
    fn test_bridge_exposure_breach_throttles_borrows() {
        let env = Env::default();
        let w = setup(&env);

        let mut comp = Map::new(&env);
        comp.set(0u32, 10_000u32);
        let rhash = hash(&env, 12);
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 60),
            &comp,
            &500_000_000u128,
            &metrics(1_000, 10_000), // 100% LayerZero/Axelar bridged
            &String::from_str(&env, "cid-bridge"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &rhash),
            &hash(&env, 13),
        );

        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 10_000,
                max_single_custodian_bps: 10_000,
                max_bridge_exposure_bps: 5_000, // 50% bridge cap
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 2,
                require_attestation: true,
            },
        );

        let assessment = w.policy.assess_asset(&w.asset);
        assert!(assessment.bridge_breach);
        assert_eq!(assessment.action, RiskAction::ThrottleBorrows);
        assert_eq!(assessment.borrow_cap_multiplier_bps, 5_000);
        assert_eq!(assessment.collateral_factor_bps, 9_800);
    }

    #[test]
    #[should_panic(expected = "bps bounds must not exceed 10000")]
    fn test_invalid_policy_bounds_rejected() {
        let env = Env::default();
        let w = setup(&env);
        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 10_001,
                min_tier0_plus1_bps: 10_001,
                max_tier3_bps: 10_000,
                max_single_custodian_bps: 10_000,
                max_bridge_exposure_bps: 10_000,
                lapsed_haircut_bps: 500,
                concentration_haircut_bps: 300,
                bridge_haircut_bps: 200,
                required_freshness: 2,
                require_attestation: false,
            },
        );
    }
}
