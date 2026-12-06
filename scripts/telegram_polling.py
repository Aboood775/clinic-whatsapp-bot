"""Run the bot on Telegram with long polling - no public URL / ngrok needed.

    1. Create a bot with @BotFather, put TELEGRAM_BOT_TOKEN in .env
    2. python -m scripts.telegram_polling
"""
from __future__ import annotations

import logging

from app.channels.registry import get_channel
from app.channels.telegram import TelegramChannel, parse_update
from app.channels.webhooks import process_and_reply
from app.config import get_clinic, get_settings
from app.core.logging import setup_logging
from app.db.seed import ensure_admin, sync_doctors
from app.db.session import create_all, session_scope

log = logging.getLogger("telegram_polling")


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    if not settings.telegram_bot_token:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN in .env first")
    create_all()
    with session_scope() as s:
        sync_doctors(s, get_clinic())
        ensure_admin(s, settings)
    tg: TelegramChannel = get_channel("telegram")
    tg.api("deleteWebhook")
    offset = 0
    print("Telegram bot is polling… Ctrl+C to stop")
    while True:
        res = tg.api("getUpdates", offset=offset, timeout=30) or {}
        for upd in res.get("result", []):
            offset = upd["update_id"] + 1
            if "callback_query" in upd:
                tg.api("answerCallbackQuery", callback_query_id=upd["callback_query"]["id"])
            msg = parse_update(upd)
            if msg:
                process_and_reply(msg)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
