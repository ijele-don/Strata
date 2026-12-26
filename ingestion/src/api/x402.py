"""
x402 micro-payment gate for Strata's AI-agent endpoints.

When enabled (`STRATA_X402_PAY_TO` set or `X402Config(enabled=True)`),
requests without a valid `X-PAYMENT` Stellar USDC payment proof receive
HTTP `402 Payment Required` with standard `X-PAYMENT-REQUIRED` JSON
instructions.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import Header, HTTPException


@dataclass
class X402Config:
    enabled: bool = False
    pay_to: str = ""
    network: str = "stellar:pubnet"
    asset: str = "USDC:GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN"
    amount_stroops: int = 10_000  # 0.001 USDC per query
    verifier: Callable[[dict[str, Any], "X402Config"], bool] | None = None

    @classmethod
    def from_env(cls) -> "X402Config":
        pay_to = os.environ.get("STRATA_X402_PAY_TO", "").strip()
        return cls(
            enabled=bool(pay_to),
            pay_to=pay_to,
            network=os.environ.get("STRATA_X402_NETWORK", "stellar:pubnet"),
            amount_stroops=int(os.environ.get("STRATA_X402_AMOUNT_STROOPS", "10000")),
        )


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


def require_x402(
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
