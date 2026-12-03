"""Read-only Pact pool discovery using the official factory box registries.

Factory boxes are the authoritative mapping from pool parameters to pool app IDs.
Every candidate is cross-checked against the pool application's on-chain CONFIG
and the Indexer's creation round before it can become a launch event.
"""
import base64
import logging
import struct
from typing import Any

import httpx

from .base import DexAdapter

log = logging.getLogger(__name__)

# Mainnet factory IDs published by Pact's official Python SDK configuration.
PACT_MAINNET_CONSTANT_PRODUCT_FACTORY_ID = 1072843805
PACT_MAINNET_NFT_CONSTANT_PRODUCT_FACTORY_ID = 1076423760


def decode_factory_pool_box(name: str, value: str) -> dict[str, int] | None:
    """Decode Pact's ABI uint64[4] box key and uint64 pool-app-id value."""
    try:
        raw_name = base64.b64decode(name, validate=True)
        raw_value = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw_name) != 32 or len(raw_value) != 8:
        return None
    asset_a, asset_b, fee_bps, version = struct.unpack(">4Q", raw_name)
    app_id = int.from_bytes(raw_value, "big")
    if not app_id or asset_a >= asset_b or fee_bps > 10_000:
        return None
    return {
        "app_id": app_id,
        "asset_a": asset_a,
        "asset_b": asset_b,
        "fee_bps": fee_bps,
        "version": version,
    }


def decode_pool_config(global_state: list[dict[str, Any]]) -> tuple[int, int, int] | None:
    """Read Pact's on-chain CONFIG byte value: asset A, asset B, fee bps."""
    state = {}
    for entry in global_state or []:
        try:
            key = base64.b64decode(entry.get("key", ""), validate=True).decode()
        except (ValueError, UnicodeDecodeError, TypeError):
            continue
        state[key] = entry.get("value", {})
    config = state.get("CONFIG", {})
    if config.get("type") != 1 or not config.get("bytes"):
        return None
    try:
        raw = base64.b64decode(config["bytes"], validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw) != 24:
        return None
    return struct.unpack(">3Q", raw)


class PactPoolAdapter(DexAdapter):
    """Discover Pact constant-product pools from factory boxes, read-only."""

    name = "pact"

    def __init__(
        self,
        algod_url: str,
        algod_token: str,
        indexer: Any,
        factory_ids: tuple[int, ...] = (
            PACT_MAINNET_CONSTANT_PRODUCT_FACTORY_ID,
            PACT_MAINNET_NFT_CONSTANT_PRODUCT_FACTORY_ID,
        ),
        timeout: float = 20.0,
        max_box_pages: int = 100,
    ):
        self.algod_url = algod_url.rstrip("/")
        self.algod_headers = {"X-Algo-API-Token": algod_token} if algod_token else {}
        self.indexer = indexer
        self.factory_ids = tuple(int(value) for value in factory_ids)
        self.timeout = timeout
        self.max_box_pages = max(1, int(max_box_pages))

    async def _algod_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.algod_headers) as client:
            response = await client.get(f"{self.algod_url}{path}", params=params)
            response.raise_for_status()
            return response.json()

    async def get_latest_round(self) -> int:
        payload = await self._algod_get("/v2/status")
        return int(payload["last-round"])

    async def _factory_pools(self, factory_id: int) -> list[dict[str, int]]:
        pools: list[dict[str, int]] = []
        next_token = None
        pinned_round = None
        for _ in range(self.max_box_pages):
            params: dict[str, Any] = {"limit": 1000}
            if next_token:
                params["next"] = next_token
            if pinned_round is not None:
                params["round"] = pinned_round
            payload = await self._algod_get(f"/v2/applications/{factory_id}/boxes", params)
            if pinned_round is None and payload.get("round") is not None:
                pinned_round = int(payload["round"])
            for box in payload.get("boxes", []):
                box_name = box.get("name", "")
                if not box_name:
                    continue
                # Algod's boxes listing returns names only; read each box value separately.
                box_payload = await self._algod_get(
                    f"/v2/applications/{factory_id}/box", {"name": box_name}
                )
                decoded = decode_factory_pool_box(box_name, box_payload.get("value", ""))
                if decoded:
                    pools.append({**decoded, "factory_app_id": factory_id})
            next_token = payload.get("next-token") or payload.get("next")
            if not next_token:
                return pools
        raise RuntimeError(f"Pact factory {factory_id} box pagination exceeded configured page limit")

    async def discover_pools(self, since_round: int) -> list[dict[str, Any]]:
        found = []
        for factory_id in self.factory_ids:
            for record in await self._factory_pools(factory_id):
                app_id = int(record["app_id"])
                try:
                    app = await self._algod_get(f"/v2/applications/{app_id}")
                    config = decode_pool_config(app.get("params", {}).get("global-state", []))
                    expected = (record["asset_a"], record["asset_b"], record["fee_bps"])
                    if config != expected:
                        log.warning(
                            "Skipping Pact pool %s: factory box and pool CONFIG disagree",
                            app_id,
                        )
                        continue
                    indexed = await self.indexer.get_application(app_id)
                    created_round = int(indexed.get("created-at-round", 0))
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    log.exception("Could not validate Pact pool app %s; skipping", app_id)
                    continue
                if created_round <= int(since_round):
                    continue
                found.append({
                    **record,
                    "protocol": self.name,
                    "created_round": created_round,
                    "evidence": (
                        "Pact factory box maps pool parameters to app ID; on-chain pool CONFIG "
                        "matches factory parameters; Indexer confirms application creation round"
                    ),
                    "market_data_verified": False,
                })
        unique = {int(pool["app_id"]): pool for pool in found}
        return sorted(unique.values(), key=lambda item: (item["created_round"], item["app_id"]))

    async def discover_swaps(self, pool: dict[str, Any], since_round: int) -> list[dict[str, Any]]:
        """Swap decoding is intentionally disabled until Pact operation groups are validated."""
        return []
