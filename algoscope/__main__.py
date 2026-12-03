import asyncio
import logging

from dotenv import load_dotenv

from .algorand import AlgorandIndexer
from .bot import AlgoScopeBot
from .config import Settings
from .launches import AssetLaunchWatcher, BiatecPoolWatcher, TinymanPoolWatcher
from .dex.biatec import BiatecClammAdapter
from .dex.pact import PactPoolAdapter
from .dex.tinyman import TinymanV2Adapter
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

    biatec_adapter = None
    if settings.dex_monitoring_enabled:
        biatec_adapter = BiatecClammAdapter(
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
        dex_adapter=biatec_adapter,
    )
    asset_watcher = AssetLaunchWatcher(
        indexer, storage, bot.publish_launch, settings.launch_poll_interval
    )
    watcher_tasks = [
        asyncio.create_task(asset_watcher.run(), name="asa-launch-watcher")
    ]
    dex_watchers = []
    tinyman_watcher = None

    if settings.dex_monitoring_enabled:
        dex_watchers.append((
            BiatecPoolWatcher(
                biatec_adapter, storage, bot.publish_dex_pool,
                settings.launch_poll_interval, publish_swap=bot.publish_dex_swap,
            ),
            "biatec-pool-watcher",
        ))
        pact_adapter = PactPoolAdapter(
            settings.algod_url, settings.algod_token, indexer,
        )
        dex_watchers.append((
            BiatecPoolWatcher(
                pact_adapter, storage, bot.publish_dex_pool,
                settings.launch_poll_interval,
            ),
            "pact-pool-watcher",
        ))
        for dex_watcher, task_name in dex_watchers:
            watcher_tasks.append(asyncio.create_task(dex_watcher.run(), name=task_name))
        tinyman_adapter = TinymanV2Adapter(
            settings.algod_url, settings.algod_token, indexer,
        )
        tinyman_watcher = TinymanPoolWatcher(
            tinyman_adapter, storage, bot.publish_dex_pool,
            settings.launch_poll_interval, publish_swap=bot.publish_dex_swap,
        )
        watcher_tasks.append(asyncio.create_task(
            tinyman_watcher.run(), name="tinyman-v2-pool-watcher"
        ))
        logging.info(
            "DEX pool monitoring enabled for Biatec CLAMM, Pact factory pools, and Tinyman V2 LogicSig pools; "
            "Pact swap alerts remain disabled until its transaction groups are validated; Tinyman V2 swap alerts use verified atomic-group transfers"
        )
    else:
        logging.info(
            "DEX monitoring disabled; set DEX_MONITORING_ENABLED=true to enable "
            "Biatec, Pact, and Tinyman V2 pool alerts"
        )

    try:
        await bot.run()
    finally:
        asset_watcher.stop()
        for dex_watcher, _ in dex_watchers:
            dex_watcher.stop()
        if tinyman_watcher is not None:
            tinyman_watcher.stop()
        for task in watcher_tasks:
            task.cancel()
        await asyncio.gather(*watcher_tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
