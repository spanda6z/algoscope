import asyncio
import logging
import os

from dotenv import load_dotenv

from .algorand import AlgorandIndexer
from .bot import AlgoScopeBot
from .config import Settings
from .launches import AssetLaunchWatcher, BiatecPoolWatcher
from .dex.biatec import BiatecClammAdapter
from .scanner import AssetScanner
from .storage import Storage


async def main() -> None:
    load_dotenv()
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is required. Copy .env.example to .env and configure it.")
    if not settings.telegram_channel_id:
        logging.warning("TELEGRAM_CHANNEL_ID is empty; channel announcements will be skipped.")

    storage = Storage(settings.database_path)
    indexer = AlgorandIndexer(settings.indexer_url, settings.indexer_token)
    scanner = AssetScanner(indexer, settings.max_holders_to_display, settings.holder_page_limit)
    dex_adapter = None
    if settings.dex_monitoring_enabled:
        dex_adapter = BiatecClammAdapter(
            settings.algod_url,
            settings.algod_token,
            indexer,
            settings.biatec_pool_provider_app_id,
        )
    bot = AlgoScopeBot(
        settings.telegram_bot_token,
        settings.telegram_channel_id,
        settings.telegram_channel_url,
        scanner,
        storage,
        indexer,
        dex_adapter=dex_adapter,
    )
    watcher = AssetLaunchWatcher(indexer, storage, bot.publish_launch, settings.launch_poll_interval)
    watcher_task = asyncio.create_task(watcher.run(), name="asa-launch-watcher")
    dex_watcher = None
    dex_task = None
    if settings.dex_monitoring_enabled:
        dex_watcher = BiatecPoolWatcher(
            dex_adapter, storage, bot.publish_dex_pool, settings.launch_poll_interval,
            publish_swap=bot.publish_dex_swap,
        )
        dex_task = asyncio.create_task(dex_watcher.run(), name="biatec-pool-watcher")
        logging.info("Biatec DEX pool monitoring is enabled")
    else:
        logging.info("DEX monitoring disabled; set DEX_MONITORING_ENABLED=true to enable Biatec pool alerts")
    try:
        await bot.run()
    finally:
        watcher.stop()
        watcher_task.cancel()
        if dex_watcher is not None:
            dex_watcher.stop()
        if dex_task is not None:
            dex_task.cancel()
        await asyncio.gather(
            watcher_task, *( [dex_task] if dex_task is not None else [] ),
            return_exceptions=True,
        )


if __name__ == "__main__":
    asyncio.run(main())
