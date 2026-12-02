"""Read-only Biatec CLAMM pool discovery from its on-chain provider registry.

Provider registry records are cross-checked against each pool application global
state and its Indexer creation round. No price, volume, or liquidity is inferred.
"""
import base64
import logging
import struct
from typing import Any
import httpx
from .base import DexAdapter

log = logging.getLogger(__name__)

def decode_full_config(encoded_name: str) -> dict[str, int] | None:
    """Decode a Biatec fullConfigs box name; reject malformed/unrelated boxes."""
    try:
        raw = base64.b64decode(encoded_name, validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw) != 59 or raw[:2] != b"fc":
        return None
    values = struct.unpack(">7Q", raw[2:58])
    return {"app_id": values[0], "asset_a": values[1], "asset_b": values[2],
            "min_price": values[3], "max_price": values[4], "fee": values[5],
            "lp_token_id": values[6], "verification_class": raw[58]}

class BiatecClammAdapter(DexAdapter):
    """Discover newly registered Biatec CLAMM pools using Algod + Indexer."""
    name = "biatec_clamm"

    def __init__(self, algod_url: str, algod_token: str, indexer: Any,
                 pool_provider_app_id: int = 3074197785, timeout: float = 20.0,
                 max_box_pages: int = 100):
        self.algod_url = algod_url.rstrip("/")
        self.algod_headers = {"X-Algo-API-Token": algod_token} if algod_token else {}
        self.indexer = indexer
        self.pool_provider_app_id = int(pool_provider_app_id)
        self.timeout = timeout
        self.max_box_pages = max(1, max_box_pages)

    async def _algod_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.algod_headers) as client:
            response = await client.get(f"{self.algod_url}{path}", params=params)
            response.raise_for_status()
            return response.json()

    async def get_latest_round(self) -> int:
        """Return the current Algod round used to checkpoint registry polling."""
        payload = await self._algod_get("/v2/status")
        return int(payload["last-round"])

    async def _registered_pools(self) -> list[dict[str, int]]:
        pools: list[dict[str, int]] = []
        next_token: str | None = None
        round_pin: int | None = None
        for _ in range(self.max_box_pages):
            params: dict[str, Any] = {"limit": 1000, "prefix": "str:fc"}
            if next_token:
                params["next"] = next_token
            if round_pin is not None:
                params["round"] = round_pin
            payload = await self._algod_get(f"/v2/applications/{self.pool_provider_app_id}/boxes", params)
            if round_pin is None and payload.get("round") is not None:
                round_pin = int(payload["round"])
            for box in payload.get("boxes", []):
                decoded = decode_full_config(box.get("name", ""))
                if decoded:
                    pools.append(decoded)
            next_token = payload.get("next-token") or payload.get("next")
            if not next_token:
                return pools
        raise RuntimeError("Biatec provider box pagination exceeded the configured page limit")

    async def discover_pools(self, since_round: int) -> list[dict[str, Any]]:
        """Return pools created after since_round with provider/state agreement."""
        found: list[dict[str, Any]] = []
        for record in await self._registered_pools():
            app_id = record["app_id"]
            try:
                app = await self._algod_get(f"/v2/applications/{app_id}")
                global_state = {entry.get("key"): entry.get("value", {})
                                for entry in app.get("params", {}).get("global-state", [])}
                state_a = global_state.get("YQ==", {}).get("uint")
                state_b = global_state.get("Yg==", {}).get("uint")
                if state_a is None or state_b is None:
                    log.warning("Skipping Biatec app %s: pool asset state is missing", app_id)
                    continue
                if (int(state_a), int(state_b)) != (record["asset_a"], record["asset_b"]):
                    log.warning("Skipping Biatec app %s: provider registry and pool state disagree", app_id)
                    continue
            except (httpx.HTTPError, KeyError, TypeError):
                log.exception("Could not read Biatec pool app %s; skipping", app_id)
                continue

            # A pool listed on Algod but not yet visible in Indexer must be retried.
            # Let the watcher keep its round cursor unchanged rather than lose this event.
            indexed = await self.indexer.get_application(app_id)
            created_round = int(indexed.get("created-at-round", 0))
            if created_round <= int(since_round):
                continue
            found.append({**record, "protocol": self.name, "created_round": created_round,
                "evidence": "Biatec provider fc registry + matching pool app global state + Indexer creation round",
                "market_data_verified": False})
        return sorted(found, key=lambda item: (item["created_round"], item["app_id"]))
