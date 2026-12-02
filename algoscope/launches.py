import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from .algorand import AlgorandIndexer
from .storage import Storage

log = logging.getLogger(__name__)
Publish = Callable[[dict[str, Any]], Awaitable[None]]


class AssetLaunchWatcher:
    """Polls Indexer asset IDs for newly indexed ASAs. DEX pool events are separate."""

    def __init__(self, indexer: AlgorandIndexer, storage: Storage, publish: Publish, interval: int):
        self.indexer = indexer
        self.storage = storage
        self.publish = publish
        self.interval = interval
        self._stopping = False

    async def run(self) -> None:
        # First boot starts near the current network head to avoid replaying all historic ASAs.
        # Set ALGOSCOPE_ASSET_START_ID to override this behavior in a future backfill mode.
        cursor = self.storage.get_setting("asset_cursor")
        if cursor is None:
            try:
                latest = await self.indexer.get_latest_asset_id()
                cursor = str(latest)
                self.storage.set_setting("asset_cursor", cursor)
                log.info("Initialized ASA watcher at asset ID %s", cursor)
            except Exception:
                log.exception("Could not initialize ASA watcher; retrying")
                cursor = "0"

        while not self._stopping:
            try:
                assets, highest = await self.indexer.get_new_assets(int(cursor) + 1)
                for asset in assets:
                    params = asset.get("params", {})
                    asset_id = int(asset.get("index", 0))
                    created = {
                        "asset_id": asset_id,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "creator": params.get("creator", ""),
                        "name": params.get("name", "Unknown"),
                        "unit_name": params.get("unit-name", ""),
                    }
                    if self.storage.save_detected_asset(created):
                        await self.publish(created)
                        self.storage.mark_announced(asset_id)
                if highest >= int(cursor):
                    cursor = str(highest)
                    self.storage.set_setting("asset_cursor", cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ASA launch polling failed")
            await asyncio.sleep(self.interval)

    def stop(self) -> None:
        self._stopping = True
