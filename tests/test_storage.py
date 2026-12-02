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
