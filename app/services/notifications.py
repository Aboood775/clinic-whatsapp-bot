"""Outbound messaging to patients and staff, independent of the concrete channel."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Protocol

from app.config import get_settings

log = logging.getLogger(__name__)


@dataclass
class Button:
    id: str
    title: str


class Notifier(Protocol):
    def send_text(self, channel: str, to: str, text: str) -> None: ...
    def send_buttons(self, channel: str, to: str, text: str, buttons: list[Button]) -> None: ...
    def send_reminder(self, channel: str, to: str, text: str, buttons: list[Button],
                      template_params: list[str], inside_service_window: bool,
                      template: str = "reminder") -> None: ...
    def alert_staff(self, text: str) -> None: ...


class ChannelNotifier:
    """Sends through the registered channel adapters (WhatsApp / Telegram / console)."""

    def _ch(self, channel: str):
        from app.channels.registry import get_channel

        return get_channel(channel)

    def send_text(self, channel: str, to: str, text: str) -> None:
        self._ch(channel).send_text(to, text)

    def send_buttons(self, channel: str, to: str, text: str, buttons: list[Button]) -> None:
        self._ch(channel).send_buttons(to, text, buttons)

    def send_reminder(self, channel: str, to: str, text: str, buttons: list[Button],
                      template_params: list[str], inside_service_window: bool,
                      template: str = "reminder") -> None:
        """Proactive message: interactive buttons inside WhatsApp's 24h window, otherwise an
        approved template (`template` = key in clinic.yaml `whatsapp_templates`)."""
        ch = self._ch(channel)
        if inside_service_window or not ch.requires_templates:
            ch.send_buttons(to, text, buttons)
        else:
            # WhatsApp: outside the 24h customer-service window only approved templates are allowed.
            from app.config import get_clinic

            tpl = get_clinic().whatsapp_templates
            ch.send_template(to, getattr(tpl, template), tpl.reminder_language, template_params, buttons)

    def alert_staff(self, text: str) -> None:
        nums = get_settings().staff_numbers
        if not nums:
            log.warning("staff alert (no STAFF_ALERT_NUMBERS configured): %s", text[:200])
            return
        for n in nums:
            try:
                self._ch("whatsapp").send_text(n, text)
            except Exception:  # never let an alert failure break patient flow
                log.exception("failed to alert staff")


@dataclass
class RecordingNotifier:
    """In-memory notifier for tests and the CLI demo."""
    sent: list[dict] = field(default_factory=list)
    staff_alerts: list[str] = field(default_factory=list)

    def send_text(self, channel: str, to: str, text: str) -> None:
        self.sent.append({"kind": "text", "channel": channel, "to": to, "text": text})

    def send_buttons(self, channel: str, to: str, text: str, buttons: list[Button]) -> None:
        self.sent.append({"kind": "buttons", "channel": channel, "to": to, "text": text,
                          "buttons": [b.id for b in buttons]})

    def send_reminder(self, channel: str, to: str, text: str, buttons: list[Button],
                      template_params: list[str], inside_service_window: bool,
                      template: str = "reminder") -> None:
        self.sent.append({"kind": "reminder" if inside_service_window else "template", "template": template,
                          "channel": channel, "to": to, "text": text,
                          "buttons": [b.id for b in buttons], "params": template_params})

    def alert_staff(self, text: str) -> None:
        self.staff_alerts.append(text)


_default: Notifier | None = None


def get_notifier() -> Notifier:
    global _default
    if _default is None:
        _default = ChannelNotifier()
    return _default


def set_notifier(n: Notifier | None) -> None:
    global _default
    _default = n
