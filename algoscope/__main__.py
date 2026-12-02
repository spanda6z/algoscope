import asyncio
import logging
import os

from dotenv import load_dotenv

from .algorand import AlgorandIndexer
from .bot import AlgoScopeBot
from .config import Settings
from .launches import AssetLaunchWatcher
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
    bot = AlgoScopeBot(
        settings.telegram_bot_token,
        settings.telegram_channel_id,
        settings.telegram_channel_url,
        scanner,
        storage,
        indexer,
    )
    watcher = AssetLaunchWatcher(indexer, storage, bot.publish_launch, settings.launch_poll_interval)
    watcher_task = asyncio.create_task(watcher.run(), name="asa-launch-watcher")
    try:
        await bot.run()
    finally:
        watcher.stop()
        watcher_task.cancel()
        await asyncio.gather(watcher_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
