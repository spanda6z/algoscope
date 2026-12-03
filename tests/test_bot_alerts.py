from types import SimpleNamespace

import pytest

from algoscope.bot import AlgoScopeBot


FALLBACK = "https://raw.githubusercontent.com/spanda6z/algoscope/main/assets/algoscope-fallback.jpg"


class FakeIndexer:
    async def get_asset(self, asset_id):
        if asset_id == 12:
            return {"params": {"name": "Input Token", "unit-name": "IN", "decimals": 2,
                               "url": "https://cdn.example/input.png"}}
        if asset_id == 34:
            return {"params": {"name": "Output Token", "unit-name": "OUT", "decimals": 3,
                               "url": "https://cdn.example/output.png"}}
        raise AssertionError(f"Unexpected ASA lookup: {asset_id}")


class FakeTelegramBot:
    def __init__(self):
        self.photos = []
        self.messages = []

    async def send_photo(self, **kwargs):
        self.photos.append(kwargs)

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)


def _bot():
    bot = object.__new__(AlgoScopeBot)
    bot.channel_id = "@AlgoScopeAlerts"
    bot.indexer = FakeIndexer()
    telegram = FakeTelegramBot()
    bot.application = SimpleNamespace(bot=telegram)
    return bot, telegram


@pytest.mark.asyncio
async def test_missing_asset_logo_uses_original_algoscope_fallback():
    bot, _ = _bot()
    assert await bot._asset_logo_url({"url": ""}) == FALLBACK


@pytest.mark.asyncio
async def test_swap_alert_prefers_output_token_logo_and_links_non_algo_tokens():
    bot, telegram = _bot()
    await bot.publish_dex_swap({
        "pool_app_id": 9001,
        "input_asset_id": 12,
        "input_amount": 12345,
        "output_asset_id": 34,
        "output_amount": 67890,
        "amounts_verified": True,
        "txid": "TXID",
        "confirmed_round": 510,
        "round_time": 1760000000,
        "sender": "TRADER",
    })

    assert len(telegram.photos) == 1
    photo = telegram.photos[0]
    assert photo["photo"] == "https://cdn.example/output.png"
    assert "123.45" in photo["caption"]
    assert "67.890" in photo["caption"]
    assert "https://allo.info/tx/TXID" in photo["caption"]

    buttons = [button for row in photo["reply_markup"].inline_keyboard for button in row]
    callbacks = [button.callback_data for button in buttons if button.callback_data]
    assert "scan:12" in callbacks
    assert "scan:34" in callbacks
    assert all(value != "scan:0" for value in callbacks)


@pytest.mark.asyncio
async def test_algo_pair_uses_asa_logo_and_never_offers_scan_for_asa_zero():
    bot, telegram = _bot()
    await bot.publish_dex_swap({
        "pool_app_id": 9001,
        "input_asset_id": 0,
        "input_amount": 2_500_000,
        "output_asset_id": 12,
        "output_amount": 12345,
        "amounts_verified": True,
        "txid": "ALGOASA",
        "confirmed_round": 511,
        "sender": "TRADER",
    })

    photo = telegram.photos[0]
    assert photo["photo"] == "https://cdn.example/input.png"
    assert "ALGO" in photo["caption"]
    buttons = [button for row in photo["reply_markup"].inline_keyboard for button in row]
    callbacks = [button.callback_data for button in buttons if button.callback_data]
    assert "scan:12" in callbacks
    assert all(value != "scan:0" for value in callbacks)


@pytest.mark.asyncio
async def test_swap_without_token_art_uses_algoscope_fallback(monkeypatch):
    bot, telegram = _bot()

    async def no_logo(asset_id):
        return {"name": f"Token {asset_id}", "unit": f"T{asset_id}",
                "decimals": 0, "url": ""}

    bot._dex_asset_details = no_logo
    await bot.publish_dex_swap({
        "pool_app_id": 9001,
        "input_asset_id": 12,
        "output_asset_id": 34,
        "amounts_verified": False,
        "txid": "NOART",
        "confirmed_round": 512,
    })

    assert telegram.photos[0]["photo"] == FALLBACK
    assert "could not be matched unambiguously" in telegram.photos[0]["caption"]


class FakeScanMessage:
    def __init__(self):
        self.photos = []
        self.texts = []

    async def reply_photo(self, **kwargs):
        self.photos.append(kwargs)

    async def reply_text(self, *args, **kwargs):
        self.texts.append((args, kwargs))


@pytest.mark.asyncio
async def test_scan_always_sends_logo_card_and_clickable_report_actions():
    bot, _ = _bot()

    class Scanner:
        async def scan(self, asset_id):
            return {
                "name": "Example Token",
                "unit_name": "EX",
                "url": "https://cdn.example/token.png",
                "creator": "CREATOR",
                "total": "1,000,000",
                "decimals": 2,
                "holder_page_count": 3,
                "holder_page_limit": 1000,
                "top_holder_concentration_page": 42.0,
                "holder_data_note": "One page of observed balances only.",
                "manager": "None / renounced",
                "freeze": "None / renounced",
                "clawback": "None / renounced",
            }

    bot.scanner = Scanner()
    message = FakeScanMessage()
    await bot._send_scan(message, 777)

    assert len(message.photos) == 1
    assert message.photos[0]["photo"] == "https://cdn.example/token.png"
    assert "ASA 777" in message.photos[0]["caption"]
    assert len(message.texts) == 1
    report_text = message.texts[0][0][0]
    assert "https://allo.info/asset/777" in report_text
    assert "https://allo.info/account/CREATOR" in report_text

    keyboard = message.photos[0]["reply_markup"]
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    assert any(button.url == "https://allo.info/asset/777" for button in buttons)
    assert {button.callback_data for button in buttons if button.callback_data} >= {
        "holders:777", "security:777", "scan:777"
    }
