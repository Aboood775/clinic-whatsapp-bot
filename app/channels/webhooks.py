"""Webhook endpoints. They ack fast (200) and process in the background; Meta retries on
non-2xx/timeouts, and duplicates are dropped by message-id dedup."""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.agent.orchestrator import handle_incoming
from app.channels.base import IncomingMessage
from app.channels.registry import get_channel
from app.channels.telegram import parse_update
from app.channels.whatsapp import parse_webhook, verify_signature
from app.config import get_settings
from app.core.security import constant_time_eq

log = logging.getLogger(__name__)
router = APIRouter(tags=["webhooks"])


def process_and_reply(msg: IncomingMessage) -> None:
    replies = handle_incoming(msg)
    ch = get_channel(msg.channel)
    for r in replies:
        try:
            ch.send(msg.phone, r)
        except Exception:
            log.exception("failed to send reply")


@router.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def whatsapp_verify(hub_mode: str = Query("", alias="hub.mode"),
                    hub_token: str = Query("", alias="hub.verify_token"),
                    hub_challenge: str = Query("", alias="hub.challenge")) -> str:
    s = get_settings()
    if hub_mode == "subscribe" and constant_time_eq(hub_token, s.whatsapp_verify_token):
        return hub_challenge
    raise HTTPException(status_code=403, detail="verification failed")


@router.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request, background: BackgroundTasks,
                           x_hub_signature_256: str | None = Header(default=None)) -> dict:
    raw = await request.body()
    s = get_settings()
    if s.whatsapp_app_secret:
        if not verify_signature(raw, x_hub_signature_256, s.whatsapp_app_secret):
            log.warning("invalid whatsapp signature")
            raise HTTPException(status_code=401, detail="invalid signature")
    elif s.app_env == "prod":
        raise HTTPException(status_code=500, detail="WHATSAPP_APP_SECRET not configured")
    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="invalid json")
    msgs = parse_webhook(payload)
    for m in msgs:
        background.add_task(process_and_reply, m)
    return {"status": "ok", "messages": len(msgs)}


@router.post("/webhooks/telegram")
async def telegram_webhook(request: Request, background: BackgroundTasks,
                           x_telegram_bot_api_secret_token: str | None = Header(default=None)) -> dict:
    s = get_settings()
    if not s.telegram_webhook_secret or not constant_time_eq(x_telegram_bot_api_secret_token or "",
                                                             s.telegram_webhook_secret):
        raise HTTPException(status_code=401, detail="invalid secret")
    msg = parse_update(await request.json())
    if msg:
        background.add_task(process_and_reply, msg)
    return {"status": "ok"}


class DevChatIn(BaseModel):
    phone: str = "201000000001"
    text: str = ""
    button_payload: str | None = None


@router.post("/dev/chat")
def dev_chat(body: DevChatIn) -> dict:
    """Talk to the bot over HTTP without WhatsApp (disabled in prod)."""
    if get_settings().app_env == "prod":
        raise HTTPException(status_code=404)
    replies = handle_incoming(IncomingMessage(channel="console", phone=body.phone, text=body.text,
                                              button_payload=body.button_payload))
    return {"replies": [{"text": r.text, "buttons": [b.title for b in r.buttons]} for r in replies]}
