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
        cursor = self.storage.get_setting("asset_cursor")
        while cursor is None and not self._stopping:
            try:
                # Start at the current creation head: do not replay historic ASAs to the channel.
                latest = await self.indexer.get_latest_asset_id()
                cursor = str(latest)
                self.storage.set_setting("asset_cursor", cursor)
                log.info("Initialized ASA watcher at asset ID %s", cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not initialize ASA watcher; retrying without advancing cursor")
                await asyncio.sleep(self.interval)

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
                    self.storage.save_detected_asset(created)

                # Retry failed channel posts on the next cycle instead of losing announcements.
                for pending in self.storage.get_unannounced_assets():
                    await self.publish(pending)
                    self.storage.mark_announced(int(pending["asset_id"]))

                if highest >= int(cursor):
                    cursor = str(highest)
                    self.storage.set_setting("asset_cursor", cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ASA launch polling or announcement failed")
            await asyncio.sleep(self.interval)

    def stop(self) -> None:
        self._stopping = True


class BiatecPoolWatcher:
    """Poll Biatec's on-chain registry and queue verified pool-creation alerts."""

    def __init__(self, adapter, storage: Storage, publish: Publish, interval: int):
        self.adapter = adapter
        self.storage = storage
        self.publish = publish
        self.interval = interval
        self._stopping = False

    async def run(self) -> None:
        cursor = self.storage.get_setting("biatec_pool_cursor")
        while cursor is None and not self._stopping:
            try:
                latest = await self.adapter.get_latest_round()
                cursor = str(latest)
                self.storage.set_setting("biatec_pool_cursor", cursor)
                log.info("Initialized Biatec pool watcher at round %s", cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not initialize Biatec pool watcher; retrying")
                await asyncio.sleep(self.interval)

        while not self._stopping:
            try:
                pools = await self.adapter.discover_pools(int(cursor))
                for pool in pools:
                    self.storage.save_detected_pool(pool)

                # Persist first, then publish: failed Telegram sends remain queued.
                for pending in self.storage.get_unannounced_pools():
                    await self.publish(pending)
                    self.storage.mark_pool_announced(int(pending["app_id"]))

                latest = await self.adapter.get_latest_round()
                if latest >= int(cursor):
                    cursor = str(latest)
                    self.storage.set_setting("biatec_pool_cursor", cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Biatec pool discovery or announcement failed")
            await asyncio.sleep(self.interval)

    def stop(self) -> None:
        self._stopping = True
