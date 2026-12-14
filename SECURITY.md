# Security Policy

## Reporting a vulnerability

**Do not open a public issue.**

Email: security@strata.protocol.dev

Acknowledgement within 48 hours; fix target within 14 days for critical issues.

## Critical categories

- **Snapshot forgery**: any path that allows a snapshot to be published with
  a category vector whose bps do not sum to 10 000, or whose shares were not
  derived from a verifiable source document.
- **Attestor impersonation**: any path allowing a snapshot to carry an attestor
  signature that was not produced by a key in the AttestorDirectory.
- **Freshness bypass**: any path that returns a non-lapsed freshness class for
  a snapshot whose `as_of` is outside the covenant window.
- **Collateral factor manipulation**: any arithmetic path in CollateralPolicy
  that allows the computed collateral factor to exceed the tier-weight ceiling
  for the least-liquid tier actually present.

## Scope

In scope: all three Soroban contracts, the Python ingestion pipeline,
the TypeScript relay, and the SvelteKit frontend.

Out of scope: issuer source documents, attestation firms, the Stellar protocol.
