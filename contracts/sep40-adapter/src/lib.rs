//! # SEP40Adapter
//!
//! Drop-in SEP-40 compatible Soroban price-oracle adapter backed by Strata's
//! `CompositionRegistry` and `CollateralPolicy`.
//!
//! Lending protocols (e.g. Blend) that consume SEP-40 oracles can query
//! `lastprice`, `price`, `prices`, `assets`, `base`, `decimals`, and
//! `resolution` directly to read Strata's risk-adjusted par value
//! (e.g. `0.9800000` USD for a 9800 bps collateral factor with 7 decimals).

#![no_std]

use soroban_sdk::{
    contract, contractimpl, contracttype, Address, BytesN, Env, Map, String, Symbol, Vec,
};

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

#[soroban_sdk::contractclient(name = "CompositionRegistryClient")]
pub trait CompositionRegistryInterface {
    fn all_assets(env: Env) -> Vec<Address>;
    fn freshness_class(env: Env, asset: Address) -> FreshnessClass;
    fn latest_snapshot(env: Env, asset: Address) -> CompositionSnapshot;
    fn snapshot_history(env: Env, asset: Address) -> Vec<CompositionSnapshot>;
}

#[soroban_sdk::contractclient(name = "CollateralPolicyClient")]
pub trait CollateralPolicyInterface {
    fn assess_asset(env: Env, asset: Address) -> RiskAssessment;
    fn get_tier_weights(env: Env) -> Map<u32, u32>;
}

// ── Constants ─────────────────────────────────────────────────────────────────

const TTL_THRESHOLD: u32 = 17_280;
const TTL_BUMP: u32 = 518_400;

// ── SEP-40 Types ──────────────────────────────────────────────────────────────

#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Asset {
    Stellar(Address),
    Other(Symbol),
}

#[contracttype]
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct PriceData {
    pub price: i128,
    pub timestamp: u64,
}

#[contracttype]
#[derive(Clone)]
pub enum DataKey {
    RegistryAddress,
    PolicyAddress,
    SpotOracle,
    BaseAsset,
    Decimals,
    Resolution,
}

/// Standard SEP-40 client interface for external spot oracles (Reflector, Pyth, Chainlink).
#[soroban_sdk::contractclient(name = "SpotOracleClient")]
pub trait SpotOracleInterface {
    fn lastprice(env: Env, asset: Asset) -> Option<PriceData>;
    fn decimals(env: Env) -> u32;
}

// ── Contract ──────────────────────────────────────────────────────────────────

#[contract]
pub struct SEP40Adapter;

#[contractimpl]
impl SEP40Adapter {
    pub fn init(
        env: Env,
        registry: Address,
        policy: Address,
        spot_oracle: Option<Address>,
        base: Asset,
        decimals: u32,
        resolution: u32,
    ) {
        if env.storage().persistent().has(&DataKey::RegistryAddress) {
            panic!("already initialised");
        }
        if !(4..=18).contains(&decimals) {
            panic!("decimals must be in [4, 18]");
        }
        if resolution == 0 {
            panic!("resolution must be positive");
        }

        env.storage()
            .persistent()
            .set(&DataKey::RegistryAddress, &registry);
        env.storage()
            .persistent()
            .set(&DataKey::PolicyAddress, &policy);
        if let Some(spot) = spot_oracle {
            env.storage().persistent().set(&DataKey::SpotOracle, &spot);
        }
        env.storage().persistent().set(&DataKey::BaseAsset, &base);
        env.storage().persistent().set(&DataKey::Decimals, &decimals);
        env.storage()
            .persistent()
            .set(&DataKey::Resolution, &resolution);

        Self::bump_all(&env);
    }

    pub fn base(env: Env) -> Asset {
        env.storage()
            .persistent()
            .get(&DataKey::BaseAsset)
            .expect("not initialised")
    }

    pub fn decimals(env: Env) -> u32 {
        env.storage()
            .persistent()
            .get(&DataKey::Decimals)
            .expect("not initialised")
    }

    pub fn resolution(env: Env) -> u32 {
        env.storage()
            .persistent()
            .get(&DataKey::Resolution)
            .expect("not initialised")
    }

    pub fn policy_address(env: Env) -> Address {
        env.storage()
            .persistent()
            .get(&DataKey::PolicyAddress)
            .expect("not initialised")
    }

