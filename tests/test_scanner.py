import pytest

from algoscope.scanner import AssetScanner


class FakeIndexer:
    async def get_asset(self, asset_id):
        return {
            "index": asset_id,
            "params": {
                "name": "Example Token",
                "unit-name": "EXT",
                "decimals": 2,
                "total": 100000,
                "creator": "CREATOR",
                "manager": "",
                "freeze": "",
                "clawback": "",
            },
        }

    async def get_asset_balances(self, asset_id, limit):
        return [
            {"address": "A", "amount": 60000},
            {"address": "B", "amount": 40000},
        ]


@pytest.mark.asyncio
async def test_scanner_formats_supply_and_observed_concentration():
    report = await AssetScanner(FakeIndexer()).scan(77)
    assert report["asset_id"] == 77
    assert report["total"] == "1,000.00"
    assert report["top_holder_concentration_page"] == 100.0
    assert report["top_holders"][0]["address"] == "A"
