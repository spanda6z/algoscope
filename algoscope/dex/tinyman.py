"""Read-only Tinyman V2 pool discovery.

Candidates are accepted only when their addresses are generated from Tinyman's
published V2 LogicSig template and Indexer local state confirms validator opt-in.
"""
import base64
import hashlib
import logging
from typing import Any

import httpx

from .base import DexAdapter

log = logging.getLogger(__name__)

TINYMAN_MAINNET_VALIDATOR_APP_ID = 1002541853
POOL_LOGICSIG_TEMPLATE = "BoAYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgQBbNQA0ADEYEkQxGYEBEkSBAUM="


def pool_address(validator_app_id: int, asset_a_id: int, asset_b_id: int) -> str:
    """Return the canonical V2 pool LogicSig address using Tinyman's SDK template."""
    if not (0 < int(validator_app_id) < 2**64):
        raise ValueError("Validator app ID must be a positive uint64")
    if not (0 <= int(asset_a_id) < 2**64 and 0 <= int(asset_b_id) < 2**64):
        raise ValueError("Asset IDs must be uint64 values")
    if int(asset_a_id) == int(asset_b_id):
        raise ValueError("A pool must contain two different assets")
    program = bytearray(base64.b64decode(POOL_LOGICSIG_TEMPLATE, validate=True))
    program[3:11] = int(validator_app_id).to_bytes(8, "big")
    program[11:19] = max(int(asset_a_id), int(asset_b_id)).to_bytes(8, "big")
    program[19:27] = min(int(asset_a_id), int(asset_b_id)).to_bytes(8, "big")
    public_key = hashlib.new("sha512_256", b"Program" + bytes(program)).digest()
    checksum = hashlib.new("sha512_256", public_key).digest()[-4:]
    return base64.b32encode(public_key + checksum).decode("ascii").rstrip("=")


def decode_local_state(entries: list[dict[str, Any]]) -> dict[str, int]:
    """Decode Tinyman's integer local-state fields, including byte-encoded uints."""
    state: dict[str, int] = {}
    for entry in entries or []:
        try:
            key = base64.b64decode(entry.get("key", ""), validate=True).decode("utf-8")
            value = entry.get("value", {})
            if value.get("type") == 2:
                state[key] = int(value.get("uint", 0))
            elif value.get("type") == 1:
                raw = base64.b64decode(value.get("bytes", ""), validate=True)
                state[key] = int.from_bytes(raw, "big") if raw else 0
        except (ValueError, UnicodeDecodeError, TypeError):
            continue
    return state


class TinymanV2Adapter(DexAdapter):
    """Discover bootstrapped Tinyman V2 pool LogicSig accounts on Algorand mainnet."""

    name = "tinyman_v2"

    def __init__(
        self,
        algod_url: str,
        algod_token: str,
        indexer: Any,
        validator_app_id: int = TINYMAN_MAINNET_VALIDATOR_APP_ID,
        timeout: float = 20.0,
        max_account_pages: int = 100,
    ):
        self.algod_url = algod_url.rstrip("/")
        self.algod_headers = {"X-Algo-API-Token": algod_token} if algod_token else {}
        self.indexer = indexer
        self.validator_app_id = int(validator_app_id)
        self.timeout = timeout
        self.max_account_pages = max(1, int(max_account_pages))

    async def _algod_get(self, path: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout, headers=self.algod_headers) as client:
            response = await client.get(f"{self.algod_url}{path}")
            response.raise_for_status()
            return response.json()

    async def get_latest_round(self) -> int:
        return int((await self._algod_get("/v2/status"))["last-round"])

    async def discover_pools(self, since_round: int) -> list[dict[str, Any]]:
        """Find accounts opted into the validator and validate address/state agreement."""
        accounts = await self.indexer.get_accounts_opted_in_to_app(
            self.validator_app_id, max_pages=self.max_account_pages
        )
        found: dict[str, dict[str, Any]] = {}
        for account in accounts:
            address = str(account.get("address", ""))
            if not address:
                continue
            local = next(
                (item for item in account.get("apps-local-state", [])
                 if int(item.get("id", 0)) == self.validator_app_id),
                None,
            )
            if not local:
                continue
            state = decode_local_state(local.get("key-value", []))
            asset_a = state.get("asset_1_id")
            asset_b = state.get("asset_2_id")
            if asset_a is None or asset_b is None or asset_a == asset_b:
                continue
            try:
                expected = pool_address(self.validator_app_id, asset_a, asset_b)
            except (ValueError, OverflowError):
                continue
            if address != expected:
                log.warning("Skipping Tinyman validator opt-in with non-canonical pool address %s", address)
                continue
            created_round = int(local.get("opted-in-at-round", 0))
            if created_round <= int(since_round):
                continue
            pool_token_id = state.get("pool_token_asset_id", 0)
            if pool_token_id <= 0:
                # An opted-in but not yet bootstrapped account is not a pool launch.
                continue
            found[address] = {
                "protocol": self.name,
                "pool_address": address,
                "validator_app_id": self.validator_app_id,
                "asset_a": min(asset_a, asset_b),
                "asset_b": max(asset_a, asset_b),
                "pool_token_asset_id": pool_token_id,
                "created_round": created_round,
                "total_fee_share": state.get("total_fee_share"),
                "protocol_fee_ratio": state.get("protocol_fee_ratio"),
                "evidence": (
                    "Tinyman V2 official LogicSig template address matches account; "
                    "Indexer confirms validator opt-in and initialized pool token state"
                ),
                "market_data_verified": False,
            }
        return sorted(found.values(), key=lambda item: (item["created_round"], item["pool_address"]))

    async def discover_swaps(self, pool: dict[str, Any], since_round: int) -> list[dict[str, Any]]:
        """Swap decoding remains disabled pending strict V2 atomic-group validation."""
        return []
