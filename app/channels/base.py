"""Channel-neutral message types and the adapter interface every channel implements."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from app.services.notifications import Button


@dataclass
class IncomingMessage:
    channel: str                 # whatsapp | telegram | console
    phone: str                   # sender id (WhatsApp number / "tg:<chat_id>")
    text: str = ""
    message_id: str | None = None  # provider id -> dedup
    button_payload: str | None = None
    display_name: str = ""
    kind: str = "text"           # text | button | unsupported


@dataclass
class OutgoingMessage:
    text: str
    buttons: list[Button] = field(default_factory=list)


class Channel(Protocol):
    name: str
    requires_templates: bool

    def send_text(self, to: str, text: str) -> None: ...
    def send_buttons(self, to: str, text: str, buttons: list[Button]) -> None: ...
    def send_template(self, to: str, template: str, language: str, params: list[str],
                      buttons: list[Button]) -> None: ...

    def send(self, to: str, msg: OutgoingMessage) -> None:  # pragma: no cover - protocol default
        ...
