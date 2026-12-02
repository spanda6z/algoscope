import base64
import struct

import pytest

from algoscope.dex.biatec import (
    BiatecClammAdapter, application_address, decode_full_config, extract_swap_execution,
)


def _box_name(app_id=9001, asset_a=0, asset_b=123, min_price=1, max_price=99,
              fee=30, lp_token_id=8001, verification_class=1):
    payload = b"fc" + struct.pack(">7Q", app_id, asset_a, asset_b, min_price,
                                  max_price, fee, lp_token_id) + bytes([verification_class])
    return base64.b64encode(payload).decode()


def test_decode_biatec_full_config():
    assert decode_full_config(_box_name()) == {
        "app_id": 9001, "asset_a": 0, "asset_b": 123, "min_price": 1,
        "max_price": 99, "fee": 30, "lp_token_id": 8001, "verification_class": 1,
    }


@pytest.mark.parametrize("name", ["not-base64!", base64.b64encode(b"fcshort").decode(),
                                  base64.b64encode(b"xx" + bytes(57)).decode()])
def test_rejects_malformed_or_unrelated_box_names(name):
    assert decode_full_config(name) is None


class FakeAdapter(BiatecClammAdapter):
    async def _registered_pools(self):
        return [{"app_id": 9001, "asset_a": 0, "asset_b": 123, "min_price": 1,
                 "max_price": 99, "fee": 30, "lp_token_id": 8001, "verification_class": 1}]


class FakeIndexer:
    async def get_application(self, app_id):
        return {"id": app_id, "created-at-round": 500}

    async def get_account_transactions(self, address, min_round):
        return []


@pytest.mark.asyncio
async def test_pool_requires_matching_onchain_state_and_new_creation_round():
    adapter = FakeAdapter("https://algod.invalid", "", FakeIndexer())

    async def fake_algod_get(path, params=None):
        return {"params": {"global-state": [
            {"key": "YQ==", "value": {"type": 2, "uint": 0}},
            {"key": "Yg==", "value": {"type": 2, "uint": 123}},
        ]}}

    adapter._algod_get = fake_algod_get
    results = await adapter.discover_pools(499)
    assert len(results) == 1 and results[0]["app_id"] == 9001
    assert results[0]["created_round"] == 500 and results[0]["market_data_verified"] is False
    assert await adapter.discover_pools(500) == []


@pytest.mark.asyncio
async def test_skips_pool_when_global_state_disagrees_with_provider_box():
    adapter = FakeAdapter("https://algod.invalid", "", FakeIndexer())

    async def fake_algod_get(path, params=None):
        return {"params": {"global-state": [
            {"key": "YQ==", "value": {"type": 2, "uint": 9}},
            {"key": "Yg==", "value": {"type": 2, "uint": 123}},
        ]}}

    adapter._algod_get = fake_algod_get
    assert await adapter.discover_pools(0) == []


@pytest.mark.parametrize("app_id", [1, 9001, 3074197785])
def test_application_address_is_deterministic_and_valid_base32(app_id):
    address = application_address(app_id)
    assert len(address) == 58
    assert address == application_address(app_id)
    assert set(address) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def test_application_address_rejects_invalid_ids():
    with pytest.raises(ValueError):
        application_address(0)
    with pytest.raises(ValueError):
        application_address(2**64)


@pytest.mark.asyncio
async def test_pool_escrow_balances_are_raw_chain_units_not_tvl():
    class BalanceIndexer(FakeIndexer):
        async def get_asset(self, asset_id):
            return {"params": {"decimals": 4}}

    adapter = BiatecClammAdapter("https://algod.invalid", "", BalanceIndexer())

    async def fake_algod_get(path, params=None):
        return {"account": {"amount": 2_500_000,
                            "assets": [{"asset-id": 123, "amount": 987654}]}}

    adapter._algod_get = fake_algod_get
    result = await adapter.get_pool_escrow_balances({"app_id": 9001, "asset_a": 0, "asset_b": 123})
    assert result["escrow_balance_a"]["raw_amount"] == 2_500_000
    assert result["escrow_balance_b"]["raw_amount"] == 987654
    assert result["balance_is_usd_tvl"] is False


def test_extract_swap_execution_requires_atomic_group_and_inner_output():
    group = "GROUPHASH"
    app_call = {
        "group": group, "sender": "TRADER",
        "inner-txns": [{
            "tx-type": "axfer", "sender": "POOL",
            "asset-transfer-transaction": {"asset-id": 123, "amount": 765, "receiver": "TRADER"},
        }],
    }
    members = [{
        "group": group, "tx-type": "axfer", "sender": "TRADER",
        "asset-transfer-transaction": {"asset-id": 0, "amount": 1000, "receiver": "POOL"},
    }]
    result = extract_swap_execution(app_call, {"app_id": 9001, "asset_a": 0, "asset_b": 123},
                                    "POOL", members)
    assert result == {
        "input_asset_id": 0, "input_amount": 1000, "output_asset_id": 123,
        "output_amount": 765, "amounts_verified": True,
        "execution_evidence": "Matched atomic-group input transfer and pool inner output transfer",
    }


def test_extract_swap_execution_rejects_missing_or_ambiguous_group_input():
    app_call = {"group": "G", "sender": "TRADER", "inner-txns": []}
    assert extract_swap_execution(app_call, {"app_id": 9001, "asset_a": 0, "asset_b": 123},
                                  "POOL", []) is None


@pytest.mark.asyncio
async def test_discover_swaps_only_publishes_verified_amounts_when_transfers_match():
    class SwapIndexer(FakeIndexer):
        async def get_application_transactions(self, app_id, min_round):
            return [{
                "id": "SWAP-TX", "group": "G", "confirmed-round": 510,
                "round-time": 1760000000, "sender": "TRADER",
                "application-transaction": {
                    "application-id": 9001,
                    "application-args": [base64.b64encode(bytes.fromhex("2013349e")).decode()],
                },
                "inner-txns": [{
                    "tx-type": "axfer", "sender": application_address(9001),
                    "asset-transfer-transaction": {"asset-id": 123, "amount": 765,
                                                   "receiver": "TRADER"},
                }],
            }]

        async def get_account_transactions(self, address, min_round):
            return [{
                "group": "G", "tx-type": "pay", "sender": "TRADER",
                "payment-transaction": {"amount": 1000, "receiver": address},
            }]

    adapter = BiatecClammAdapter("https://algod.invalid", "", SwapIndexer())
    events = await adapter.discover_swaps({"app_id": 9001, "asset_a": 0, "asset_b": 123}, 500)
    assert len(events) == 1
    assert events[0]["amounts_verified"] is True
    assert events[0]["input_amount"] == 1000
    assert events[0]["output_amount"] == 765


@pytest.mark.asyncio
async def test_discover_swaps_leaves_unmatched_call_unverified():
    class SwapIndexer(FakeIndexer):
        async def get_application_transactions(self, app_id, min_round):
            return [{
                "id": "SWAP-TX", "group": "G", "confirmed-round": 510, "sender": "TRADER",
                "application-transaction": {
                    "application-id": 9001,
                    "application-args": [base64.b64encode(bytes.fromhex("2013349e")).decode()],
                },
            }]

        async def get_account_transactions(self, address, min_round):
            return []

    adapter = BiatecClammAdapter("https://algod.invalid", "", SwapIndexer())
    events = await adapter.discover_swaps({"app_id": 9001, "asset_a": 0, "asset_b": 123}, 500)
    assert len(events) == 1 and events[0]["amounts_verified"] is False
