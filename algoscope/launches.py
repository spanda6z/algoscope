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

    def __init__(self, adapter, storage: Storage, publish: Publish, interval: int,
                 publish_swap: Publish | None = None):
        self.adapter = adapter
        self.storage = storage
        self.publish = publish
        self.publish_swap = publish_swap
        self.interval = interval
        self._stopping = False

    async def _poll_swaps(self) -> None:
        if self.publish_swap is None:
            return
        for pool in self.storage.get_detected_pools():
            if pool.get("protocol") != self.adapter.name:
                continue
            app_id = int(pool["app_id"])
            key = f"{self.adapter.name}_swap_cursor_{app_id}"
            cursor = self.storage.get_setting(key)
            if cursor is None:
                cursor = str(max(0, int(pool["created_round"]) - 1))
            events = await self.adapter.discover_swaps(pool, int(cursor))
            for event in events:
                self.storage.save_detected_swap(event)
            # Publish durable pending events before moving the per-pool cursor.
            for pending in self.storage.get_unannounced_swaps():
                if int(pending["pool_app_id"]) != app_id:
                    continue
                await self.publish_swap(pending)
                self.storage.mark_swap_announced(str(pending["txid"]))
            latest = await self.adapter.get_latest_round()
            if latest >= int(cursor):
                self.storage.set_setting(key, str(latest))

    async def _initialize_pool_monitoring(self) -> str:
        """Seed existing pools without replaying historic launches or swaps."""
        latest = await self.adapter.get_latest_round()
        # On a fresh database, existing pools must be enrolled for future swap
        # monitoring. Their historical creation alerts and swaps are not replayed.
        existing_pools = await self.adapter.discover_pools(0)
        for pool in existing_pools:
            app_id = int(pool["app_id"])
            inserted = self.storage.save_detected_pool(pool)
            if inserted:
                self.storage.mark_pool_announced(app_id)
            swap_cursor_key = f"{self.adapter.name}_swap_cursor_{app_id}"
            if self.storage.get_setting(swap_cursor_key) is None:
                self.storage.set_setting(swap_cursor_key, str(latest))
        cursor = str(latest)
        self.storage.set_setting(f"{self.adapter.name}_pool_cursor", cursor)
        log.info("Initialized %s watcher at round %s with %s existing pools enrolled",
                 self.adapter.name,
                 latest, len(existing_pools))
        return cursor

    async def run(self) -> None:
        cursor = self.storage.get_setting(f"{self.adapter.name}_pool_cursor")
        while cursor is None and not self._stopping:
            try:
                cursor = await self._initialize_pool_monitoring()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not initialize %s pool watcher; retrying", self.adapter.name)
                await asyncio.sleep(self.interval)

        while not self._stopping:
            try:
                pools = await self.adapter.discover_pools(int(cursor))
                for pool in pools:
                    self.storage.save_detected_pool(pool)

                # Persist first, then publish: failed Telegram sends remain queued.
                for pending in self.storage.get_unannounced_pools():
                    if pending.get("protocol") != self.adapter.name:
                        continue
                    await self.publish(pending)
                    self.storage.mark_pool_announced(int(pending["app_id"]))

                await self._poll_swaps()

                latest = await self.adapter.get_latest_round()
                if latest >= int(cursor):
                    cursor = str(latest)
                    self.storage.set_setting(f"{self.adapter.name}_pool_cursor", cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s pool discovery or announcement failed", self.adapter.name)
            await asyncio.sleep(self.interval)

    def stop(self) -> None:
        self._stopping = True



class TinymanPoolWatcher:
    """Poll Tinyman V2 pool launches and strictly verified swap executions."""

    def __init__(self, adapter, storage: Storage, publish: Publish, interval: int,
                 publish_swap: Publish | None = None):
        self.adapter = adapter
        self.storage = storage
        self.publish = publish
        self.publish_swap = publish_swap
        self.interval = interval
        self._stopping = False

    async def _initialize(self) -> str:
        latest = await self.adapter.get_latest_round()
        existing = await self.adapter.discover_pools(0)
        for pool in existing:
            self.storage.save_detected_tinyman_pool(pool)
            # Existing pools are enrolled without replaying historical launch alerts.
            if int(pool["created_round"]) <= latest:
                self.storage.mark_tinyman_pool_announced(pool["pool_address"])
            swap_key = f"{self.adapter.name}_swap_cursor_{pool['pool_address']}"
            if self.storage.get_setting(swap_key) is None:
                initial_cursor = latest if int(pool["created_round"]) <= latest else int(pool["created_round"]) - 1
                self.storage.set_setting(swap_key, str(initial_cursor))
        cursor = str(latest)
        self.storage.set_setting(f"{self.adapter.name}_pool_cursor", cursor)
        log.info("Initialized %s watcher at round %s with %s existing pools enrolled",
                 self.adapter.name, latest, len(existing))
        return cursor

    async def _poll_swaps(self) -> None:
        if self.publish_swap is None:
            return
        pools = self.storage.get_detected_tinyman_pools()
        for pool in pools:
            address = str(pool["pool_address"])
            key = f"{self.adapter.name}_swap_cursor_{address}"
            cursor = self.storage.get_setting(key)
            if cursor is None:
                cursor = str(max(0, int(pool["created_round"]) - 1))
            events = await self.adapter.discover_swaps(pool, int(cursor))
            for event in events:
                self.storage.save_detected_tinyman_swap(event)
            for pending in self.storage.get_unannounced_tinyman_swaps():
                if str(pending["pool_address"]) != address:
                    continue
                await self.publish_swap(pending)
                self.storage.mark_tinyman_swap_announced(str(pending["txid"]))
            latest = await self.adapter.get_latest_round()
            if latest >= int(cursor):
                self.storage.set_setting(key, str(latest))

    async def run(self) -> None:
        key = f"{self.adapter.name}_pool_cursor"
        cursor = self.storage.get_setting(key)
        while cursor is None and not self._stopping:
            try:
                cursor = await self._initialize()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not initialize %s watcher; retrying", self.adapter.name)
                await asyncio.sleep(self.interval)

        while not self._stopping:
            try:
                for pool in await self.adapter.discover_pools(int(cursor)):
                    self.storage.save_detected_tinyman_pool(pool)
                for pending in self.storage.get_unannounced_tinyman_pools():
                    await self.publish(pending)
                    self.storage.mark_tinyman_pool_announced(pending["pool_address"])
                await self._poll_swaps()
                latest = await self.adapter.get_latest_round()
                if latest >= int(cursor):
                    cursor = str(latest)
                    self.storage.set_setting(key, cursor)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("%s pool/swap discovery or announcement failed", self.adapter.name)
            await asyncio.sleep(self.interval)

    def stop(self) -> None:
        self._stopping = True
