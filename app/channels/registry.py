from __future__ import annotations

import logging

from app.channels.base import OutgoingMessage
from app.services.notifications import Button

log = logging.getLogger(__name__)


class ConsoleChannel:
    """Prints outbound messages (CLI demo / dev endpoint)."""
    name = "console"
    requires_templates = False

    def __init__(self) -> None:
        self.outbox: list[dict] = []

    def send_text(self, to: str, text: str) -> None:
        self.outbox.append({"to": to, "text": text})

    def send_buttons(self, to: str, text: str, buttons: list[Button]) -> None:
        self.outbox.append({"to": to, "text": text, "buttons": [b.title for b in buttons]})

    def send_template(self, to: str, template: str, language: str, params: list[str],
                      buttons: list[Button]) -> None:
        self.outbox.append({"to": to, "template": template, "params": params})

    def send(self, to: str, msg: OutgoingMessage) -> None:
        self.send_buttons(to, msg.text, msg.buttons) if msg.buttons else self.send_text(to, msg.text)


_channels: dict = {}


def get_channel(name: str):
    if name not in _channels:
        if name == "whatsapp":
            from app.channels.whatsapp import WhatsAppChannel

            _channels[name] = WhatsAppChannel()
        elif name == "telegram":
            from app.channels.telegram import TelegramChannel

            _channels[name] = TelegramChannel()
        else:
            _channels[name] = ConsoleChannel()
    return _channels[name]


def set_channel(name: str, channel) -> None:
    _channels[name] = channel


def reset_channels() -> None:
    _channels.clear()
