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
