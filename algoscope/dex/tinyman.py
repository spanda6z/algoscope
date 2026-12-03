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
from .biatec import _inner_transactions, _transfer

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
        self._swap_call_cache_round: int | None = None
        self._swap_call_cache: list[dict[str, Any]] = []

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
        """Detect Tinyman V2 swaps and verify atomic-group input/output execution.

        The validator application call must explicitly name this pool and both pool
        assets. A unique user-to-pool outer transfer and a unique pool-to-user inner
        transfer of the opposite asset are required before amounts are trusted.
        """
        pool_address_value = str(pool["pool_address"])
        asset_a, asset_b = int(pool["asset_a"]), int(pool["asset_b"])
        since_round = int(since_round)
        if self._swap_call_cache_round == since_round:
            app_calls = self._swap_call_cache
        else:
            app_calls = await self.indexer.get_application_transactions(
                self.validator_app_id, since_round + 1
            )
            self._swap_call_cache_round = since_round
            self._swap_call_cache = app_calls

        matching_calls: list[tuple[dict[str, Any], str]] = []
        for txn in app_calls:
            if int(txn.get("confirmed-round", 0)) <= since_round or txn.get("tx-type") != "appl":
                continue
            app = txn.get("application-transaction", {})
            if int(app.get("application-id", 0)) != self.validator_app_id:
                continue
            if app.get("on-completion", "noop") not in ("noop", 0, "0"):
                continue
            args = app.get("application-args", []) or []
            try:
                decoded_args = [base64.b64decode(arg, validate=True) for arg in args]
            except (ValueError, TypeError):
                continue
            if len(decoded_args) < 2 or decoded_args[0] != b"swap":
                continue
            swap_mode = decoded_args[1]
            if swap_mode not in (b"fixed-input", b"fixed-output"):
                continue
            if pool_address_value not in (app.get("accounts", []) or []):
                continue
            foreign_assets = {int(value) for value in (app.get("foreign-assets", []) or [])}
            if not {asset_a, asset_b}.issubset(foreign_assets):
                continue
            matching_calls.append((txn, swap_mode.decode("ascii")))

        if not matching_calls:
            return []
        pool_transactions = await self.indexer.get_account_transactions(
            pool_address_value, since_round + 1
        )
        events: list[dict[str, Any]] = []
        for txn, swap_mode in matching_calls:
            sender = str(txn.get("sender", ""))
            group_id = txn.get("group")
            if not sender or not group_id:
                continue
            incoming = []
            for sibling in pool_transactions:
                if sibling.get("group") != group_id:
                    continue
                transfer = _transfer(sibling)
                if (transfer and transfer["sender"] == sender
                        and transfer["receiver"] == pool_address_value
                        and transfer["asset_id"] in (asset_a, asset_b)
                        and int(transfer["amount"]) > 0):
                    incoming.append(transfer)
            if len(incoming) != 1:
                continue

            input_transfer = incoming[0]
            output_asset_id = asset_b if input_transfer["asset_id"] == asset_a else asset_a
            outputs = []
            for inner in _inner_transactions(txn):
                transfer = _transfer(inner)
                if (transfer and transfer["sender"] == pool_address_value
                        and transfer["receiver"] == sender
                        and transfer["asset_id"] == output_asset_id
                        and int(transfer["amount"]) > 0):
                    outputs.append(transfer)
            if len(outputs) != 1:
                continue

            events.append({
                "event_type": "swap",
                "protocol": self.name,
                "pool_address": pool_address_value,
                "validator_app_id": self.validator_app_id,
                "txid": str(txn.get("id", "")),
                "confirmed_round": int(txn.get("confirmed-round", 0)),
                "round_time": txn.get("round-time"),
                "sender": sender,
                "input_asset_id": int(input_transfer["asset_id"]),
                "input_amount": int(input_transfer["amount"]),
                "output_asset_id": int(outputs[0]["asset_id"]),
                "output_amount": int(outputs[0]["amount"]),
                "amounts_verified": True,
                "swap_mode": swap_mode,
                "evidence": (
                    "Tinyman V2 validator swap call names this pool and both assets; "
                    "unique atomic-group input transfer matches a unique pool inner output"
                ),
            })
        return sorted(events, key=lambda item: (item["confirmed_round"], item["txid"]))
