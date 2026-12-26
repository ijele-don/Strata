# Soroban Contract Reference

All four Strata contracts target `soroban-sdk = "22.0.0"` (`no_std`, `wasm32-unknown-unknown`) and use `#[soroban_sdk::contractclient]` interfaces so each `.wasm` artifact links independently without duplicate-symbol conflicts.

---

## 1. `AttestorDirectory` (`contracts/attestor-directory`)

Registry of authorized CPA, Big Four, regulator-approved, and issuer Ed25519 signing keys.

### Types
- `LicenseClass`: `CPA | BigFour | RegApproved | Issuer`
- `AttestorRecord`: `{ attestor_id: String, display_name: String, public_key: BytesN<32>, license_class: LicenseClass, registered_at: u64, active: bool }`

### Functions
- `init(env, admin: Address)` — one-time initialization.
- `transfer_admin(env, new_admin: Address)` — admin-only key rotation.
- `register_attestor(env, attestor_id: String, display_name: String, public_key: BytesN<32>, license_class: LicenseClass) -> AttestorRecord` — admin-only; rejects empty IDs/names and duplicate IDs.
- `revoke_attestor(env, attestor_id: String)` — admin-only; sets `active = false` while retaining historical record.
- `get_admin(env) -> Address`
- `get_attestor(env, attestor_id: String) -> AttestorRecord`
- `is_active(env, attestor_id: String) -> bool`
- `all_active_attestors(env) -> Vec<String>`

---

## 2. `CompositionRegistry` (`contracts/composition-registry`)

Stores signed, dated Taxonomy v3 reserve snapshots (`TAXONOMY_VERSION = 3`).

### Types
- `Tier`: `Zero | One | Two | Three`
- `FreshnessClass`: `Daily | AttestedMonthly | Lapsed | None`
- `AssetClass`: `Stablecoin | TokenizedFund | RegionalAnchor | SyntheticDollar | BridgedDollar`
- `RiskMetrics`: `{ max_single_custodian_bps: u32, bridge_exposure_bps: u32 }`
- `AssetConfig`: `{ asset: Address, issuer_id: String, currency: String, asset_class: AssetClass, covenant_class: FreshnessClass, registered_at: u64, active: bool }`
- `CompositionSnapshot`: `{ taxonomy_version: u32, as_of: u64, published_at: u64, composition: Map<u32, u32>, total_reserve_usd_cents: u128, max_single_custodian_bps: u32, bridge_exposure_bps: u32, report_cid: String, report_hash: BytesN<32>, attestor_id: String, is_attested: bool, issuer_sig_hash: BytesN<32> }`

### Functions
- `init(env, admin: Address, directory: Address)`
- `taxonomy_version(env) -> u32` — returns `3`.
- `register_asset(env, asset: Address, issuer_id: String, currency: String, asset_class: AssetClass, covenant_class: FreshnessClass) -> AssetConfig` — admin-only.
- `set_asset_active(env, asset: Address, active: bool)` — admin-only.
- `publish_snapshot(env, asset, as_of, composition, total_reserve_usd_cents, risk_metrics: RiskMetrics, report_cid, report_hash, attestor_id, attestor_sig: BytesN<64>, issuer_sig_hash) -> CompositionSnapshot`
  - **Invariants:** active asset; `as_of <= now` and `> prev.as_of`; `1..=20` categories; all ordinals `<= 16`; `sum(bps) == 10_000`; `max_single_custodian_bps <= 10_000`; `bridge_exposure_bps <= 10_000`; `total_reserve_usd_cents > 0`; non-empty `report_cid`; non-zero `report_hash`.
  - **Auth:** Attested snapshots (`attestor_id != ""` and `license_class != Issuer`) verify `ed25519_verify(public_key, report_hash, attestor_sig)` permissionlessly. Unattested/issuer-only snapshots require admin auth.
- `latest_snapshot(env, asset) -> CompositionSnapshot`
- `snapshot_history(env, asset) -> Vec<CompositionSnapshot>` (capped at 24)
- `tier_share_bps(env, asset, tier: Tier) -> u32`
- `category_share_bps(env, asset, category: u32) -> u32`
- `max_custodian_bps(env, asset) -> u32`
- `bridge_exposure_bps(env, asset) -> u32`
- `freshness_class(env, asset) -> FreshnessClass` — measured from `snap.as_of` (`Daily` ≤ 26h, `AttestedMonthly` ≤ 32d).
- `all_assets(env) -> Vec<Address>`

---

## 3. `CollateralPolicy` (`contracts/collateral-policy`)

Computes deterministic tier-weighted collateral factors and DeFi-safe risk signals.

### Types
- `RiskAction`: `Normal | ThrottleBorrows | FreezeNewBorrows | EmergencyReview`
- `RiskAssessment`: `{ collateral_factor_bps: u32, borrow_cap_multiplier_bps: u32, action: RiskAction, concentration_breach: bool, bridge_breach: bool, freshness: FreshnessClass }`
- `AssetPolicy`: `{ min_tier0_bps, min_tier0_plus1_bps, max_tier3_bps, max_single_custodian_bps, max_bridge_exposure_bps, lapsed_haircut_bps, concentration_haircut_bps, bridge_haircut_bps, required_freshness, require_attestation }`

### Functions
- `init(env, admin: Address, registry: Address)` — sets default tier weights `{0: 10000, 1: 9800, 2: 9600, 3: 8500}`.
- `transfer_admin(env, new_admin: Address)`
- `set_tier_weights(env, weights: Map<u32, u32>)` — admin-only; validates keys `0..=3` and values `<= 10_000`.
- `set_asset_policy(env, asset: Address, policy: AssetPolicy)` — admin-only.
- `assess_asset(env, asset: Address) -> RiskAssessment`
- `collateral_factor(env, asset: Address) -> u32` — delegates to `assess_asset`.
- `is_acceptable(env, asset: Address) -> bool` — true iff `assess_asset.action == RiskAction::Normal`.
- `get_asset_policy(env, asset: Address) -> AssetPolicy`
- `get_tier_weights(env) -> Map<u32, u32>`

---

## 4. `SEP40Adapter` (`contracts/sep40-adapter`)

Drop-in SEP-40 oracle adapter for Blend v2.1 and other Soroban lending/DEX protocols.

### Functions
- `init(env, registry: Address, policy: Address, spot_oracle: Option<Address>, base: Asset, decimals: u32, resolution: u32)` — `decimals` in `[4, 18]`.
- `base(env) -> Asset`, `decimals(env) -> u32`, `resolution(env) -> u32`, `policy_address(env) -> Address`
- `assets(env) -> Vec<Asset>`
- `lastprice(env, asset: Asset) -> Option<PriceData>` — if `spot_oracle` is set, returns `(spot_scaled * collateral_factor_bps) / 10_000`; otherwise returns `collateral_factor_bps` scaled to `decimals`.
- `price(env, asset: Asset, timestamp: u64) -> Option<PriceData>`
- `prices(env, asset: Asset, records: u32) -> Option<Vec<PriceData>>`
