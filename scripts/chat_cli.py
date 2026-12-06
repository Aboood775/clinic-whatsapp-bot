"""Chat with the bot from your terminal (uses the real LLM from .env, the real DB and tools).

    python -m scripts.chat_cli                 # as patient 201000000001
    python -m scripts.chat_cli --phone 2010xxxxxxx
Commands:  /confirm <id>  /cancel <id>  (simulate reminder buttons)   /quit
"""
from __future__ import annotations

import argparse

from app.agent.orchestrator import handle_incoming
from app.channels.base import IncomingMessage
from app.config import get_clinic, get_settings
from app.core.logging import setup_logging
from app.db.seed import ensure_admin, sync_doctors
from app.db.session import create_all, session_scope
from app.services.notifications import RecordingNotifier


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--phone", default="201000000001")
    args = p.parse_args()
    settings = get_settings()
    setup_logging("WARNING")
    create_all()
    with session_scope() as s:
        sync_doctors(s, get_clinic())
        ensure_admin(s, settings)
    notifier = RecordingNotifier()
    print(f"🩺 {get_clinic().clinic.name} - LLM: {settings.llm_provider} ({settings.anthropic_model if settings.llm_provider == 'anthropic' else ''})")
    print("اكتب رسالتك (/quit للخروج)\n")
    while True:
        try:
            text = input("👤 ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/quit":
            break
        payload = None
        if text.startswith(("/confirm ", "/cancel ")):
            cmd, ref = text[1:].split(" ", 1)
            payload, text = f"{cmd.upper()}:{ref.strip()}", ""
        replies = handle_incoming(IncomingMessage(channel="console", phone=args.phone, text=text,
                                                  button_payload=payload, message_id=None), notifier)
        for r in replies:
            print("🤖", r.text, (" [" + " | ".join(b.title for b in r.buttons) + "]") if r.buttons else "")
        for alert in notifier.staff_alerts[-1:] if notifier.staff_alerts else []:
            print("   (تنبيه للاستقبال)", alert.splitlines()[0])
        notifier.staff_alerts.clear()
        print()


if __name__ == "__main__":
    main()
