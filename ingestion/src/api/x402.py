"""
x402 micro-payment gate for Strata's AI-agent endpoints.

When enabled (`STRATA_X402_PAY_TO` set or `X402Config(enabled=True)`),
requests without a valid, unspent `X-PAYMENT` Stellar USDC payment proof
receive HTTP `402 Payment Required` with standard `X-PAYMENT-REQUIRED`
JSON instructions.

If `horizon_url` (`STRATA_X402_HORIZON_URL`) is configured, `require_x402`
also verifies on-chain via Stellar Horizon that `txHash` succeeded and
included a payment to `pay_to` of at least `amount_stroops`.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from fastapi import Header, HTTPException


@dataclass
class X402Config:
    enabled: bool = False
    pay_to: str = ""
    network: str = "stellar:pubnet"
    asset: str = "USDC:GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN"
    amount_stroops: int = 10_000  # 0.001 USDC per query
    horizon_url: str = ""
    http_client: httpx.AsyncClient | None = None
    verifier: Callable[[dict[str, Any], "X402Config"], bool] | None = None
    _seen_tx_hashes: set[str] = field(default_factory=set, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def from_env(cls) -> "X402Config":
        pay_to = os.environ.get("STRATA_X402_PAY_TO", "").strip()
        return cls(
            enabled=bool(pay_to),
            pay_to=pay_to,
            network=os.environ.get("STRATA_X402_NETWORK", "stellar:pubnet"),
            amount_stroops=int(os.environ.get("STRATA_X402_AMOUNT_STROOPS", "10000")),
            horizon_url=os.environ.get("STRATA_X402_HORIZON_URL", "").strip().rstrip("/"),
        )

    def mark_tx_used_if_fresh(self, tx_hash: str) -> bool:
        with self._lock:
            if tx_hash in self._seen_tx_hashes:
                return False
            self._seen_tx_hashes.add(tx_hash)
            return True


def build_payment_challenge(cfg: X402Config, resource: str) -> dict[str, Any]:
    return {
        "x402Version": 1,
        "accepts": [
            {
                "scheme": "exact",
                "network": cfg.network,
                "maxAmountRequired": str(cfg.amount_stroops),
                "resource": resource,
                "payTo": cfg.pay_to,
                "asset": cfg.asset,
                "description": "Strata agent reserve-risk & collateral query",
            }
        ],
    }


def _default_verify(receipt: dict[str, Any], cfg: X402Config) -> bool:
    return (
        receipt.get("network") == cfg.network
        and receipt.get("payTo") == cfg.pay_to
        and int(receipt.get("amountStroops", 0)) >= cfg.amount_stroops
        and bool(receipt.get("txHash"))
    )


async def _verify_horizon_tx(tx_hash: str, cfg: X402Config) -> bool:
    base = cfg.horizon_url.rstrip("/")
    owns_client = cfg.http_client is None
    client = cfg.http_client or httpx.AsyncClient(timeout=10.0)
    try:
        tx_resp = await client.get(f"{base}/transactions/{tx_hash}")
        if tx_resp.status_code != 200 or not tx_resp.json().get("successful"):
            return False

        ops_resp = await client.get(f"{base}/transactions/{tx_hash}/operations")
        if ops_resp.status_code != 200:
            return False
        records = ops_resp.json().get("_embedded", {}).get("records", [])
        min_units = cfg.amount_stroops / 10_000_000
        for op in records:
            if (
                op.get("type") == "payment"
                and op.get("to") == cfg.pay_to
                and float(op.get("amount", 0)) >= min_units
            ):
                return True
        return False
    except Exception:
        return False
    finally:
        if owns_client:
            await client.aclose()


async def require_x402(
    cfg: X402Config,
    resource: str,
    x_payment: str | None = Header(default=None, alias="X-PAYMENT"),
) -> None:
    if not cfg.enabled:
        return

    challenge = build_payment_challenge(cfg, resource)
    encoded = base64.b64encode(json.dumps(challenge).encode()).decode()

    if not x_payment:
        raise HTTPException(
            status_code=402,
            detail=challenge,
            headers={"X-PAYMENT-REQUIRED": encoded},
        )

    try:
        raw = base64.b64decode(x_payment).decode()
        receipt = json.loads(raw)
    except Exception:
        raise HTTPException(
            status_code=402,
            detail={"error": "Malformed X-PAYMENT header", **challenge},
            headers={"X-PAYMENT-REQUIRED": encoded},
        )

    verify_fn = cfg.verifier or _default_verify
    if not verify_fn(receipt, cfg):
        raise HTTPException(
            status_code=402,
            detail={"error": "Insufficient or invalid x402 payment", **challenge},
            headers={"X-PAYMENT-REQUIRED": encoded},
        )

    tx_hash = str(receipt.get("txHash", ""))
    if cfg.horizon_url and cfg.verifier is None:
        if not await _verify_horizon_tx(tx_hash, cfg):
            raise HTTPException(
                status_code=402,
                detail={"error": "Horizon verification failed for txHash", **challenge},
                headers={"X-PAYMENT-REQUIRED": encoded},
            )

    if not cfg.mark_tx_used_if_fresh(tx_hash):
        raise HTTPException(
            status_code=402,
            detail={"error": "Payment txHash already redeemed", **challenge},
            headers={"X-PAYMENT-REQUIRED": encoded},
        )
