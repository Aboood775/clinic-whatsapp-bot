"""WhatsApp Cloud API (Meta) adapter: signature verification, payload parsing, sending."""
from __future__ import annotations

import logging
import time

import httpx

from app.channels.base import IncomingMessage, OutgoingMessage
from app.config import Settings, get_settings
from app.core.security import constant_time_eq, hmac_sha256_hex
from app.services.notifications import Button

log = logging.getLogger(__name__)

GRAPH = "https://graph.facebook.com"
MAX_TEXT = 4096
MAX_BUTTON_TITLE = 20


def verify_signature(raw_body: bytes, header: str | None, app_secret: str) -> bool:
    """Meta signs every webhook: X-Hub-Signature-256: sha256=<hmac(app_secret, body)>."""
    if not header or not header.startswith("sha256="):
        return False
    return constant_time_eq(header[7:], hmac_sha256_hex(app_secret, raw_body))


def parse_webhook(payload: dict) -> list[IncomingMessage]:
    out: list[IncomingMessage] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for m in value.get("messages", []):  # statuses (delivered/read) are ignored
                sender = m.get("from", "")
                base = dict(channel="whatsapp", phone=sender, message_id=m.get("id"),
                            display_name=names.get(sender, ""))
                mtype = m.get("type")
                if mtype == "text":
                    out.append(IncomingMessage(text=m.get("text", {}).get("body", ""), **base))
                elif mtype == "interactive":
                    it = m.get("interactive", {})
                    rep = it.get("button_reply") or it.get("list_reply") or {}
                    out.append(IncomingMessage(text=rep.get("title", ""), button_payload=rep.get("id"),
                                               kind="button", **base))
                elif mtype == "button":  # quick-reply on a template message
                    b = m.get("button", {})
                    out.append(IncomingMessage(text=b.get("text", ""), button_payload=b.get("payload"),
                                               kind="button", **base))
                else:  # image / audio / location / sticker ...
                    out.append(IncomingMessage(text="", kind="unsupported", **base))
    return out


class WhatsAppChannel:
    name = "whatsapp"
    requires_templates = True

    def __init__(self, settings: Settings | None = None, client: httpx.Client | None = None):
        self.s = settings or get_settings()
        self.client = client or httpx.Client(timeout=15)

    @property
    def url(self) -> str:
        return f"{GRAPH}/{self.s.whatsapp_api_version}/{self.s.whatsapp_phone_number_id}/messages"

    def _post(self, body: dict) -> dict | None:
        if not (self.s.whatsapp_token and self.s.whatsapp_phone_number_id):
            log.warning("WhatsApp not configured; would send: %s", str(body)[:300])
            return None
        headers = {"Authorization": f"Bearer {self.s.whatsapp_token}"}
        delay = 1.0
        for attempt in range(4):
            try:
                r = self.client.post(self.url, json=body, headers=headers)
                if r.status_code < 300:
                    return r.json()
                if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(delay)
                    delay *= 2
                    continue
                log.error("whatsapp send failed %s: %s", r.status_code, r.text[:500])
                return None
            except httpx.HTTPError:
                if attempt == 3:
                    log.exception("whatsapp send error")
                    return None
                time.sleep(delay)
                delay *= 2
        return None

    def send_text(self, to: str, text: str) -> None:
        for i in range(0, len(text), MAX_TEXT):
            self._post({"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
                        "type": "text", "text": {"body": text[i:i + MAX_TEXT], "preview_url": False}})

    def send_buttons(self, to: str, text: str, buttons: list[Button]) -> None:
        if not buttons:
            return self.send_text(to, text)
        self._post({
            "messaging_product": "whatsapp", "to": to, "type": "interactive",
            "interactive": {"type": "button", "body": {"text": text[:1024]},
                            "action": {"buttons": [{"type": "reply", "reply": {
                                "id": b.id[:256], "title": b.title[:MAX_BUTTON_TITLE]}} for b in buttons[:3]]}},
        })

    def send_template(self, to: str, template: str, language: str, params: list[str],
                      buttons: list[Button]) -> None:
        components: list[dict] = [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}]
        for i, b in enumerate(buttons[:3]):
            components.append({"type": "button", "sub_type": "quick_reply", "index": str(i),
                               "parameters": [{"type": "payload", "payload": b.id}]})
        self._post({"messaging_product": "whatsapp", "to": to, "type": "template",
                    "template": {"name": template, "language": {"code": language}, "components": components}})

    def send(self, to: str, msg: OutgoingMessage) -> None:
        if msg.buttons:
            self.send_buttons(to, msg.text, msg.buttons)
        else:
            self.send_text(to, msg.text)
