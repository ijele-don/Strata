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
    Address, Env, Map, Symbol,
};

use composition_registry::{
    CompositionRegistryClient, FreshnessClass, Tier,
};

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
#[derive(Clone, Debug)]
pub struct AssetPolicy {
    /// Minimum Tier-0 share required (basis points). 0 = no minimum.
    pub min_tier0_bps: u32,
    /// Minimum Tier-0+1 share required (basis points). 0 = no minimum.
    pub min_tier0_plus1_bps: u32,
    /// Maximum Tier-3 share allowed (basis points). 10 000 = no maximum.
    pub max_tier3_bps: u32,
    /// Required freshness class. `None` = any class accepted.
    pub required_freshness: u32, // 0=Daily, 1=AttestedMonthly, 2=any
    /// True if only attested snapshots are accepted.
    pub require_attestation: bool,
}

// ── Events ────────────────────────────────────────────────────────────────────

const EVT_POLICY: Symbol = symbol_short!("POLICY");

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
    }

    // ── Policy management ─────────────────────────────────────────────────────

    /// Set per-asset collateral policy. Admin only.
    pub fn set_asset_policy(env: Env, asset: Address, policy: AssetPolicy) {
        Self::require_admin(&env);
        if policy.min_tier0_bps > 10_000
            || policy.min_tier0_plus1_bps > 10_000
            || policy.max_tier3_bps > 10_000
        {
            panic!("bps bounds must not exceed 10000");
        }
        if policy.min_tier0_bps > policy.min_tier0_plus1_bps {
            panic!("min_tier0_bps cannot exceed min_tier0_plus1_bps");
        }
        if policy.required_freshness > 2 {
            panic!("required_freshness must be 0, 1, or 2");
        }
        env.storage()
            .persistent()
            .set(&DataKey::AssetPolicy(asset.clone()), &policy);
        env.events().publish((EVT_POLICY, asset), ());
    }

    // ── Consumer queries ──────────────────────────────────────────────────────

    /// True iff the asset's latest snapshot meets this policy's constraints.
    pub fn is_acceptable(env: Env, asset: Address) -> bool {
        let registry = Self::registry(&env);

        let freshness = registry.freshness_class(&asset);
        if freshness == FreshnessClass::Lapsed || freshness == FreshnessClass::None {
            return false;
        }

        let snap = registry.latest_snapshot(&asset);

        // Freshness class check
        let policy = Self::asset_policy_or_default(&env, &asset);
        match policy.required_freshness {
            0 => {
                if freshness != FreshnessClass::Daily {
                    return false;
                }
            }
            1 => {} // AttestedMonthly or Daily both acceptable
            _ => {}
        }

        // Attestation requirement
        if policy.require_attestation && !snap.is_attested {
            return false;
        }

        // Tier composition constraints
        let t0 = registry.tier_share_bps(&asset, &Tier::Zero);
        let t3 = registry.tier_share_bps(&asset, &Tier::Three);
        let t0_plus1 = t0 + registry.tier_share_bps(&asset, &Tier::One);

        t0 >= policy.min_tier0_bps
            && t0_plus1 >= policy.min_tier0_plus1_bps
            && t3 <= policy.max_tier3_bps
    }

    /// Compute the tier-weighted collateral factor for an asset.
    ///
    /// Returns 0 if the snapshot is lapsed/none or the asset is unacceptable.
    /// Returns basis points (10 000 = 100%).
    ///
    /// Example: 25% Tier0 + 50% Tier1 + 25% Tier2 =
    ///   (2500 * 10000 + 5000 * 9800 + 2500 * 9600) / 10000
    ///   = 9 800 bps = 98.0% collateral factor
    pub fn collateral_factor(env: Env, asset: Address) -> u32 {
        if !CollateralPolicy::is_acceptable(env.clone(), asset.clone()) {
            return 0;
        }

        let registry = Self::registry(&env);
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
        (numerator / 10_000) as u32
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
}

