"""
Scheduled live-issuer poller CLI.

Reads a JSON config of Stellar assets (Circle USDC/EURC, Paxos PYUSD,
Franklin Templeton BENJI, Ondo, and regional `stellar.toml` anchors),
fetches live reserve disclosures, and submits them to Strata's ingestion API.

Usage:
  python -m ingestion.src.poller --config assets.json --api http://localhost:8000
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import httpx


async def poll_once(config_path: Path, api_base_url: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = json.loads(config_path.read_text())
    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=20.0) as client:
        for entry in entries:
            resp = await client.post(f"{api_base_url}/ingest/live", json=entry)
            resp.raise_for_status()
            results.append(resp.json())
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Strata live issuer poller")
    parser.add_argument("--config", type=Path, required=True, help="JSON list of live sources")
    parser.add_argument("--api", default="http://localhost:8000", help="Ingestion API base URL")
    args = parser.parse_args()

    out = asyncio.run(poll_once(args.config, args.api))
    print(f"[strata-poller] queued {len(out)} snapshots")


if __name__ == "__main__":
    main()
