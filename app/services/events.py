"""Outbound business events (signed JSON POST) - plug in n8n, Zapier, a CRM, Slack...

Events: appointment.booked, appointment.cancelled, appointment.rescheduled,
emergency.flagged, handoff.opened, absence.created, reminder.sent
Header `X-Clinic-Signature: sha256=<hmac of body with OUTBOUND_WEBHOOK_SECRET>`.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone

import httpx

from app.config import get_settings
from app.core.security import hmac_sha256_hex

log = logging.getLogger(__name__)

# Tests can inspect emitted events here.
EMITTED: list[dict] = []


def emit(event: str, payload: dict) -> None:
    body = {"event": event, "ts": datetime.now(timezone.utc).isoformat(), "data": payload}
    EMITTED.append(body)
    if len(EMITTED) > 500:
        del EMITTED[:250]
    settings = get_settings()
    if not settings.outbound_webhook_url:
        return
    raw = json.dumps(body, ensure_ascii=False, default=str).encode()
    headers = {"Content-Type": "application/json"}
    if settings.outbound_webhook_secret:
        headers["X-Clinic-Signature"] = "sha256=" + hmac_sha256_hex(settings.outbound_webhook_secret, raw)

    def _send() -> None:
        for attempt in range(3):
            try:
                r = httpx.post(settings.outbound_webhook_url, content=raw, headers=headers, timeout=10)
                if r.status_code < 500:
                    return
            except httpx.HTTPError:
                pass
        log.warning("outbound webhook failed", extra={"event": event})

    threading.Thread(target=_send, daemon=True).start()
