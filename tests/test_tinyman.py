import base64

import pytest

from algoscope.dex.tinyman import (
    TINYMAN_MAINNET_VALIDATOR_APP_ID,
    TinymanV2Adapter,
    decode_local_state,
    pool_address,
)
from algoscope.storage import Storage


def _state(asset_a=0, asset_b=123, pool_token=456):
    values = {
        "asset_1_id": max(asset_a, asset_b),
        "asset_2_id": min(asset_a, asset_b),
        "pool_token_asset_id": pool_token,
        "total_fee_share": 30,
        "protocol_fee_ratio": 6,
    }
    return [
        {
            "key": base64.b64encode(key.encode()).decode(),
            "value": {"type": 2, "uint": value},
        }
        for key, value in values.items()
    ]


def test_pool_address_matches_official_tinyman_v2_template_vector():
    expected = "Q7KI7R4OCK4VMSV4EXZGHIQXIRMRHMUUTQR7ARQV6NWQ3ZL6CTJXSWHQMQ"
    assert pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 0, 123) == expected
    assert pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 123, 0) == expected


def test_pool_address_rejects_invalid_asset_pair():
    with pytest.raises(ValueError):
        pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 7, 7)


def test_decode_local_state_supports_uint_and_byte_values():
    entries = _state()
    entries.append({
        "key": base64.b64encode(b"extra").decode(),
        "value": {"type": 1, "bytes": base64.b64encode((99).to_bytes(8, "big")).decode()},
    })
    assert decode_local_state(entries)["extra"] == 99
    assert decode_local_state(entries)["asset_1_id"] == 123


class FakeIndexer:
    def __init__(self, accounts):
        self.accounts = accounts

    async def get_accounts_opted_in_to_app(self, app_id, max_pages=100):
        return self.accounts


@pytest.mark.asyncio
async def test_discovery_requires_canonical_address_and_initialized_pool_state():
    address = pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 0, 123)
    accounts = [
        {
            "address": address,
            "apps-local-state": [{
                "id": TINYMAN_MAINNET_VALIDATOR_APP_ID,
                "opted-in-at-round": 500,
                "key-value": _state(),
            }],
        },
        {
            "address": "NOT_A_CANONICAL_POOL",
            "apps-local-state": [{
                "id": TINYMAN_MAINNET_VALIDATOR_APP_ID,
                "opted-in-at-round": 501,
                "key-value": _state(),
            }],
        },
        {
            "address": pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 0, 124),
            "apps-local-state": [{
                "id": TINYMAN_MAINNET_VALIDATOR_APP_ID,
                "opted-in-at-round": 502,
                "key-value": _state(asset_b=124, pool_token=0),
            }],
        },
    ]
    adapter = TinymanV2Adapter(
        "https://algod.invalid", "", FakeIndexer(accounts),
    )
    pools = await adapter.discover_pools(499)
    assert len(pools) == 1
    assert pools[0]["pool_address"] == address
    assert pools[0]["asset_a"] == 0
    assert pools[0]["asset_b"] == 123
    assert pools[0]["pool_token_asset_id"] == 456
    assert pools[0]["created_round"] == 500
    assert await adapter.discover_pools(500) == []


def test_tinyman_storage_uses_address_key_not_fake_app_id(tmp_path):
    storage = Storage(str(tmp_path / "algoscope.db"))
    pool = {
        "protocol": "tinyman_v2",
        "pool_address": "POOL_ADDRESS",
        "created_round": 500,
        "asset_a": 0,
        "asset_b": 123,
    }
    assert storage.save_detected_tinyman_pool(pool) is True
    assert storage.save_detected_tinyman_pool(pool) is False
    pending = storage.get_unannounced_tinyman_pools()
    assert len(pending) == 1
    assert pending[0]["pool_address"] == "POOL_ADDRESS"
    storage.mark_tinyman_pool_announced("POOL_ADDRESS")
    assert storage.get_unannounced_tinyman_pools() == []



def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode()


