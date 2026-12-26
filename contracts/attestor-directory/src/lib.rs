//! # AttestorDirectory
//!
//! On-chain registry of authorised attestation firms whose signatures may
//! elevate a composition snapshot from "issuer-only" to "attested".
//!
//! ## Why attestor identity matters
//!
//! A snapshot carrying only an issuer's signature records the issuer's own
//! claim about their reserve composition. A snapshot that also carries a
//! signature from a registered attestor records a certified accountant's
//! opinion — a qualitatively different statement. Lending protocols that
//! consume Strata data may choose to discount issuer-only snapshots or
//! require a minimum attestor license class before accepting a snapshot as
//! collateral-policy input.
//!
//! ## License classes
//!
//! | Class | Description |
//! |-------|-------------|
//! | `CPA` | Licensed CPA firm; performs attestations under AICPA AT-C 315 |
//! | `BigFour` | Big Four accounting firm |
//! | `RegApproved` | Firm pre-approved by a primary regulator (OCC, Fed, State) |
//! | `Issuer` | The issuer itself — lowest trust, used for unattested snapshots |
//!
//! The registry is append-only: attestors can be deactivated (revoked) but
//! never deleted, preserving the ability to verify historical snapshots.

#![no_std]

use soroban_sdk::{
    contract, contractimpl, contracttype, symbol_short,
    Address, BytesN, Env, String, Symbol, Vec,
};

// ── Constants ─────────────────────────────────────────────────────────────────

const TTL_THRESHOLD: u32 = 17_280; // ~1 day at 5s ledgers
const TTL_BUMP: u32 = 518_400;     // ~30 days at 5s ledgers

// ── Storage keys ─────────────────────────────────────────────────────────────

#[contracttype]
#[derive(Clone)]
pub enum DataKey {
    Admin,
    Attestor(String),   // attestor_id → AttestorRecord
    AllIds,             // Vec<String>
}

// ── Types ─────────────────────────────────────────────────────────────────────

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
    /// Ed25519 public key (32 bytes) used to sign snapshots.
    pub public_key: BytesN<32>,
    pub license_class: LicenseClass,
    pub registered_at: u64,
    pub active: bool,
}

// ── Events ────────────────────────────────────────────────────────────────────

const EVT_REGISTERED: Symbol = symbol_short!("REGD");
const EVT_REVOKED: Symbol = symbol_short!("REVOKED");
const EVT_ADMIN: Symbol = symbol_short!("ADMIN");

// ── Contract ──────────────────────────────────────────────────────────────────

#[contract]
pub struct AttestorDirectory;

#[contractimpl]
impl AttestorDirectory {
    pub fn init(env: Env, admin: Address) {
        if env.storage().persistent().has(&DataKey::Admin) {
            panic!("already initialised");
        }
        env.storage().persistent().set(&DataKey::Admin, &admin);
        env.storage()
            .persistent()
            .set(&DataKey::AllIds, &Vec::<String>::new(&env));
        Self::bump_key(&env, &DataKey::Admin);
        Self::bump_key(&env, &DataKey::AllIds);
        Self::bump_instance(&env);
    }

    /// Transfer admin authority to a new address. Current admin only.
    pub fn transfer_admin(env: Env, new_admin: Address) {
        Self::require_admin(&env);
        env.storage().persistent().set(&DataKey::Admin, &new_admin);
        Self::bump_key(&env, &DataKey::Admin);
        Self::bump_instance(&env);
        env.events().publish((EVT_ADMIN,), new_admin);
    }

    /// Register a new attestor. Admin only.
    pub fn register_attestor(
        env: Env,
        attestor_id: String,
        display_name: String,
        public_key: BytesN<32>,
        license_class: LicenseClass,
    ) -> AttestorRecord {
        Self::require_admin(&env);

        if attestor_id.len() == 0 {
            panic!("attestor_id must not be empty");
        }
        if display_name.len() == 0 {
            panic!("display_name must not be empty");
        }
        if env
            .storage()
            .persistent()
            .has(&DataKey::Attestor(attestor_id.clone()))
        {
            panic!("attestor_id already registered");
        }

        let record = AttestorRecord {
            attestor_id: attestor_id.clone(),
            display_name,
            public_key,
            license_class,
            registered_at: env.ledger().timestamp(),
            active: true,
        };

        let key = DataKey::Attestor(attestor_id.clone());
        env.storage().persistent().set(&key, &record);
        Self::bump_key(&env, &key);

        let mut ids: Vec<String> = env
            .storage()
            .persistent()
            .get(&DataKey::AllIds)
            .unwrap_or(Vec::new(&env));
        ids.push_back(attestor_id.clone());
        env.storage().persistent().set(&DataKey::AllIds, &ids);
        Self::bump_key(&env, &DataKey::AllIds);
        Self::bump_instance(&env);

        env.events()
            .publish((EVT_REGISTERED, attestor_id), record.license_class.clone());
        record
    }

    /// Revoke an attestor. Admin only. The record is kept; `active` becomes false.
    pub fn revoke_attestor(env: Env, attestor_id: String) {
        Self::require_admin(&env);
        let key = DataKey::Attestor(attestor_id.clone());
        let mut record: AttestorRecord = env
            .storage()
            .persistent()
            .get(&key)
            .expect("attestor not found");
        record.active = false;
        env.storage().persistent().set(&key, &record);
        Self::bump_key(&env, &key);
        Self::bump_instance(&env);
        env.events().publish((EVT_REVOKED, attestor_id), ());
    }