    pub fn assets(env: Env) -> Vec<Asset> {
        let reg = Self::registry(&env);
        let raw = reg.all_assets();
        let mut out = Vec::new(&env);
        for addr in raw.iter() {
            out.push_back(Asset::Stellar(addr));
        }
        out
    }

    /// Latest risk-adjusted price for `asset` in SEP-40 `PriceData` format.
    ///
    /// - When `SpotOracle` is configured (Reflector / Pyth / Chainlink), multiplies
    ///   the live spot price by Strata's `collateral_factor_bps / 10_000`.
    /// - Otherwise, returns Strata's risk-adjusted par value (`collateral_factor_bps`).
    pub fn lastprice(env: Env, asset: Asset) -> Option<PriceData> {
        let addr = match &asset {
            Asset::Stellar(a) => a.clone(),
            Asset::Other(_) => return None,
        };
        let reg = Self::registry(&env);
        let freshness = reg.freshness_class(&addr);
        if freshness == FreshnessClass::None {
            return None;
        }

        let snap = reg.latest_snapshot(&addr);
        let policy = Self::policy(&env);
        let assessment = policy.assess_asset(&addr);
        let decimals = Self::decimals(env.clone());

        if let Some(spot_addr) = env
            .storage()
            .persistent()
            .get::<DataKey, Address>(&DataKey::SpotOracle)
        {
            let spot_client = SpotOracleClient::new(&env, &spot_addr);
            let spot = spot_client.lastprice(&asset)?;
            let spot_dec = spot_client.decimals();
            let spot_scaled = if decimals >= spot_dec {
                spot.price * 10i128.pow(decimals - spot_dec)
            } else {
                spot.price / 10i128.pow(spot_dec - decimals)
            };
            let composite = (spot_scaled * (assessment.collateral_factor_bps as i128)) / 10_000;
            return Some(PriceData {
                price: composite,
                timestamp: core::cmp::min(spot.timestamp, snap.as_of),
            });
        }

        Some(PriceData {
            price: Self::scale_bps(assessment.collateral_factor_bps, decimals),
            timestamp: snap.as_of,
        })
    }

    /// Historical risk-adjusted par value at or before `timestamp`.
    pub fn price(env: Env, asset: Asset, timestamp: u64) -> Option<PriceData> {
        let addr = match asset {
            Asset::Stellar(a) => a,
            Asset::Other(_) => return None,
        };
        let reg = Self::registry(&env);
        let history = reg.snapshot_history(&addr);
        if history.len() == 0 {
            return None;
        }

        let mut best: Option<CompositionSnapshot> = None;
        for snap in history.iter() {
            if snap.as_of <= timestamp {
                let is_newer = best
                    .as_ref()
                    .map(|b| snap.as_of > b.as_of)
                    .unwrap_or(true);
                if is_newer {
                    best = Some(snap);
                }
            }
        }

        let snap = best?;
        let policy = Self::policy(&env);
        let weights = policy.get_tier_weights();
        let decimals = Self::decimals(env);
        let factor_bps = Self::compute_snapshot_factor(&snap.composition, &weights);

        Some(PriceData {
            price: Self::scale_bps(factor_bps, decimals),
            timestamp: snap.as_of,
        })
    }

    /// Most recent `records` historical `PriceData` entries (newest first).
    pub fn prices(env: Env, asset: Asset, records: u32) -> Option<Vec<PriceData>> {
        if records == 0 {
            return None;
        }
        let addr = match asset {
            Asset::Stellar(a) => a,
            Asset::Other(_) => return None,
        };
        let reg = Self::registry(&env);
        let history = reg.snapshot_history(&addr);
        let len = history.len();
        if len == 0 {
            return None;
        }

        let policy = Self::policy(&env);
        let weights = policy.get_tier_weights();
        let decimals = Self::decimals(env.clone());

        let count = core::cmp::min(records, len);
        let mut out = Vec::new(&env);
        for offset in 0..count {
            let idx = len - 1 - offset;
            let snap = history.get(idx).unwrap();
            let factor_bps = Self::compute_snapshot_factor(&snap.composition, &weights);
            out.push_back(PriceData {
                price: Self::scale_bps(factor_bps, decimals),
                timestamp: snap.as_of,
            });
        }
        Some(out)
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

    fn policy(env: &Env) -> CollateralPolicyClient<'_> {
        let addr: Address = env
            .storage()
            .persistent()
            .get(&DataKey::PolicyAddress)
            .expect("not initialised");
        CollateralPolicyClient::new(env, &addr)
    }