@pytest.mark.asyncio
async def test_tinyman_swap_requires_validator_call_group_input_and_inner_output():
    address = pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 0, 123)
    group = "GROUP_HASH"
    sender = "TRADER_ADDRESS"
    app_call = {
        "id": "SWAP_TX_ID",
        "tx-type": "appl",
        "sender": sender,
        "group": group,
        "confirmed-round": 700,
        "round-time": 123456,
        "application-transaction": {
            "application-id": TINYMAN_MAINNET_VALIDATOR_APP_ID,
            "on-completion": "noop",
            "application-args": [_b64(b"swap"), _b64(b"fixed-input"), _b64((1).to_bytes(8, "big"))],
            "accounts": [address],
            "foreign-assets": [0, 123],
        },
        "inner-txns": [{
            "tx-type": "axfer",
            "sender": address,
            "asset-transfer-transaction": {
                "asset-id": 123, "amount": 990, "receiver": sender,
            },
        }],
    }
    input_txn = {
        "tx-type": "pay",
        "sender": sender,
        "group": group,
        "payment-transaction": {"receiver": address, "amount": 1000},
    }

    class SwapIndexer(FakeIndexer):
        async def get_application_transactions(self, app_id, min_round):
            assert app_id == TINYMAN_MAINNET_VALIDATOR_APP_ID
            assert min_round == 700
            return [app_call]

        async def get_account_transactions(self, pool_address_arg, min_round):
            assert pool_address_arg == address
            assert min_round == 700
            return [input_txn]

    adapter = TinymanV2Adapter("https://algod.invalid", "", SwapIndexer([]))
    pool = {
        "pool_address": address, "asset_a": 0, "asset_b": 123,
    }
    events = await adapter.discover_swaps(pool, 699)
    assert len(events) == 1
    event = events[0]
    assert event["txid"] == "SWAP_TX_ID"
    assert event["input_asset_id"] == 0
    assert event["input_amount"] == 1000
    assert event["output_asset_id"] == 123
    assert event["output_amount"] == 990
    assert event["amounts_verified"] is True


@pytest.mark.asyncio
async def test_tinyman_swap_rejects_wrong_pool_and_ambiguous_input():
    address = pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 0, 123)
    sender = "TRADER_ADDRESS"
    group = "GROUP_HASH"
    app_call = {
        "id": "SWAP_TX_ID", "tx-type": "appl", "sender": sender,
        "group": group, "confirmed-round": 800,
        "application-transaction": {
            "application-id": TINYMAN_MAINNET_VALIDATOR_APP_ID,
            "on-completion": "noop",
            "application-args": [_b64(b"swap"), _b64(b"fixed-output")],
            "accounts": ["OTHER_POOL"], "foreign-assets": [0, 123],
        },
        "inner-txns": [{
            "tx-type": "axfer", "sender": address,
            "asset-transfer-transaction": {"asset-id": 123, "amount": 500, "receiver": sender},
        }],
    }
    input_txn = {
        "tx-type": "pay", "sender": sender, "group": group,
        "payment-transaction": {"receiver": address, "amount": 600},
    }

    class SwapIndexer(FakeIndexer):
        async def get_application_transactions(self, app_id, min_round):
            return [app_call]

        async def get_account_transactions(self, pool_address_arg, min_round):
            return [input_txn, dict(input_txn)]

    adapter = TinymanV2Adapter("https://algod.invalid", "", SwapIndexer([]))
    assert await adapter.discover_swaps(
        {"pool_address": address, "asset_a": 0, "asset_b": 123}, 799
    ) == []


@pytest.mark.asyncio
async def test_tinyman_swap_storage_and_watcher_publish_durably(tmp_path):
    from algoscope.launches import TinymanPoolWatcher

    storage = Storage(str(tmp_path / "tinyman-swaps.db"))
    pool_address_value = pool_address(TINYMAN_MAINNET_VALIDATOR_APP_ID, 0, 123)
    storage.save_detected_tinyman_pool({
        "protocol": "tinyman_v2",
        "pool_address": pool_address_value,
        "created_round": 400,
        "asset_a": 0,
        "asset_b": 123,
    })
    event = {
        "protocol": "tinyman_v2",
        "pool_address": pool_address_value,
        "txid": "TINYSWAPTX",
        "confirmed_round": 501,
        "sender": "TRADER",
        "input_asset_id": 0,
        "input_amount": 1000,
        "output_asset_id": 123,
        "output_amount": 990,
        "amounts_verified": True,
    }
    assert storage.save_detected_tinyman_swap(event) is True
    assert storage.save_detected_tinyman_swap(event) is False
    assert storage.get_unannounced_tinyman_swaps()[0]["txid"] == "TINYSWAPTX"

    class Adapter:
        name = "tinyman_v2"

        async def get_latest_round(self):
            return 600

        async def discover_swaps(self, pool, since_round):
            assert pool["pool_address"] == pool_address_value
            assert since_round == 400
            return [event]

    published = []

    async def publish(value):
        published.append(value)

    watcher = TinymanPoolWatcher(
        Adapter(), storage, publish, 60, publish_swap=publish,
    )
    storage.set_setting(f"tinyman_v2_swap_cursor_{pool_address_value}", "400")
    await watcher._poll_swaps()

    assert len(published) == 1
    assert published[0]["txid"] == "TINYSWAPTX"
    assert storage.get_unannounced_tinyman_swaps() == []
    assert storage.get_setting(f"tinyman_v2_swap_cursor_{pool_address_value}") == "600"
