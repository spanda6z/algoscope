import html
import logging
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from .algorand import AlgorandIndexer
from .risk import assess_asset
from .scanner import AssetScanner
from .storage import Storage

log = logging.getLogger(__name__)


def _fmt(value: object) -> str:
    return html.escape(str(value if value not in (None, "") else "Unavailable"))


class AlgoScopeBot:
    def __init__(self, token: str, channel_id: str, channel_url: str, scanner: AssetScanner,
                 storage: Storage, indexer: AlgorandIndexer):
        self.token = token
        self.channel_id = channel_id
        self.channel_url = channel_url
        self.scanner = scanner
        self.storage = storage
        self.indexer = indexer
        self.application = Application.builder().token(token).build()
        self.application.add_handler(CommandHandler("start", self.start))
        self.application.add_handler(CommandHandler("help", self.help))
        self.application.add_handler(CommandHandler("status", self.status))
        self.application.add_handler(CommandHandler("scan", self.scan))
        self.application.add_handler(CommandHandler("holders", self.holders))
        self.application.add_handler(CommandHandler("security", self.security))
        self.application.add_handler(CommandHandler("watch", self.watch))
        self.application.add_handler(CommandHandler("unwatch", self.unwatch))
        self.application.add_handler(CommandHandler("watchlist", self.watchlist))
        self.application.add_handler(CommandHandler("new", self.new))

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            "Welcome to AlgoScope — Algorand token intelligence.\n\n"
            "Use /scan <ASA_ID> to inspect an Algorand Standard Asset.\n"
            "Use /help to see all commands."
        )

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            "/scan <ASA_ID> — token report\n"
            "/holders <ASA_ID> — observed top holders\n"
            "/security <ASA_ID> — authority settings\n"
            "/watch <ASA_ID> — add to watchlist\n"
            "/unwatch <ASA_ID> — remove from watchlist\n"
            "/watchlist — list watched assets\n"
            "/new — recently detected ASAs\n"
            "/status — service status"
        )

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            "AlgoScope bot is running. ASA indexer: configured. "
            "DEX pool monitoring: adapter integration is under development."
        )

    async def _asset_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int | None:
        if not context.args or not context.args[0].isdigit() or int(context.args[0]) <= 0:
            await update.effective_message.reply_text("Usage: /scan <numeric_ASA_ID>")
            return None
        return int(context.args[0])

    async def scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is None:
            return
        try:
            report = await self.scanner.scan(asset_id)
            flags = assess_asset(report)
            text = (
                f"<b>{_fmt(report['name'])} ({_fmt(report['unit_name'])})</b>\n"
                f"ASA ID: <code>{asset_id}</code>\n"
                f"Creator: <code>{_fmt(report['creator'])}</code>\n"
                f"Total supply: {_fmt(report['total'])}\n"
                f"Decimals: {_fmt(report['decimals'])}\n"
                f"Observed balance accounts (one page): {_fmt(report['holder_page_count'])}\n"
                f"Top-holder concentration (observed page): "
                f"{_fmt(round(report['top_holder_concentration_page'], 2) if report['top_holder_concentration_page'] is not None else 'Unavailable')}%\n\n"
                f"<b>Risk indicators</b>\n" + "\n".join(f"• {_fmt(flag)}" for flag in flags) +
                f"\n\n<i>{_fmt(report['holder_data_note'])}</i>"
            )
            await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        except Exception as exc:
            log.exception("ASA scan failed for %s", asset_id)
            await update.effective_message.reply_text(f"Could not scan ASA {asset_id}: {_fmt(exc)}")

    async def holders(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is None:
            return
        try:
            report = await self.scanner.scan(asset_id)
            lines = [f"<b>Observed holders — ASA {asset_id}</b>"]
            for i, holder in enumerate(report["top_holders"], 1):
                lines.append(f"{i}. <code>{_fmt(holder['address'])}</code> — {_fmt(holder['amount'])} ({holder['percentage_of_observed']:.2f}% of observed balances)")
            lines.append("\n<i>One Indexer page only; not a complete holder ranking.</i>")
            await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception as exc:
            log.exception("Holder lookup failed")
            await update.effective_message.reply_text(f"Holder lookup failed: {_fmt(exc)}")

    async def security(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is None:
            return
        try:
            report = await self.scanner.scan(asset_id)
            lines = [f"<b>ASA {asset_id} authority settings</b>"]
            for label in ("manager", "reserve", "freeze", "clawback"):
                lines.append(f"{label.title()}: <code>{_fmt(report[label])}</code>")
            lines.append(f"Default frozen: {_fmt(report['default_frozen'])}")
            await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception as exc:
            log.exception("Security lookup failed")
            await update.effective_message.reply_text(f"Security lookup failed: {_fmt(exc)}")

    async def watch(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is not None:
            self.storage.add_watch(asset_id)
            await update.effective_message.reply_text(f"Added ASA {asset_id} to your watchlist.")

    async def unwatch(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is not None:
            self.storage.remove_watch(asset_id)
            await update.effective_message.reply_text(f"Removed ASA {asset_id} from your watchlist.")

    async def watchlist(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        items = self.storage.get_watchlist()
        await update.effective_message.reply_text(
            "Your watchlist: " + (", ".join(map(str, items)) if items else "empty")
        )

    async def new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        items = self.storage.get_recent_assets()
        if not items:
            await update.effective_message.reply_text("No new ASA launches have been recorded yet.")
            return
        lines = ["<b>Recently detected ASAs</b>"]
        for item in items:
            lines.append(f"• {_fmt(item['name'])} ({_fmt(item['unit_name'])}) — <code>{item['asset_id']}</code>")
        await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def publish_launch(self, asset: dict) -> None:
        if not self.channel_id:
            log.warning("Telegram channel not configured; launch announcement skipped")
            return
        name = _fmt(asset.get("name"))
        unit = _fmt(asset.get("unit_name"))
        text = (
            f"🚀 <b>New Algorand ASA detected</b>\n\n"
            f"<b>{name} ({unit})</b>\n"
            f"ASA ID: <code>{asset['asset_id']}</code>\n"
            f"Creator: <code>{_fmt(asset.get('creator'))}</code>\n"
            f"Risk label: <b>UNASSESSED</b> — initial ASA discovery only. "
            f"DEX pool and liquidity have not yet been verified.\n\n"
            f"Scan: /scan {asset['asset_id']}"
        )
        await self.application.bot.send_message(
            chat_id=self.channel_id, text=text, parse_mode=ParseMode.HTML,
            disable_web_page_preview=True
        )

    async def run(self) -> None:
        await self.application.initialize()
        await self.application.updater.start_polling()
        await self.application.start()
        log.info("AlgoScope Telegram bot started")
        try:
            import asyncio
            await asyncio.Event().wait()
        finally:
            await self.application.updater.stop()
            await self.application.stop()
            await self.application.shutdown()
