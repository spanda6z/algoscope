import html
import logging
import re
from decimal import Decimal

import httpx

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters,
)

from .algorand import AlgorandIndexer
from .risk import assess_asset
from .scanner import AssetScanner
from .storage import Storage

log = logging.getLogger(__name__)


def _fmt(value: object) -> str:
    return html.escape(str(value if value not in (None, "") else "Unavailable"))


def _menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔎 Scan an ASA", callback_data="scan_prompt"),
         InlineKeyboardButton("🆕 New launches", callback_data="new")],
        [InlineKeyboardButton("📋 Watchlist", callback_data="watchlist"),
         InlineKeyboardButton("ℹ️ Status", callback_data="status")],
        [InlineKeyboardButton("❓ Help", callback_data="help")],
    ])


class AlgoScopeBot:
    def __init__(self, token: str, channel_id: str, channel_url: str, scanner: AssetScanner,
                 storage: Storage, indexer: AlgorandIndexer, dex_adapter=None):
        self.token = token
        self.channel_id = channel_id
        self.channel_url = channel_url
        self.scanner = scanner
        self.storage = storage
        self.indexer = indexer
        self.dex_adapter = dex_adapter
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
        self.application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))
        self.application.add_handler(CallbackQueryHandler(self.on_button))

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            "Welcome to AlgoScope — Algorand token intelligence.\n\n"
            "New ASAs are detected and scanned automatically. You do not need to run /scan. "
            "Use the buttons below to explore the bot.",
            reply_markup=_menu(),
        )

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(
            "Choose an action with the buttons below, or use these commands:\n"
            "/scan <ASA_ID> — token report\n"
            "/holders <ASA_ID> — observed top holders\n"
            "/security <ASA_ID> — authority settings\n"
            "/watch <ASA_ID> — add to watchlist\n"
            "/unwatch <ASA_ID> — remove from watchlist\n"
            "/watchlist — list watched assets\n"
            "/new — recently detected ASAs\n"
            "/status — service status",
            reply_markup=_menu(),
        )

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        dex_status = (
            "Biatec CLAMM pool and swap-event monitoring is enabled; transfer amounts are shown "
            "only when the atomic-group evidence is unambiguous."
            if self.dex_adapter is not None else
            "DEX monitoring is disabled."
        )
        await update.effective_message.reply_text(
            "AlgoScope is running. Automatic ASA discovery and token assessment are enabled. "
            + dex_status
            + " USD pricing, market volume and protocol-adjusted liquidity depth are not verified.",
            reply_markup=_menu(),
        )

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        data = query.data or ""
        if data == "scan_prompt":
            await query.message.reply_text("Send the ASA ID you want to inspect. New ASA launches are scanned automatically.")
        elif data == "new":
            await self._send_new(query.message)
        elif data == "watchlist":
            items = self.storage.get_watchlist()
            await query.message.reply_text("Your watchlist: " + (", ".join(map(str, items)) if items else "empty"), reply_markup=_menu())
        elif data == "status":
            dex_status = (
                "Biatec CLAMM pool and swap-event monitoring is enabled."
                if self.dex_adapter is not None else "DEX monitoring is disabled."
            )
            await query.message.reply_text(
                "AlgoScope is running. Automatic ASA discovery is enabled. " + dex_status,
                reply_markup=_menu(),
            )
        elif data == "help":
            await query.message.reply_text("New launches are scanned automatically. You can also send an ASA ID to inspect it, or use /help for commands.", reply_markup=_menu())
        elif data.startswith("scan:"):
            try:
                await self._send_scan(query.message, int(data.split(":", 1)[1]))
            except ValueError:
                await query.message.reply_text("Invalid ASA ID.")
        elif data.startswith("holders:"):
            try:
                await self._send_holders(query.message, int(data.split(":", 1)[1]))
            except ValueError:
                await query.message.reply_text("Invalid ASA ID.")
        elif data.startswith("security:"):
            try:
                await self._send_security(query.message, int(data.split(":", 1)[1]))
            except ValueError:
                await query.message.reply_text("Invalid ASA ID.")

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Automatically scan ASA IDs pasted as plain numbers or labeled text."""
        message = update.effective_message
        raw = (message.text or "").strip()

        # Prefer explicit ASA ID labels when a user pastes a token report or details.
        labeled = re.findall(
            r"(?i)\b(?:ASA\s*ID|asset\s*ID)\s*[:#=]?\s*(\d+)\b",
            raw,
        )
        ids = labeled or ([raw] if raw.isdigit() else [])
        asset_ids = list(dict.fromkeys(int(value) for value in ids if int(value) > 0))

        if not asset_ids:
            await message.reply_text(
                "Paste an Algorand ASA ID (or token details containing “ASA ID: 123”). "
                "I'll scan it automatically—no /scan command needed.",
                reply_markup=_menu(),
            )
            return

        for asset_id in asset_ids:
            try:
                await self._send_scan(message, asset_id)
            except Exception as exc:
                log.exception("Automatic pasted-ASA scan failed for %s", asset_id)
                await message.reply_text(f"Could not scan ASA {asset_id}: {_fmt(exc)}")

    async def _asset_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> int | None:
        if not context.args or not context.args[0].isdigit() or int(context.args[0]) <= 0:
            await update.effective_message.reply_text("Usage: /scan <numeric_ASA_ID>")
            return None
        return int(context.args[0])


    async def _asset_logo_url(self, report: dict) -> str:
        """Resolve an ASA ARC-3/direct image URL, falling back to the supplied AlgoScope banner."""
        fallback = "https://raw.githubusercontent.com/spanda6z/algoscope/main/assets/algoscope-fallback.jpg"
        raw = str(report.get("url") or "").strip()
        if not raw or raw in {"—", "-"}:
            return fallback

        def resolve(uri: str) -> str | None:
            uri = uri.strip().split("#", 1)[0]
            if uri.startswith("ipfs://"):
                return "https://ipfs.io/ipfs/" + uri[7:].lstrip("/")
            if uri.startswith(("https://", "http://")):
                return uri
            return None

        metadata_url = resolve(raw)
        if not metadata_url:
            return fallback
        if raw.lower().endswith(".json") or "arc3" in raw.lower():
            try:
                async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                    response = await client.get(metadata_url)
                    response.raise_for_status()
                    metadata = response.json()
                image_uri = metadata.get("image") if isinstance(metadata, dict) else None
                return resolve(str(image_uri)) if image_uri else fallback
            except Exception:
                log.info("Could not resolve ARC-3 image metadata; using AlgoScope fallback", exc_info=True)
                return fallback
        return metadata_url

    async def _send_scan(self, message, asset_id: int) -> None:
        report = await self.scanner.scan(asset_id)
        flags = assess_asset(report)
        asset_url = f"https://allo.info/asset/{asset_id}"
        creator = str(report.get("creator") or "")
        creator_link = (
            f'<a href="https://allo.info/account/{html.escape(creator, quote=True)}">Creator account</a>'
            if creator and creator != "Unknown" else "Creator"
        )
        concentration = report.get("top_holder_concentration_page")
        concentration_text = f"{concentration:.2f}%" if concentration is not None else "Unavailable"
        caption = (
            f"🔎 <b>AlgoScope token scan</b>\n"
            f"<b>{_fmt(report['name'])} ({_fmt(report['unit_name'])})</b>\n"
            f'<a href="{asset_url}">ASA {asset_id} · View on explorer</a>'
        )
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🌐 Token explorer", url=asset_url),
                InlineKeyboardButton("👥 Holders", callback_data=f"holders:{asset_id}"),
            ],
            [
                InlineKeyboardButton("🛡 Security", callback_data=f"security:{asset_id}"),
                InlineKeyboardButton("📊 Full report", callback_data=f"scan:{asset_id}"),
            ],
        ])
        logo_url = await self._asset_logo_url(report)
        try:
            await message.reply_photo(photo=logo_url, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)
        except Exception:
            log.warning("Token logo could not be sent for ASA %s; retrying with AlgoScope fallback", asset_id, exc_info=True)
            fallback = "https://raw.githubusercontent.com/spanda6z/algoscope/main/assets/algoscope-fallback.jpg"
            if logo_url != fallback:
                await message.reply_photo(photo=fallback, caption=caption, parse_mode=ParseMode.HTML, reply_markup=keyboard)
            else:
                raise

        creator_html = f'<a href="https://allo.info/account/{html.escape(creator, quote=True)}"><code>{_fmt(creator)}</code></a>' if creator and creator != "Unknown" else "Unavailable"
        text = (
            f'<b><a href="{asset_url}">{_fmt(report["name"])} ({_fmt(report["unit_name"])})</a></b>\n'
            f'<b>ASA ID:</b> <a href="{asset_url}"><code>{asset_id}</code></a>\n'
            f'<b>Creator:</b> {creator_html}\n'
            f'<b>Total supply:</b> {_fmt(report["total"])}\n'
            f'<b>Decimals:</b> {_fmt(report["decimals"])}\n'
            f'<b>Observed balance accounts (one page):</b> {_fmt(report["holder_page_count"])}\n'
            f'<b>Top-holder concentration (observed page):</b> {concentration_text}\n\n'
            f"<b>Risk indicators</b>\n" + "\n".join(f"• {_fmt(flag)}" for flag in flags) +
            f"\n\n<i>{_fmt(report['holder_data_note'])}</i>\n"
            "<i>Risk indicators are not a safety certification. DEX liquidity is not verified.</i>"
        )
        await message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True, reply_markup=keyboard)

    async def scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is None:
            return
        try:
            await self._send_scan(update.effective_message, asset_id)
        except Exception as exc:
            log.exception("ASA scan failed for %s", asset_id)
            await update.effective_message.reply_text(f"Could not scan ASA {asset_id}: {_fmt(exc)}")

    async def _send_holders(self, message, asset_id: int) -> None:
        report = await self.scanner.scan(asset_id)
        lines = [f"<b>Observed holders — ASA {asset_id}</b>"]
        for i, holder in enumerate(report["top_holders"], 1):
            address = str(holder.get("address") or "")
            account_link = f"https://allo.info/account/{html.escape(address, quote=True)}"
            lines.append(f'{i}. <a href="{account_link}"><code>{_fmt(address)}</code></a> — {_fmt(holder["amount"])} ({holder["percentage_of_observed"]:.2f}% of observed balances)')
        lines.append("\n<i>One Indexer page only; not a complete holder ranking.</i>")
        await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def holders(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is not None:
            try:
                await self._send_holders(update.effective_message, asset_id)
            except Exception as exc:
                log.exception("Holder lookup failed")
                await update.effective_message.reply_text(f"Holder lookup failed: {_fmt(exc)}")

    async def _send_security(self, message, asset_id: int) -> None:
        report = await self.scanner.scan(asset_id)
        lines = [f"<b>ASA {asset_id} authority settings</b>"]
        for label in ("manager", "reserve", "freeze", "clawback"):
            authority = str(report.get(label) or "")
            if authority and authority not in {"None", "None / renounced"}:
                escaped = html.escape(authority, quote=True)
                value = f'<a href="https://allo.info/account/{escaped}"><code>{_fmt(authority)}</code></a>'
            else:
                value = f"<code>{_fmt(authority or 'None / renounced')}</code>"
            lines.append(f"{label.title()}: {value}")
        lines.append(f"Default frozen: {_fmt(report['default_frozen'])}")
        lines.append(f'<a href="https://allo.info/asset/{asset_id}">View ASA on explorer</a>')
        await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)

    async def security(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is not None:
            try:
                await self._send_security(update.effective_message, asset_id)
            except Exception as exc:
                log.exception("Security lookup failed")
                await update.effective_message.reply_text(f"Security lookup failed: {_fmt(exc)}")

    async def watch(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is not None:
            self.storage.add_watch(asset_id)
            await update.effective_message.reply_text(f"Added ASA {asset_id} to your watchlist.", reply_markup=_menu())

    async def unwatch(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        asset_id = await self._asset_id(update, context)
        if asset_id is not None:
            self.storage.remove_watch(asset_id)
            await update.effective_message.reply_text(f"Removed ASA {asset_id} from your watchlist.", reply_markup=_menu())

    async def watchlist(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        items = self.storage.get_watchlist()
        await update.effective_message.reply_text("Your watchlist: " + (", ".join(map(str, items)) if items else "empty"), reply_markup=_menu())

    async def _send_new(self, message) -> None:
        items = self.storage.get_recent_assets()
        if not items:
            await message.reply_text("No new ASA launches have been recorded yet.", reply_markup=_menu())
            return
        lines = ["<b>Recently detected and auto-scanned ASAs</b>"]
        for item in items:
            lines.append(f"• {_fmt(item['name'])} ({_fmt(item['unit_name'])}) — <code>{item['asset_id']}</code>")
        await message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=_menu())

    async def new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._send_new(update.effective_message)

    async def publish_launch(self, asset: dict) -> None:
        if not self.channel_id:
            raise RuntimeError("TELEGRAM_CHANNEL_ID is not configured; announcement remains queued")
        asset_id = int(asset["asset_id"])
        # Scan every detected ASA before publishing its launch alert.
        report = await self.scanner.scan(asset_id)
        flags = assess_asset(report)
        concentration = report.get("top_holder_concentration_page")
        concentration_text = (
            f"{concentration:.2f}%" if concentration is not None else "Unavailable"
        )
        def authority(key: str) -> str:
            return (
                "🟠 Active" if report.get(key) not in ("None / renounced", "None", "", None)
                else "🟢 Renounced / none"
            )
        risk_text = "\n".join(f"• {_fmt(flag)}" for flag in flags)
        text = (
            f"🪙 <b>{_fmt(report.get('name'))} ($" + _fmt(report.get("unit_name")) + ")</b>\n"
            f"└ 🟣 New Algorand ASA | ID <code>{asset_id}</code>\n\n"
            f"📊 <b>Token data</b>\n"
            f"├ Supply  {_fmt(report.get('total'))}\n"
            f"├ Decimals {_fmt(report.get('decimals'))}\n"
            f"└ Holders  {_fmt(report.get('holder_page_count'))} observed (one page)\n\n"
            f"🔒 <b>Security</b>\n"
            f"├ Manager  {authority('manager')}\n"
            f"├ Freeze   {authority('freeze')}\n"
            f"├ Clawback {authority('clawback')}\n"
            f"└ Top-holder concentration {concentration_text}\n\n"
            f"⚠️ <b>Risk indicators</b>\n{risk_text}\n\n"
            f"👤 Creator: <code>{_fmt(report.get('creator'))}</code>\n"
            f"🆔 ASA ID: <code>{asset_id}</code>\n\n"
            f"<i>{_fmt(report.get('holder_data_note'))} "
            "Market price, volume, market cap and DEX liquidity are not currently verified. "
            "Risk indicators are not a safety certification.</i>"
        )
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔎 Full token report", callback_data=f"scan:{asset_id}"),
            InlineKeyboardButton("🛡 Authority settings", callback_data=f"security:{asset_id}"),
        ], [
            InlineKeyboardButton("👥 Holders", callback_data=f"holders:{asset_id}"),
        ]])
        await self.application.bot.send_message(
            chat_id=self.channel_id, text=text, parse_mode=ParseMode.HTML,
            disable_web_page_preview=True, reply_markup=keyboard,
        )

    async def publish_dex_pool(self, pool: dict) -> None:
        """Publish a protocol-neutral pool alert from adapter-validated chain evidence."""
        if not self.channel_id:
            raise RuntimeError("TELEGRAM_CHANNEL_ID is not configured; pool alert remains queued")
        protocol_key = str(pool.get("protocol", "dex"))
        protocol_label = {
            "biatec_clamm": "Biatec CLAMM",
            "pact": "Pact AMM",
            "tinyman_v2": "Tinyman V2",
        }.get(protocol_key, protocol_key.replace("_", " ").title())
        asset_a = int(pool["asset_a"])
        asset_b = int(pool["asset_b"])
        lines = [f"🧩 <b>New {protocol_label} pool detected</b>"]
        if protocol_key == "tinyman_v2":
            address = str(pool["pool_address"])
            account_url = f"https://allo.info/account/{address}"
            lines.extend([
                f"└ <b>Pool account:</b> <a href=\"{account_url}\"><code>{address}</code></a>",
                "",
                "📊 <b>Pool configuration</b>",
                f"├ Asset A: <a href=\"https://allo.info/asset/{asset_a}\"><code>{asset_a}</code></a>",
                f"├ Asset B: <a href=\"https://allo.info/asset/{asset_b}\"><code>{asset_b}</code></a>",
                f"├ Pool token: <a href=\"https://allo.info/asset/{int(pool.get('pool_token_asset_id', 0))}\"><code>{int(pool.get('pool_token_asset_id', 0))}</code></a>",
                f"└ Validator app: <a href=\"https://allo.info/application/{int(pool['validator_app_id'])}\"><code>{int(pool['validator_app_id'])}</code></a>",
            ])
        else:
            app_id = int(pool["app_id"])
            pool_url = f"https://allo.info/application/{app_id}"
            lines.extend([
                f"└ <b>Pool application:</b> <a href=\"{pool_url}\"><code>{app_id}</code></a>",
                "",
                "📊 <b>Pool configuration</b>",
                f"├ Asset A: <a href=\"https://allo.info/asset/{asset_a}\"><code>{asset_a}</code></a>",
                f"├ Asset B: <a href=\"https://allo.info/asset/{asset_b}\"><code>{asset_b}</code></a>",
            ])
            if protocol_key == "biatec_clamm":
                lines.extend([
                    f"├ LP token: <code>{int(pool.get('lp_token_id', 0))}</code>",
                    f"├ Fee parameter: <code>{int(pool.get('fee', 0))}</code>",
                    f"└ Verification class: <code>{int(pool.get('verification_class', 0))}</code>",
                ])
            elif protocol_key == "pact":
                lines.extend([
                    f"├ Fee: <code>{int(pool.get('fee_bps', 0))} bps</code>",
                    f"├ Pool version: <code>{int(pool.get('version', 0))}</code>",
                    f"└ Factory app: <code>{int(pool.get('factory_app_id', 0))}</code>",
                ])
        lines.extend([
            f"└ Created at round: <code>{int(pool['created_round'])}</code>",
            "",
            f"🔍 <b>Verification:</b> {_fmt(pool.get('evidence', 'On-chain protocol evidence'))}",
            "",
            "<i>Pool existence and configuration are checked against protocol-specific "
            "on-chain evidence and Indexer state. This alert does not assert active liquidity, "
            "trading volume, USD TVL, or token safety.</i>",
        ])
        await self.application.bot.send_message(
            chat_id=self.channel_id, text="\n".join(lines), parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )

    async def _dex_asset_details(self, asset_id: int) -> dict:
        """Return verified ASA display metadata; ASA 0 is Algo and has no ASA logo."""
        if asset_id == 0:
            return {"name": "Algorand", "unit": "ALGO", "decimals": 6, "url": ""}
        try:
            asset = await self.indexer.get_asset(asset_id)
            params = asset.get("params", {})
            return {
                "name": params.get("name") or f"ASA {asset_id}",
                "unit": params.get("unit-name") or f"ASA {asset_id}",
                "decimals": int(params.get("decimals", 0)),
                "url": params.get("url") or "",
            }
        except Exception:
            log.warning("Could not load metadata for ASA %s", asset_id, exc_info=True)
            return {"name": f"ASA {asset_id}", "unit": f"ASA {asset_id}", "decimals": 0, "url": ""}

    @staticmethod
    def _display_amount(raw_amount: int, decimals: int) -> str:
        value = Decimal(int(raw_amount)).scaleb(-max(0, int(decimals)))
        return f"{value:,.{min(max(0, int(decimals)), 8)}f}"

    async def publish_dex_swap(self, event: dict) -> None:
        """Publish confirmed Biatec swaps with ASA branding and useful explorer actions."""
        if not self.channel_id:
            raise RuntimeError("TELEGRAM_CHANNEL_ID is not configured; swap alert remains queued")

        protocol = str(event.get("protocol", "biatec_clamm"))
        is_tinyman = protocol == "tinyman_v2"
        pool_app_id = int(event.get("pool_app_id", 0))
        pool_address = str(event.get("pool_address", ""))
        if is_tinyman and not pool_address:
            raise ValueError("Tinyman swap alert is missing its verified pool address")
        input_id = int(event.get("input_asset_id", 0))
        output_id = int(event.get("output_asset_id", 0))
        input_meta, output_meta = await __import__("asyncio").gather(
            self._dex_asset_details(input_id),
            self._dex_asset_details(output_id),
        )
        input_name = f"{input_meta['name']} ({input_meta['unit']})"
        output_name = f"{output_meta['name']} ({output_meta['unit']})"
        txid = str(event.get("txid") or "")
        tx_url = f"https://allo.info/tx/{txid}" if txid else "https://allo.info"
        pool_url = (
            f"https://allo.info/account/{pool_address}" if is_tinyman
            else f"https://allo.info/application/{pool_app_id}"
        )
        pool_reference = pool_address if is_tinyman else str(pool_app_id)
        protocol_label = "Tinyman V2" if is_tinyman else "Biatec CLAMM"
        input_url = f"https://allo.info/asset/{input_id}" if input_id else "https://allo.info/asset/0"
        output_url = f"https://allo.info/asset/{output_id}" if output_id else "https://allo.info/asset/0"

        confirmed_round = int(event.get("confirmed_round", 0))
        round_time = event.get("round_time")
        try:
            from datetime import datetime, timezone
            time_text = datetime.fromtimestamp(int(round_time), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if round_time is not None else "Unavailable"
        except (TypeError, ValueError, OverflowError, OSError):
            time_text = "Unavailable"

        lines = [
            f"🔄 <b>{protocol_label} swap</b>",
            f"🔁 <a href=\"{input_url}\">{_fmt(input_name)}</a> → <a href=\"{output_url}\">{_fmt(output_name)}</a>",
        ]
        if event.get("amounts_verified"):
            input_amount = self._display_amount(int(event["input_amount"]), input_meta["decimals"])
            output_amount = self._display_amount(int(event["output_amount"]), output_meta["decimals"])
            lines.extend([
                f"📤 Sold: <b>{_fmt(input_amount)}</b> {_fmt(input_meta['unit'])}",
                f"📥 Received: <b>{_fmt(output_amount)}</b> {_fmt(output_meta['unit'])}",
            ])
        else:
            lines.append("⚠️ Swap confirmed; transfer amounts could not be matched unambiguously.")
        lines.extend([
            "",
            f"🏊 Pool: <a href=\"{pool_url}\"><code>{html.escape(pool_reference)}</code></a>",
            f"🧾 Transaction: <a href=\"{tx_url}\">View confirmed transaction</a>",
            f"📍 Round: <code>{confirmed_round}</code>",
            f"🕒 Time: <code>{_fmt(time_text)}</code>",
            f"👤 Sender: <a href=\"https://allo.info/account/{html.escape(str(event.get('sender') or ''), quote=True)}\">View account</a>" if event.get("sender") else "👤 Sender: Unavailable",
            "",
            "<i>Amounts are shown only when the atomic-group input transfer and pool inner output transfer match. No USD value, price or market volume is inferred.</i>",
        ])
        caption = "\n".join(lines)
        keyboard_rows = [
            [
                InlineKeyboardButton("🧾 View transaction", url=tx_url),
                InlineKeyboardButton("🏊 View pool", url=pool_url),
            ],
        ]
        token_buttons = []
        if input_id:
            token_buttons.append(InlineKeyboardButton("🔎 Scan input token", callback_data=f"scan:{input_id}"))
        if output_id and output_id != input_id:
            token_buttons.append(InlineKeyboardButton("🔎 Scan output token", callback_data=f"scan:{output_id}"))
        if token_buttons:
            keyboard_rows.append(token_buttons)
        keyboard = InlineKeyboardMarkup(keyboard_rows)

        # Prefer a valid received-token image, then a valid sold-token image.
        # _asset_logo_url() itself returns the AlgoScope fallback for missing or
        # unsupported metadata, so don't mistake that fallback for token artwork.
        fallback = "https://raw.githubusercontent.com/spanda6z/algoscope/main/assets/algoscope-fallback.jpg"
        logo_url = None
        for details in (output_meta, input_meta):
            if not details.get("url"):
                continue
            candidate = await self._asset_logo_url({"url": details["url"]})
            if candidate and candidate != fallback:
                logo_url = candidate
                break
        photo_url = logo_url or fallback
        try:
            await self.application.bot.send_photo(
                chat_id=self.channel_id, photo=photo_url, caption=caption,
                parse_mode=ParseMode.HTML, reply_markup=keyboard,
            )
        except Exception:
            log.warning("Could not attach a token/fallback logo to %s swap %s; sending linked text alert", protocol_label, txid, exc_info=True)
            await self.application.bot.send_message(
                chat_id=self.channel_id, text=caption, parse_mode=ParseMode.HTML,
                disable_web_page_preview=True, reply_markup=keyboard,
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
