from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_channel_id: str
    telegram_channel_url: str
    indexer_url: str
    indexer_token: str
    algod_url: str
    algod_token: str
    biatec_pool_provider_app_id: int
    launch_poll_interval: int
    holder_page_limit: int
    max_holders_to_display: int
    database_path: str
    log_level: str
    dex_monitoring_enabled: bool

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_channel_id=os.getenv("TELEGRAM_CHANNEL_ID", "").strip(),
            telegram_channel_url=os.getenv("TELEGRAM_CHANNEL_URL", "").strip(),
            indexer_url=os.getenv("ALGORAND_INDEXER_URL", "https://mainnet-idx.algonode.cloud").rstrip("/"),
            indexer_token=os.getenv("ALGORAND_INDEXER_TOKEN", "").strip(),
            algod_url=os.getenv("ALGORAND_ALGOD_URL", "https://mainnet-api.algonode.cloud").rstrip("/"),
            algod_token=os.getenv("ALGORAND_ALGOD_TOKEN", "").strip(),
            biatec_pool_provider_app_id=max(1, int(os.getenv("BIATEC_POOL_PROVIDER_APP_ID", "3074197785"))),
            launch_poll_interval=max(15, int(os.getenv("LAUNCH_POLL_INTERVAL_SECONDS", "60"))),
            holder_page_limit=min(1000, max(1, int(os.getenv("HOLDER_PAGE_LIMIT", "1000")))),
            max_holders_to_display=max(1, int(os.getenv("MAX_HOLDERS_TO_DISPLAY", "10"))),
            database_path=os.getenv("DATABASE_PATH", "./data/algoscope.db"),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            dex_monitoring_enabled=os.getenv("DEX_MONITORING_ENABLED", "false").lower() == "true",
        )
