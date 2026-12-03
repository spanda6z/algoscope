import pytest

from algoscope.launches import BiatecPoolWatcher
from algoscope.storage import Storage


class ExistingPoolAdapter:
    name = "biatec_clamm"
    async def get_latest_round(self):
        return 9000

    async def discover_pools(self, since_round):
        assert since_round == 0
        return [{
            "app_id": 9001, "protocol": "biatec_clamm", "created_round": 400,
            "asset_a": 0, "asset_b": 123, "lp_token_id": 8001,
            "fee": 30, "verification_class": 1,
        }]


@pytest.mark.asyncio
async def test_fresh_watcher_enrols_existing_pools_without_replaying_old_events(tmp_path):
    storage = Storage(str(tmp_path / "algoscope.db"))
    published = []
    watcher = BiatecPoolWatcher(
        ExistingPoolAdapter(), storage, lambda event: _append(published, event), 60,
        publish_swap=lambda event: _append(published, event),
    )

    cursor = await watcher._initialize_pool_monitoring()

    assert cursor == "9000"
    assert storage.get_setting("biatec_clamm_pool_cursor") == "9000"
    assert storage.get_setting("biatec_clamm_swap_cursor_9001") == "9000"
    assert len(storage.get_detected_pools()) == 1
    assert storage.get_unannounced_pools() == []
    assert published == []


async def _append(target, value):
    target.append(value)


@pytest.mark.asyncio
async def test_swap_watcher_only_polls_its_own_protocol(tmp_path):
    class Adapter:
        name = "biatec_clamm"

        def __init__(self):
            self.seen = []

        async def discover_swaps(self, pool, since_round):
            self.seen.append(pool["protocol"])
            return []

        async def get_latest_round(self):
            return 1000

    storage = Storage(str(tmp_path / "multi-dex.db"))
    storage.save_detected_pool({
        "app_id": 9001, "protocol": "biatec_clamm", "created_round": 400,
        "asset_a": 0, "asset_b": 1,
    })
    storage.save_detected_pool({
        "app_id": 9002, "protocol": "pact", "created_round": 500,
        "asset_a": 0, "asset_b": 2,
    })
    adapter = Adapter()
    watcher = BiatecPoolWatcher(
        adapter, storage, lambda event: _append([], event), 60,
        publish_swap=lambda event: _append([], event),
    )

    await watcher._poll_swaps()

    assert adapter.seen == ["biatec_clamm"]
