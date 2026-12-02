from algoscope.storage import Storage


def test_watchlist_and_announcement_queue(tmp_path):
    store = Storage(str(tmp_path / "algoscope.db"))
    store.add_watch(123)
    assert store.get_watchlist() == [123]

    asset = {
        "asset_id": 456,
        "created_at": "2026-01-01T00:00:00+00:00",
        "creator": "CREATOR",
        "name": "Example",
        "unit_name": "EX",
    }
    assert store.save_detected_asset(asset) is True
    assert store.save_detected_asset(asset) is False
    assert [row["asset_id"] for row in store.get_unannounced_assets()] == [456]

    store.mark_announced(456)
    assert store.get_unannounced_assets() == []


def test_detected_pool_queue_is_idempotent_and_retryable(tmp_path):
    store = Storage(str(tmp_path / "algoscope.db"))
    pool = {
        "app_id": 9001, "protocol": "biatec_clamm", "created_round": 500,
        "asset_a": 0, "asset_b": 123, "lp_token_id": 8001,
        "fee": 30, "verification_class": 1,
    }
    assert store.save_detected_pool(pool) is True
    assert store.save_detected_pool(pool) is False
    pending = store.get_unannounced_pools()
    assert len(pending) == 1
    assert pending[0]["app_id"] == 9001
    assert pending[0]["asset_b"] == 123
    store.mark_pool_announced(9001)
    assert store.get_unannounced_pools() == []


def test_detected_swap_queue_is_idempotent_and_retryable(tmp_path):
    store = Storage(str(tmp_path / "algoscope.db"))
    event = {
        "txid": "SWAP-TX", "pool_app_id": 9001, "confirmed_round": 510,
        "round_time": 1760000000, "sender": "TRADER", "event_type": "swap",
    }
    assert store.save_detected_swap(event) is True
    assert store.save_detected_swap(event) is False
    pending = store.get_unannounced_swaps()
    assert len(pending) == 1
    assert pending[0]["pool_app_id"] == 9001
    assert pending[0]["txid"] == "SWAP-TX"
    store.mark_swap_announced("SWAP-TX")
    assert store.get_unannounced_swaps() == []


def test_detected_pools_are_available_for_activity_monitoring(tmp_path):
    store = Storage(str(tmp_path / "algoscope.db"))
    pool = {
        "app_id": 9001, "protocol": "biatec_clamm", "created_round": 500,
        "asset_a": 0, "asset_b": 123, "lp_token_id": 8001,
        "fee": 30, "verification_class": 1,
    }
    store.save_detected_pool(pool)
    pools = store.get_detected_pools()
    assert len(pools) == 1
    assert pools[0]["app_id"] == 9001
    assert pools[0]["created_round"] == 500
