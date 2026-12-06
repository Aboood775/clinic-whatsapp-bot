"""Telegram adapter - same interface, handy for local testing without a Meta account.
Sender id is "tg:<chat_id>" (Telegram doesn't expose phone numbers)."""
from __future__ import annotations

import logging

import httpx

from app.channels.base import IncomingMessage, OutgoingMessage
from app.config import Settings, get_settings
from app.services.notifications import Button

log = logging.getLogger(__name__)


def parse_update(update: dict) -> IncomingMessage | None:
    uid = update.get("update_id")
    if "callback_query" in update:
        cq = update["callback_query"]
        chat = cq.get("message", {}).get("chat", {})
        return IncomingMessage(channel="telegram", phone=f"tg:{chat.get('id')}", text="",
                               button_payload=cq.get("data"), message_id=f"tg:{uid}", kind="button",
                               display_name=cq.get("from", {}).get("first_name", ""))
    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return None
    chat = msg.get("chat", {})
    text = msg.get("text", "")
    if text.startswith("/start"):
        text = "السلام عليكم"
    return IncomingMessage(channel="telegram", phone=f"tg:{chat.get('id')}", text=text,
                           message_id=f"tg:{uid}", kind="text" if text else "unsupported",
                           display_name=msg.get("from", {}).get("first_name", ""))


class TelegramChannel:
    name = "telegram"
    requires_templates = False

    def __init__(self, settings: Settings | None = None, client: httpx.Client | None = None):
        self.s = settings or get_settings()
        self.client = client or httpx.Client(timeout=35)

    def api(self, method: str, **body) -> dict | None:
        if not self.s.telegram_bot_token:
            log.warning("Telegram not configured; would call %s", method)
            return None
        try:
            r = self.client.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/{method}", json=body)
            return r.json()
        except httpx.HTTPError:
            log.exception("telegram api error")
            return None

    @staticmethod
    def _chat_id(to: str) -> str:
        return to.split(":", 1)[1] if to.startswith("tg") and ":" in to else to.removeprefix("tg")

    def send_text(self, to: str, text: str) -> None:
        self.api("sendMessage", chat_id=self._chat_id(to), text=text[:4096])

    def send_buttons(self, to: str, text: str, buttons: list[Button]) -> None:
        self.api("sendMessage", chat_id=self._chat_id(to), text=text[:4096],
                 reply_markup={"inline_keyboard": [[{"text": b.title, "callback_data": b.id[:64]}]
                                                   for b in buttons]})

    def send_template(self, to: str, template: str, language: str, params: list[str],
                      buttons: list[Button]) -> None:
        self.send_buttons(to, " ".join(params), buttons)

    def send(self, to: str, msg: OutgoingMessage) -> None:
        if msg.buttons:
            self.send_buttons(to, msg.text, msg.buttons)
        else:
            self.send_text(to, msg.text)
