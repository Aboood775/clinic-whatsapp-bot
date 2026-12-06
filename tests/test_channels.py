import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.agent.llm import set_provider
from app.agent.llm.base import LLMResponse
from app.agent.llm.fake import FakeProvider
from app.channels import registry
from app.channels.telegram import parse_update
from app.channels.webhooks import router
from app.channels.whatsapp import WhatsAppChannel, parse_webhook, verify_signature
from app.core.security import hmac_sha256_hex
from app.db.models import Message

SECRET = "test-app-secret"


def wa_payload(text="السلام عليكم", mid="wamid.ABC", sender="201011111111"):
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "123"},
        "contacts": [{"profile": {"name": "Ali"}, "wa_id": sender}],
        "messages": [{"from": sender, "id": mid, "timestamp": "1700000000", "type": "text",
                      "text": {"body": text}}]}}]}]}


def signed(body: dict) -> tuple[bytes, dict]:
    raw = json.dumps(body, ensure_ascii=False).encode()
    return raw, {"X-Hub-Signature-256": "sha256=" + hmac_sha256_hex(SECRET, raw),
                 "Content-Type": "application/json"}


class SpyChannel(registry.ConsoleChannel):
    name = "whatsapp"
    requires_templates = True


@pytest.fixture
def client(engine, notifier):
    set_provider(FakeProvider([LLMResponse(text="أهلًا بحضرتك 👋")] * 10))
    spy = SpyChannel()
    registry.set_channel("whatsapp", spy)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as c:
        c.spy = spy
        yield c
    registry.reset_channels()
    set_provider(None)


# ------------------------------------------------------------ signature

def test_signature_valid_and_invalid():
    raw = b'{"a":1}'
    good = "sha256=" + hmac_sha256_hex(SECRET, raw)
    assert verify_signature(raw, good, SECRET)
    assert not verify_signature(raw, good, "other-secret")
    assert not verify_signature(raw + b" ", good, SECRET)
    assert not verify_signature(raw, None, SECRET)
    assert not verify_signature(raw, "md5=abc", SECRET)


def test_webhook_rejects_bad_signature(client):
    raw, headers = signed(wa_payload())
    headers["X-Hub-Signature-256"] = "sha256=" + "0" * 64
    assert client.post("/webhooks/whatsapp", content=raw, headers=headers).status_code == 401


def test_webhook_verification_handshake(client):
    ok = client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                  "hub.challenge": "12345"})
    assert ok.status_code == 200 and ok.text == "12345"
    bad = client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "nope",
                                                   "hub.challenge": "1"})
    assert bad.status_code == 403


# ------------------------------------------------------------ end-to-end + dedup

def test_webhook_processes_and_replies(client):
    raw, headers = signed(wa_payload())
    r = client.post("/webhooks/whatsapp", content=raw, headers=headers)
    assert r.status_code == 200 and r.json()["messages"] == 1
    assert client.spy.outbox == [{"to": "201011111111", "text": "أهلًا بحضرتك 👋"}]


def test_meta_retries_are_deduplicated(client, db):
    raw, headers = signed(wa_payload(mid="wamid.SAME"))
    for _ in range(3):  # Meta re-delivers the same webhook
        assert client.post("/webhooks/whatsapp", content=raw, headers=headers).status_code == 200
    assert len(client.spy.outbox) == 1
    assert len(db.scalars(select(Message).where(Message.direction == "in")).all()) == 1


def test_status_updates_are_ignored(client):
    body = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.X", "status": "read"}]}}]}]}
    raw, headers = signed(body)
    assert client.post("/webhooks/whatsapp", content=raw, headers=headers).json()["messages"] == 0
    assert client.spy.outbox == []


# ------------------------------------------------------------ parsing

def test_parse_button_reply_and_template_quick_reply():
    body = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "2010", "id": "w1", "type": "interactive",
         "interactive": {"type": "button_reply", "button_reply": {"id": "CONFIRM:7", "title": "تأكيد"}}},
        {"from": "2010", "id": "w2", "type": "button", "button": {"payload": "CANCEL:7", "text": "إلغاء"}},
        {"from": "2010", "id": "w3", "type": "image", "image": {"id": "x"}},
    ]}}]}]}
    a, b, c = parse_webhook(body)
    assert (a.button_payload, a.kind) == ("CONFIRM:7", "button")
    assert b.button_payload == "CANCEL:7"
    assert c.kind == "unsupported"


def test_unsupported_media_gets_polite_reply(client):
    body = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "201011111111", "id": "w9", "type": "audio", "audio": {"id": "x"}}]}}]}]}
    raw, headers = signed(body)
    client.post("/webhooks/whatsapp", content=raw, headers=headers)
    assert "المكتوبة" in client.spy.outbox[0]["text"]


def test_telegram_parse_and_secret(client):
    m = parse_update({"update_id": 5, "message": {"chat": {"id": 99}, "from": {"first_name": "A"}, "text": "/start"}})
    assert m.phone == "tg:99" and m.message_id == "tg:5" and m.text == "السلام عليكم"
    cb = parse_update({"update_id": 6, "callback_query": {"data": "CONFIRM:1", "message": {"chat": {"id": 99}}}})
    assert cb.button_payload == "CONFIRM:1"
    assert client.post("/webhooks/telegram", json={}).status_code == 401


# ------------------------------------------------------------ sending

class FakeHTTP:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.bodies = []

    def post(self, url, json=None, headers=None):
        import httpx

        self.bodies.append(json)
        code = self.statuses.pop(0)
        return httpx.Response(code, json={"messages": [{"id": "wamid.out"}]}, request=httpx.Request("POST", url))


def test_whatsapp_send_retries_on_429_then_succeeds(monkeypatch):
    from app.config import Settings

    monkeypatch.setattr("time.sleep", lambda s: None)
    http = FakeHTTP([429, 500, 200])
    ch = WhatsAppChannel(Settings(whatsapp_token="t", whatsapp_phone_number_id="1"), client=http)
    ch.send_text("2010", "hi")
    assert len(http.bodies) == 3
    assert http.bodies[0]["text"]["body"] == "hi"


def test_whatsapp_buttons_and_template_payloads():
    from app.config import Settings
    from app.services.notifications import Button

    http = FakeHTTP([200, 200])
    ch = WhatsAppChannel(Settings(whatsapp_token="t", whatsapp_phone_number_id="1"), client=http)
    ch.send_buttons("2010", "تأكيد؟", [Button("CONFIRM:1", "تأكيد الحضور ✅ طويل جدا جدا")])
    btn = http.bodies[0]["interactive"]["action"]["buttons"][0]["reply"]
    assert btn["id"] == "CONFIRM:1" and len(btn["title"]) <= 20
    ch.send_template("2010", "appointment_reminder", "ar", ["ليلى", "السبت"], [Button("CONFIRM:1", "x")])
    comps = http.bodies[1]["template"]["components"]
    assert comps[0]["parameters"][0]["text"] == "ليلى"
    assert comps[1]["parameters"][0]["payload"] == "CONFIRM:1"
