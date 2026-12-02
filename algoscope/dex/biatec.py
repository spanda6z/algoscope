"""Read-only Biatec CLAMM discovery and execution evidence."""
import base64
import hashlib
import logging
import struct
from typing import Any

import httpx

from .base import DexAdapter

log = logging.getLogger(__name__)


def application_address(app_id: int) -> str:
    """Derive the Algorand application escrow address from its uint64 app ID."""
    if not 0 < int(app_id) < 2**64:
        raise ValueError("Application ID must be a positive uint64")
    public_key = hashlib.new("sha512_256", b"appID" + struct.pack(">Q", int(app_id))).digest()
    checksum = hashlib.new("sha512_256", public_key).digest()[-4:]
    return base64.b32encode(public_key + checksum).decode("ascii").rstrip("=")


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


def _transfer(txn: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize an Algorand payment or ASA transfer into a common shape."""
    if txn.get("tx-type") == "axfer":
        data = txn.get("asset-transfer-transaction", {})
        return {"asset_id": int(data.get("asset-id", -1)),
                "amount": int(data.get("amount", 0)),
                "sender": txn.get("sender", ""),
                "receiver": data.get("receiver", "")}
    if txn.get("tx-type") == "pay":
        data = txn.get("payment-transaction", {})
        return {"asset_id": 0, "amount": int(data.get("amount", 0)),
                "sender": txn.get("sender", ""),
                "receiver": data.get("receiver", "")}
    return None


def _inner_transactions(txn: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten Indexer inner transaction records one level recursively."""
    result: list[dict[str, Any]] = []
    for inner in txn.get("inner-txns", []) or []:
        result.append(inner)
        result.extend(_inner_transactions(inner))
    return result


def extract_swap_execution(app_call: dict[str, Any], pool: dict[str, Any],
                           pool_address: str, group_transactions: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Require a grouped pool input transfer and a matching pool-to-trader output.

    We only emit amounts when the transaction group and inner transfer evidence
    make one unambiguous swap direction. No USD valuation is attempted.
    """
    group_id = app_call.get("group")
    sender = app_call.get("sender", "")
    if not group_id or not sender:
        return None
    pool_app_id = int(pool["app_id"])
    asset_a, asset_b = int(pool["asset_a"]), int(pool["asset_b"])
    candidates: list[dict[str, Any]] = []
    for txn in group_transactions:
        if txn.get("group") != group_id:
            continue
        transfer = _transfer(txn)
        if (transfer and transfer["sender"] == sender and transfer["receiver"] == pool_address
                and transfer["asset_id"] in (asset_a, asset_b) and transfer["amount"] > 0):
            candidates.append(transfer)
    if len(candidates) != 1:
        return None

    incoming = candidates[0]
    output_asset = asset_b if incoming["asset_id"] == asset_a else asset_a
    outputs = []
    for inner in _inner_transactions(app_call):
        transfer = _transfer(inner)
        if (transfer and transfer["sender"] == pool_address and transfer["receiver"] == sender
                and transfer["asset_id"] == output_asset and transfer["amount"] > 0):
            outputs.append(transfer)
    if len(outputs) != 1:
        return None
    return {
        "input_asset_id": incoming["asset_id"],
        "input_amount": incoming["amount"],
        "output_asset_id": outputs[0]["asset_id"],
        "output_amount": outputs[0]["amount"],
        "amounts_verified": True,
        "execution_evidence": "Matched atomic-group input transfer and pool inner output transfer",
    }


class BiatecClammAdapter(DexAdapter):
    """Discover newly registered Biatec CLAMM pools and confirmed swap execution."""
    name = "biatec_clamm"
    SWAP_SELECTOR = bytes.fromhex("2013349e")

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

    async def get_pool_escrow_balances(self, pool: dict[str, Any]) -> dict[str, Any]:
        """Read raw escrow balances only; these are not protocol-adjusted reserves or TVL."""
        app_id = int(pool["app_id"])
        address = application_address(app_id)
        payload = await self._algod_get(f"/v2/accounts/{address}")
        account = payload.get("account")
        if not isinstance(account, dict):
            raise ValueError(f"Algod returned no account data for pool app {app_id}")
        holdings = {int(item["asset-id"]): int(item.get("amount", 0))
                    for item in account.get("assets", []) if "asset-id" in item}

        async def balance(asset_id: int) -> dict[str, Any]:
            if asset_id == 0:
                return {"asset_id": 0, "raw_amount": int(account.get("amount", 0)),
                        "decimals": 6, "unit": "microAlgos"}
            result: dict[str, Any] = {"asset_id": asset_id,
                                      "raw_amount": holdings.get(asset_id, 0),
                                      "unit": "base units"}
            try:
                asset = await self.indexer.get_asset(asset_id)
                result["decimals"] = int(asset.get("params", {}).get("decimals", 0))
            except Exception:
                result["decimals"] = None
            return result

        asset_a, asset_b = int(pool["asset_a"]), int(pool["asset_b"])
        return {"escrow_address": address, "escrow_balance_a": await balance(asset_a),
                "escrow_balance_b": await balance(asset_b),
                "balance_source": "Algod application-account holdings",
                "balance_is_usd_tvl": False}

    async def discover_swaps(self, pool: dict[str, Any], since_round: int) -> list[dict[str, Any]]:
        """Find confirmed swap calls and verify input/output transfers before publishing amounts."""
        app_id = int(pool["app_id"])
        app_calls = await self.indexer.get_application_transactions(app_id, int(since_round) + 1)
        pool_address = application_address(app_id)
        group_transactions = await self.indexer.get_account_transactions(pool_address, int(since_round) + 1)
        events: list[dict[str, Any]] = []
        for txn in app_calls:
            app_call = txn.get("application-transaction", {})
            if int(app_call.get("application-id", 0)) != app_id:
                continue
            args = app_call.get("application-args", [])
            if not args:
                continue
            try:
                selector = base64.b64decode(args[0], validate=True)
            except (ValueError, TypeError):
                continue
            if selector[:4] != self.SWAP_SELECTOR or int(txn.get("confirmed-round", 0)) <= int(since_round):
                continue
            execution = extract_swap_execution(txn, pool, pool_address, group_transactions)
            event = {
                "event_type": "swap", "protocol": self.name, "pool_app_id": app_id,
                "txid": str(txn.get("id", "")),
                "confirmed_round": int(txn.get("confirmed-round", 0)),
                "round_time": txn.get("round-time"), "sender": txn.get("sender", ""),
                "evidence": "Confirmed Biatec CLAMM swap ABI call",
                "amounts_verified": bool(execution),
            }
            if execution:
                event.update(execution)
            else:
                event["execution_evidence"] = "Swap method call detected; grouped input/output transfers were not unambiguously matched"
            events.append(event)
        return sorted(events, key=lambda event: (event["confirmed_round"], event["txid"]))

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
            indexed = await self.indexer.get_application(app_id)
            created_round = int(indexed.get("created-at-round", 0))
            if created_round <= int(since_round):
                continue
            found.append({**record, "protocol": self.name, "created_round": created_round,
                "evidence": "Biatec provider fc registry + matching pool app global state + Indexer creation round",
                "market_data_verified": False})
        return sorted(found, key=lambda item: (item["created_round"], item["app_id"]))
