import pytest

from algoscope.launches import BiatecPoolWatcher
from algoscope.storage import Storage


class ExistingPoolAdapter:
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
    assert storage.get_setting("biatec_pool_cursor") == "9000"
    assert storage.get_setting("biatec_swap_cursor_9001") == "9000"
    assert len(storage.get_detected_pools()) == 1
    assert storage.get_unannounced_pools() == []
    assert published == []


async def _append(target, value):
    target.append(value)