// ── Tests ─────────────────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;
    use soroban_sdk::{
        testutils::{Address as _, Ledger},
        Address, Bytes, BytesN, Env, Map, String,
    };

    fn hash(env: &Env, s: u8) -> BytesN<32> { BytesN::from_array(env, &[s; 32]) }

    struct World {
        reg: composition_registry::CompositionRegistryClient<'static>,
        policy: CollateralPolicyClient<'static>,
        asset: Address,
    }

    fn setup(env: &Env) -> World {
        env.mock_all_auths();
        env.ledger().with_mut(|l| l.timestamp = 1_700_000_000);
        let admin = Address::generate(env);

        let dir_id = env.register(attestor_directory::AttestorDirectory, ());
        let dir = attestor_directory::AttestorDirectoryClient::new(env, &dir_id);
        dir.init(&admin);
        dir.register_attestor(
            &String::from_str(&env, "deloitte"),
            &String::from_str(&env, "Deloitte"),
            &Bytes::from_slice(env, &[7u8; 32]),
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
            &String::from_str(&env, "circle"),
            &composition_registry::FreshnessClass::AttestedMonthly,
        );

        World { reg, policy, asset }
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
            &String::from_str(&env, "cid1"),
            &hash(env, 1),
            &String::from_str(&env, ""),
            &hash(env, 2),
        );
    }

    #[test]
    fn test_collateral_factor_computation() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env);

        let factor = w.policy.collateral_factor(&w.asset);
        // 25% * 10000 + 50% * 9800 + 25% * 9600 = 9800
        assert_eq!(factor, 9_800);
    }

    #[test]
    fn test_lapsed_snapshot_returns_zero() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env);

        // Advance time beyond monthly freshness window
        env.ledger().with_mut(|l| l.timestamp += 33 * 24 * 3600);

        assert_eq!(w.policy.collateral_factor(&w.asset), 0);
        assert!(!w.policy.is_acceptable(&w.asset));
    }

    #[test]
    fn test_policy_tier3_cap_rejects() {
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
            &String::from_str(&env, "cid2"),
            &hash(&env, 3),
            &String::from_str(&env, ""),
            &hash(&env, 4),
        );

        // Set policy: max 20% Tier-3
        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 2_000,
                required_freshness: 2,
                require_attestation: false,
            },
        );

        assert!(!w.policy.is_acceptable(&w.asset));
        assert_eq!(w.policy.collateral_factor(&w.asset), 0);
    }

    #[test]
    fn test_pure_tier0_factor_is_10000() {
        let env = Env::default();
        let w = setup(&env);

        let mut comp = Map::new(&env);
        comp.set(0u32, 10_000u32); // 100% InsuredBankCash
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 60),
            &comp,
            &500_000_000u128,
            &String::from_str(&env, "cid3"),
            &hash(&env, 5),
            &String::from_str(&env, ""),
            &hash(&env, 6),
        );

        assert_eq!(w.policy.collateral_factor(&w.asset), 10_000);
    }

    #[test]
    fn test_min_tier0_and_plus1_constraints() {
        let env = Env::default();
        let w = setup(&env);
        publish_mixed(&w, &env); // T0=2500, T1=5000, T2=2500

        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 3_000,
                min_tier0_plus1_bps: 7_500,
                max_tier3_bps: 10_000,
                required_freshness: 2,
                require_attestation: false,
            },
        );
        assert!(!w.policy.is_acceptable(&w.asset));
        assert_eq!(w.policy.collateral_factor(&w.asset), 0);

        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 2_500,
                min_tier0_plus1_bps: 8_000,
                max_tier3_bps: 10_000,
                required_freshness: 2,
                require_attestation: false,
            },
        );
        assert!(!w.policy.is_acceptable(&w.asset));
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
                required_freshness: 2,
                require_attestation: true,
            },
        );
        assert!(!w.policy.is_acceptable(&w.asset));

        let mut comp = Map::new(&env);
        comp.set(0u32, 10_000u32);
        w.reg.publish_snapshot(
            &w.asset,
            &(env.ledger().timestamp() - 30),
            &comp,
            &1_000_000_000u128,
            &String::from_str(&env, "cid-att"),
            &hash(&env, 9),
            &String::from_str(&env, "deloitte"),
            &hash(&env, 10),
        );
        assert!(w.policy.is_acceptable(&w.asset));
        assert_eq!(w.policy.collateral_factor(&w.asset), 10_000);

        // Require Daily freshness (0) — AttestedMonthly asset should be rejected
        w.policy.set_asset_policy(
            &w.asset,
            &AssetPolicy {
                min_tier0_bps: 0,
                min_tier0_plus1_bps: 0,
                max_tier3_bps: 10_000,
                required_freshness: 0,
                require_attestation: true,
            },
        );
        assert!(!w.policy.is_acceptable(&w.asset));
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
                required_freshness: 2,
                require_attestation: false,
            },
        );
    }
}