    fn scale_bps(factor_bps: u32, decimals: u32) -> i128 {
        (factor_bps as i128) * 10i128.pow(decimals - 4)
    }

    fn compute_snapshot_factor(composition: &Map<u32, u32>, weights: &Map<u32, u32>) -> u32 {
        let tier_keys: [&[u32]; 4] = [
            &[0, 1, 12],
            &[2, 3, 11],
            &[4, 5, 6, 13, 14, 16],
            &[7, 8, 9, 10, 15],
        ];
        let mut numerator: u64 = 0;
        for (tier_idx, keys) in tier_keys.iter().enumerate() {
            let mut share: u64 = 0;
            for &k in *keys {
                share += composition.get(k).unwrap_or(0) as u64;
            }
            let weight = weights.get(tier_idx as u32).unwrap_or(10_000) as u64;
            numerator += share * weight;
        }
        (numerator / 10_000) as u32
    }

    fn bump_all(env: &Env) {
        let keys = [
            DataKey::RegistryAddress,
            DataKey::PolicyAddress,
            DataKey::BaseAsset,
            DataKey::Decimals,
            DataKey::Resolution,
        ];
        for key in keys.iter() {
            env.storage()
                .persistent()
                .extend_ttl(key, TTL_THRESHOLD, TTL_BUMP);
        }
        if env.storage().persistent().has(&DataKey::SpotOracle) {
            env.storage()
                .persistent()
                .extend_ttl(&DataKey::SpotOracle, TTL_THRESHOLD, TTL_BUMP);
        }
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
        symbol_short,
        testutils::{Address as _, Ledger},
        Address, BytesN, Env, Map, String,
    };

    fn hash(env: &Env, s: u8) -> BytesN<32> {
        BytesN::from_array(env, &[s; 32])
    }

    fn sign_hash(env: &Env, key: &SigningKey, report_hash: &BytesN<32>) -> BytesN<64> {
        let sig = key.sign(&report_hash.to_array());
        BytesN::from_array(env, &sig.to_bytes())
    }

    fn metrics(max_single_custodian_bps: u32, bridge_exposure_bps: u32) -> composition_registry::RiskMetrics {
        composition_registry::RiskMetrics {
            max_single_custodian_bps,
            bridge_exposure_bps,
        }
    }

    struct World {
        reg: composition_registry::CompositionRegistryClient<'static>,
        oracle: SEP40AdapterClient<'static>,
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

        let pol_id = env.register(collateral_policy::CollateralPolicy, ());
        let pol = collateral_policy::CollateralPolicyClient::new(env, &pol_id);
        pol.init(&admin, &reg_id);

        let sep_id = env.register(SEP40Adapter, ());
        let oracle = SEP40AdapterClient::new(env, &sep_id);
        oracle.init(
            &reg_id,
            &pol_id,
            &None,
            &Asset::Other(symbol_short!("USD")),
            &7u32,
            &86_400u32,
        );

        let asset = Address::generate(env);
        reg.register_asset(
            &asset,
            &String::from_str(env, "circle"),
            &String::from_str(env, "USD"),
            &composition_registry::AssetClass::Stablecoin,
            &composition_registry::FreshnessClass::AttestedMonthly,
        );

        World { reg, oracle, asset, sk }
    }

    #[test]
    fn test_sep40_metadata_and_assets() {
        let env = Env::default();
        let w = setup(&env);
        assert_eq!(w.oracle.base(), Asset::Other(symbol_short!("USD")));
        assert_eq!(w.oracle.decimals(), 7);
        assert_eq!(w.oracle.resolution(), 86_400);
        assert_eq!(w.oracle.assets().len(), 1);
        assert_eq!(w.oracle.assets().get(0).unwrap(), Asset::Stellar(w.asset.clone()));
    }

