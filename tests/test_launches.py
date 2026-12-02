import pytest

from algoscope.launches import BiatecPoolWatcher
from algoscope.storage import Storage


POOL = {
    "app_id": 9001,
    "protocol": "biatec_clamm",
    "created_round": 105,
    "asset_a": 0,
    "asset_b": 123,
    "lp_token_id": 8001,
    "fee": 30,
    "verification_class": 1,
}


class FakeAdapter:
    def __init__(self):
        self.discover_calls = []

    async def discover_pools(self, since_round):
        self.discover_calls.append(since_round)
        return [POOL]

    async def get_latest_round(self):
        return 110


@pytest.mark.asyncio
async def test_biatec_watcher_persists_announces_and_advances_cursor(tmp_path):
    storage = Storage(str(tmp_path / "algoscope.db"))
    storage.set_setting("biatec_pool_cursor", "100")
    adapter = FakeAdapter()
    published = []
    watcher = None

    async def publish(pool):
        published.append(pool["app_id"])
        watcher.stop()

    watcher = BiatecPoolWatcher(adapter, storage, publish, interval=0)
    await watcher.run()

    assert adapter.discover_calls == [100]
    assert published == [9001]
    assert storage.get_unannounced_pools() == []
    assert storage.get_setting("biatec_pool_cursor") == "110"


@pytest.mark.asyncio
async def test_biatec_watcher_keeps_failed_announcement_pending_and_cursor_fixed(tmp_path):
    storage = Storage(str(tmp_path / "algoscope.db"))
    storage.set_setting("biatec_pool_cursor", "100")
    adapter = FakeAdapter()
    watcher = None

    async def publish(_pool):
        watcher.stop()
        raise RuntimeError("Telegram send failed")

    watcher = BiatecPoolWatcher(adapter, storage, publish, interval=0)
    await watcher.run()

    pending = storage.get_unannounced_pools()
    assert len(pending) == 1
    assert pending[0]["app_id"] == 9001
    assert storage.get_setting("biatec_pool_cursor") == "100"
