import base64
import struct

import pytest

from algoscope.dex.pact import PactPoolAdapter, decode_factory_pool_box, decode_pool_config


def _factory_box(app_id=9001, asset_a=0, asset_b=123, fee_bps=30, version=1):
    name = base64.b64encode(struct.pack(">4Q", asset_a, asset_b, fee_bps, version)).decode()
    value = base64.b64encode(app_id.to_bytes(8, "big")).decode()
    return name, value


def _global_state(asset_a=0, asset_b=123, fee_bps=30):
    raw = struct.pack(">3Q", asset_a, asset_b, fee_bps)
    return [{
        "key": base64.b64encode(b"CONFIG").decode(),
        "value": {"type": 1, "bytes": base64.b64encode(raw).decode()},
    }]


def test_decode_pact_factory_box():
    name, value = _factory_box()
    assert decode_factory_pool_box(name, value) == {
        "app_id": 9001, "asset_a": 0, "asset_b": 123, "fee_bps": 30, "version": 1,
    }


@pytest.mark.parametrize("name,value", [
    ("bad!", "bad!"),
    (base64.b64encode(b"short").decode(), base64.b64encode(bytes(8)).decode()),
    (base64.b64encode(struct.pack(">4Q", 123, 0, 30, 1)).decode(),
     base64.b64encode((9001).to_bytes(8, "big")).decode()),
])
def test_rejects_malformed_or_invalid_factory_boxes(name, value):
    assert decode_factory_pool_box(name, value) is None


def test_decode_pact_pool_config():
    assert decode_pool_config(_global_state()) == (0, 123, 30)
    assert decode_pool_config([]) is None


class FakeIndexer:
    async def get_application(self, app_id):
        return {"id": app_id, "created-at-round": 500}


class FakePactAdapter(PactPoolAdapter):
    async def _factory_pools(self, factory_id):
        return [{
            "app_id": 9001, "asset_a": 0, "asset_b": 123,
            "fee_bps": 30, "version": 1, "factory_app_id": factory_id,
        }]


@pytest.mark.asyncio
async def test_pact_pool_requires_factory_and_onchain_config_agreement():
    adapter = FakePactAdapter(
        "https://algod.invalid", "", FakeIndexer(), factory_ids=(100,),
    )

    async def fake_algod_get(path, params=None):
        return {"params": {"global-state": _global_state()}}

    adapter._algod_get = fake_algod_get
    result = await adapter.discover_pools(499)
    assert len(result) == 1
    assert result[0]["app_id"] == 9001
    assert result[0]["protocol"] == "pact"
    assert result[0]["created_round"] == 500
    assert result[0]["market_data_verified"] is False
    assert await adapter.discover_pools(500) == []


@pytest.mark.asyncio
async def test_pact_skips_factory_box_when_pool_state_disagrees():
    adapter = FakePactAdapter(
        "https://algod.invalid", "", FakeIndexer(), factory_ids=(100,),
    )

    async def fake_algod_get(path, params=None):
        return {"params": {"global-state": _global_state(asset_b=999)}}

    adapter._algod_get = fake_algod_get
    assert await adapter.discover_pools(0) == []


@pytest.mark.asyncio
async def test_factory_listing_reads_each_box_value_from_algod():
    name, value = _factory_box()
    adapter = PactPoolAdapter(
        "https://algod.invalid", "", FakeIndexer(), factory_ids=(100,),
    )
    calls = []

    async def fake_algod_get(path, params=None):
        calls.append((path, params))
        if path.endswith("/boxes"):
            return {"round": 700, "boxes": [{"name": name}]}
        if path.endswith("/box"):
            return {"value": value}
        raise AssertionError(path)

    adapter._algod_get = fake_algod_get
    pools = await adapter._factory_pools(100)

    assert pools == [{
        "app_id": 9001, "asset_a": 0, "asset_b": 123,
        "fee_bps": 30, "version": 1, "factory_app_id": 100,
    }]
    assert calls[1][0] == "/v2/applications/100/box"
    assert calls[1][1] == {"name": name}
