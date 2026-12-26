"""
Live HTTP & `stellar.toml` reserve disclosure fetchers.

Supports:
  - `StellarTomlFetcher`: discovers reserve disclosure URLs from
    `https://<home_domain>/.well-known/stellar.toml` (`[[CURRENCIES]]`
    `reserve_disclosure_url` or `attestation_of_reserve`) and normalises
    via `StellarAnchorAdapter`.
  - `LiveIssuerFetcher`: fetches live JSON reserve disclosures for Circle
    (USDC/EURC), Paxos (PYUSD), tokenized funds (BENJI/Ondo), and
    regional Stellar anchors.
"""

from __future__ import annotations

import tomllib
from typing import Any, Literal

import httpx

from .stellar_issuers import (
    CircleReserveAdapter,
    NormalisedReserveReport,
    PyusdReserveAdapter,
    StellarAnchorAdapter,
    TokenizedFundAdapter,
)

LiveSource = Literal["stellar_toml", "circle", "pyusd", "tokenized_fund"]


class StellarTomlFetcher:
    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 15.0) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def fetch_anchor_report(
        self, home_domain: str, currency: str
    ) -> NormalisedReserveReport:
        toml_url = f"https://{home_domain}/.well-known/stellar.toml"
        resp = await self._client.get(toml_url)
        resp.raise_for_status()
        parsed = tomllib.loads(resp.text)

        target_code = currency.upper()
        currencies: list[dict[str, Any]] = parsed.get("CURRENCIES", [])
        match = next(
            (c for c in currencies if str(c.get("code", "")).upper() == target_code),
            None,
        )
        if match is None:
            raise ValueError(f"Currency {target_code!r} not found in {toml_url}")

        disclosure_url = (
            match.get("reserve_disclosure_url")
            or match.get("attestation_of_reserve")
        )
        if not disclosure_url:
            raise ValueError(
                f"No reserve_disclosure_url or attestation_of_reserve for {target_code!r} in {toml_url}"
            )

        disc_resp = await self._client.get(str(disclosure_url))
        disc_resp.raise_for_status()
        payload = disc_resp.json()
        payload.setdefault("currency", target_code)
        payload.setdefault("home_domain", home_domain)
        return StellarAnchorAdapter().parse(payload)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class LiveIssuerFetcher:
    def __init__(self, client: httpx.AsyncClient | None = None, timeout: float = 15.0) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._toml = StellarTomlFetcher(client=self._client)

    async def fetch(
        self,
        source: LiveSource,
        *,
        url: str = "",
        home_domain: str = "",
        currency: str = "",
    ) -> NormalisedReserveReport:
        if source == "stellar_toml":
            if not home_domain or not currency:
                raise ValueError("home_domain and currency are required for stellar_toml source")
            return await self._toml.fetch_anchor_report(home_domain, currency)

        if not url:
            raise ValueError(f"url is required for {source} source")
        resp = await self._client.get(url)
        resp.raise_for_status()
        payload = resp.json()

        adapters = {
            "circle": CircleReserveAdapter(),
            "pyusd": PyusdReserveAdapter(),
            "tokenized_fund": TokenizedFundAdapter(),
        }
        return adapters[source].parse(payload)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