    #[test]
    fn test_sep40_lastprice_fresh_lapsed_and_none() {
        let env = Env::default();
        let w = setup(&env);

        // No snapshot yet -> None
        assert_eq!(w.oracle.lastprice(&Asset::Stellar(w.asset.clone())), None);
        assert_eq!(w.oracle.lastprice(&Asset::Other(symbol_short!("USD"))), None);

        let mut comp = Map::new(&env);
        comp.set(0u32, 2_500u32); // T0 25%
        comp.set(2u32, 5_000u32); // T1 50%
        comp.set(4u32, 2_500u32); // T2 25%
        let as_of = env.ledger().timestamp() - 60;
        let rhash = hash(&env, 1);
        w.reg.publish_snapshot(
            &w.asset,
            &as_of,
            &comp,
            &1_000_000_000_00u128,
            &metrics(1_500, 0),
            &String::from_str(&env, "cid1"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &rhash),
            &hash(&env, 2),
        );

        let p = w.oracle.lastprice(&Asset::Stellar(w.asset.clone())).unwrap();
        // 9800 bps * 10^(7-4) = 9_800_000 ($0.9800000)
        assert_eq!(p.price, 9_800_000);
        assert_eq!(p.timestamp, as_of);

        // Advance beyond monthly window -> gradual haircut (9800 - 500 = 9300)
        env.ledger().with_mut(|l| l.timestamp += 33 * 24 * 3600);
        let lapsed = w.oracle.lastprice(&Asset::Stellar(w.asset.clone())).unwrap();
        assert_eq!(lapsed.price, 9_300_000);
    }

    #[test]
    fn test_sep40_historical_price_and_prices() {
        let env = Env::default();
        let w = setup(&env);
        let t1 = env.ledger().timestamp() - 200;
        let t2 = env.ledger().timestamp() - 100;

        let mut c1 = Map::new(&env);
        c1.set(0u32, 10_000u32); // 100% T0 -> 10000 bps
        let r1 = hash(&env, 1);
        w.reg.publish_snapshot(
            &w.asset,
            &t1,
            &c1,
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid1"),
            &r1,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &r1),
            &hash(&env, 2),
        );

        let mut c2 = Map::new(&env);
        c2.set(2u32, 10_000u32); // 100% T1 -> 9800 bps
        let r2 = hash(&env, 3);
        w.reg.publish_snapshot(
            &w.asset,
            &t2,
            &c2,
            &100_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid2"),
            &r2,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &r2),
            &hash(&env, 4),
        );

        let p_at_t1 = w.oracle.price(&Asset::Stellar(w.asset.clone()), &t1).unwrap();
        assert_eq!(p_at_t1.price, 10_000_000);
        assert_eq!(p_at_t1.timestamp, t1);

        let list = w.oracle.prices(&Asset::Stellar(w.asset.clone()), &2).unwrap();
        assert_eq!(list.len(), 2);
        assert_eq!(list.get(0).unwrap().price, 9_800_000); // newest first
        assert_eq!(list.get(1).unwrap().price, 10_000_000);
    }

    #[contract]
    pub struct MockSpotOracle;

    #[contractimpl]
    impl MockSpotOracle {
        pub fn decimals(_env: Env) -> u32 {
            7
        }

        pub fn lastprice(env: Env, _asset: Asset) -> Option<PriceData> {
            // $0.9950000 spot price (e.g. slight depeg on Reflector/Pyth)
            Some(PriceData {
                price: 9_950_000,
                timestamp: env.ledger().timestamp(),
            })
        }
    }

    #[test]
    fn test_composite_spot_oracle_multiplies_price_by_strata_haircut() {
        let env = Env::default();
        let w = setup(&env);
        let spot_id = env.register(MockSpotOracle, ());

        let comp_oracle_id = env.register(SEP40Adapter, ());
        let comp_oracle = SEP40AdapterClient::new(&env, &comp_oracle_id);
        comp_oracle.init(
            &w.reg.address,
            &w.oracle.policy_address(),
            &Some(spot_id),
            &Asset::Other(symbol_short!("USD")),
            &7u32,
            &86_400u32,
        );

        let mut comp = Map::new(&env);
        comp.set(2u32, 10_000u32); // 100% T1 -> 9800 bps (0.98)
        let as_of = env.ledger().timestamp() - 30;
        let rhash = hash(&env, 55);
        w.reg.publish_snapshot(
            &w.asset,
            &as_of,
            &comp,
            &500_000_000u128,
            &metrics(1_000, 0),
            &String::from_str(&env, "cid-comp"),
            &rhash,
            &String::from_str(&env, "deloitte"),
            &sign_hash(&env, &w.sk, &rhash),
            &hash(&env, 56),
        );

        let p = comp_oracle.lastprice(&Asset::Stellar(w.asset.clone())).unwrap();
        // 9_950_000 * 9_800 / 10_000 = 9_751_000 ($0.9751000)
        assert_eq!(p.price, 9_751_000);
        assert_eq!(p.timestamp, as_of);
    }
}
