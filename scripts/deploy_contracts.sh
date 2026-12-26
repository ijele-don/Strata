#!/usr/bin/env bash
set -euo pipefail

NETWORK="${1:-testnet}"
RPC_URL="https://soroban-testnet.stellar.org"
PASSPHRASE="Test SDF Network ; September 2015"
[[ "$NETWORK" == "mainnet" ]] && {
  RPC_URL="https://soroban-mainnet.stellar.org"
  PASSPHRASE="Public Global Stellar Network ; September 2015"
}

[[ -z "${DEPLOYER_SECRET:-}" ]] && { echo "ERROR: DEPLOYER_SECRET required"; exit 1; }

echo "=== Strata Deployment ($NETWORK) ==="
cargo build --release --target wasm32-unknown-unknown 2>&1 | tail -3
WASM="target/wasm32-unknown-unknown/release"
ARGS=(--source-account "$DEPLOYER_SECRET" --network "$NETWORK" --rpc-url "$RPC_URL" --network-passphrase "$PASSPHRASE")

deploy() {
  local name=$1 wasm=$2
  echo -n "Deploying $name … "
  local id; id=$(stellar contract deploy --wasm "$wasm" "${ARGS[@]}" 2>&1 | grep -E '^C[A-Z0-9]{55}$' | head -1)
  [[ -z "$id" ]] && { echo FAILED; exit 1; }; echo "$id"
}

ADMIN=$(stellar account address --source "$DEPLOYER_SECRET")

DIR_ID=$(deploy  AttestorDirectory  "$WASM/attestor_directory.wasm")
REG_ID=$(deploy  CompositionRegistry "$WASM/composition_registry.wasm")
POL_ID=$(deploy  CollateralPolicy   "$WASM/collateral_policy.wasm")
SEP_ID=$(deploy  SEP40Adapter       "$WASM/sep40_adapter.wasm")

echo "Initialising…"
stellar contract invoke --id "$DIR_ID" "${ARGS[@]}" -- init --admin "$ADMIN"
stellar contract invoke --id "$REG_ID" "${ARGS[@]}" -- init --admin "$ADMIN" --directory "$DIR_ID"
stellar contract invoke --id "$POL_ID" "${ARGS[@]}" -- init --admin "$ADMIN" --registry "$REG_ID"
stellar contract invoke --id "$SEP_ID" "${ARGS[@]}" -- init \
  --registry "$REG_ID" \
  --policy "$POL_ID" \
  --spot_oracle null \
  --base '{"Other":"USD"}' \
  --decimals 7 \
  --resolution 86400

cat > .env.contracts <<EOF
STRATA_DIR_CONTRACT_ID=$DIR_ID
STRATA_REGISTRY_CONTRACT_ID=$REG_ID
STRATA_POLICY_CONTRACT_ID=$POL_ID
STRATA_SEP40_CONTRACT_ID=$SEP_ID
EOF

echo "=== Done ==="; cat .env.contracts
