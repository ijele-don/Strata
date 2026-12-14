# Contributing to Strata

## Workflow

1. Fork; branch from `main`.
2. Read [docs/guides/development-setup.md](docs/guides/development-setup.md).
3. Conventional Commits: `feat(contracts)`, `feat(ingestion)`, `feat(relay)`, `feat(web)`, `docs`, `chore`.
4. PR against `main`.

## Style

- **Rust**: `cargo fmt` + `cargo clippy`, zero warnings.
- **Python**: `ruff` + `black`, strict typing.
- **TypeScript**: strict mode, no implicit any, ESLint clean.
- **Svelte**: `<script lang="ts">` only.

## Critical review rules

Changes to these areas require two approvals and a written rationale note:

- `contracts/composition-registry` publish logic and taxonomy versioning
- `ingestion/src/canonicaliser` serialisation order and bps invariant checks
- `ingestion/src/ml` classifier category mappings

## Legal note

Strata publishes composition data derived from issuer attestations and
statutory disclosures. It does not make custody claims or investment
recommendations. Any user-facing copy must state clearly that snapshots
represent accountant opinions at a point in time, not proof of underlying
asset possession.