    // ── Queries ───────────────────────────────────────────────────────────────

    pub fn get_admin(env: Env) -> Address {
        env.storage()
            .persistent()
            .get(&DataKey::Admin)
            .expect("not initialised")
    }

    pub fn get_attestor(env: Env, attestor_id: String) -> AttestorRecord {
        env.storage()
            .persistent()
            .get(&DataKey::Attestor(attestor_id))
            .expect("attestor not found")
    }

    pub fn is_active(env: Env, attestor_id: String) -> bool {
        env.storage()
            .persistent()
            .get::<DataKey, AttestorRecord>(&DataKey::Attestor(attestor_id))
            .map(|r| r.active)
            .unwrap_or(false)
    }

    pub fn all_active_attestors(env: Env) -> Vec<String> {
        let ids: Vec<String> = env
            .storage()
            .persistent()
            .get(&DataKey::AllIds)
            .unwrap_or(Vec::new(&env));
        let mut active = Vec::new(&env);
        for id in ids.iter() {
            if let Some(r) = env
                .storage()
                .persistent()
                .get::<DataKey, AttestorRecord>(&DataKey::Attestor(id.clone()))
            {
                if r.active {
                    active.push_back(id);
                }
            }
        }
        active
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
    use soroban_sdk::{testutils::Address as _, Address, BytesN, Env, String};

    fn setup(env: &Env) -> (AttestorDirectoryClient<'_>, Address) {
        env.mock_all_auths();
        let admin = Address::generate(env);
        let cid = env.register(AttestorDirectory, ());
        let c = AttestorDirectoryClient::new(env, &cid);
        c.init(&admin);
        (c, admin)
    }

    fn pubkey(env: &Env) -> BytesN<32> {
        BytesN::from_array(env, &[1u8; 32])
    }

    #[test]
    fn test_register_and_query() {
        let env = Env::default();
        let (c, _) = setup(&env);

        let r = c.register_attestor(
            &String::from_str(&env, "deloitte"),
            &String::from_str(&env, "Deloitte & Touche"),
            &pubkey(&env),
            &LicenseClass::BigFour,
        );
        assert!(r.active);
        assert_eq!(r.license_class, LicenseClass::BigFour);
        assert!(c.is_active(&String::from_str(&env, "deloitte")));
    }

    #[test]
    fn test_revoke_marks_inactive() {
        let env = Env::default();
        let (c, _) = setup(&env);

        c.register_attestor(
            &String::from_str(&env, "firm-a"),
            &String::from_str(&env, "Firm A"),
            &pubkey(&env),
            &LicenseClass::CPA,
        );
        c.revoke_attestor(&String::from_str(&env, "firm-a"));
        assert!(!c.is_active(&String::from_str(&env, "firm-a")));
    }

    #[test]
    fn test_all_active_excludes_revoked() {
        let env = Env::default();
        let (c, _) = setup(&env);

        c.register_attestor(&String::from_str(&env, "a"), &String::from_str(&env, "A"), &pubkey(&env), &LicenseClass::CPA);
        c.register_attestor(&String::from_str(&env, "b"), &String::from_str(&env, "B"), &pubkey(&env), &LicenseClass::BigFour);
        c.revoke_attestor(&String::from_str(&env, "a"));

        let active = c.all_active_attestors();
        assert_eq!(active.len(), 1);
    }

    #[test]
    #[should_panic(expected = "attestor_id already registered")]
    fn test_duplicate_id_rejected() {
        let env = Env::default();
        let (c, _) = setup(&env);
        c.register_attestor(&String::from_str(&env, "dup"), &String::from_str(&env, "D"), &pubkey(&env), &LicenseClass::CPA);
        c.register_attestor(&String::from_str(&env, "dup"), &String::from_str(&env, "D"), &pubkey(&env), &LicenseClass::CPA);
    }

    #[test]
    fn test_transfer_admin() {
        let env = Env::default();
        let (c, _) = setup(&env);
        let new_admin = Address::generate(&env);
        c.transfer_admin(&new_admin);
        assert_eq!(c.get_admin(), new_admin);
    }

    #[test]
    #[should_panic(expected = "attestor_id must not be empty")]
    fn test_empty_attestor_id_rejected() {
        let env = Env::default();
        let (c, _) = setup(&env);
        c.register_attestor(&String::from_str(&env, ""), &String::from_str(&env, "Empty"), &pubkey(&env), &LicenseClass::CPA);
    }

    #[test]
    fn test_revoked_attestor_retains_historical_record() {
        let env = Env::default();
        let (c, admin) = setup(&env);
        assert_eq!(c.get_admin(), admin);

        c.register_attestor(
            &String::from_str(&env, "kpmg"),
            &String::from_str(&env, "KPMG LLP"),
            &pubkey(&env),
            &LicenseClass::BigFour,
        );
        c.revoke_attestor(&String::from_str(&env, "kpmg"));

        let record = c.get_attestor(&String::from_str(&env, "kpmg"));
        assert!(!record.active);
        assert_eq!(record.license_class, LicenseClass::BigFour);
        assert_eq!(record.display_name, String::from_str(&env, "KPMG LLP"));
    }
}
