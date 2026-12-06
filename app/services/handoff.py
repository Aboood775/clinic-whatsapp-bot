"""Human handoff & emergency alerts. While a conversation is in `human` state the bot is silent."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.logging import mask_phone
from app.db.models import AuditLog, Conversation, Handoff
from app.services import events
from app.services.notifications import Notifier


def open_handoff(session: Session, conv: Conversation, reason: str, note: str,
                 notifier: Notifier | None = None) -> Handoff:
    existing = session.scalar(select(Handoff).where(Handoff.conversation_id == conv.id,
                                                    Handoff.status == "open",
                                                    Handoff.reason != "emergency"))
    conv.state = "human"
    if existing:
        return existing
    h = Handoff(conversation_id=conv.id, reason=reason, note=note)
    session.add(h)
    session.flush()
    events.emit("handoff.opened", {"conversation_id": conv.id, "reason": reason})
    if notifier:
        notifier.alert_staff(f"🔔 محادثة محتاجة الاستقبال ({reason})\n"
                             f"رقم: {mask_phone(conv.phone)} - #{conv.id}\n{note[:300]}")
    return h


def flag_emergency(session: Session, conv: Conversation, summary: str, notifier: Notifier) -> Handoff:
    """Emergency: alert staff + record, but keep the bot active so the patient isn't left
    without answers (the bot keeps repeating the 123 guidance)."""
    h = Handoff(conversation_id=conv.id, reason="emergency", note=summary[:1000])
    session.add(h)
    session.flush()
    events.emit("emergency.flagged", {"conversation_id": conv.id})
    notifier.alert_staff(f"🚨 حالة طارئة محتملة!\nرقم: {conv.phone} (#{conv.id})\nالرسالة: {summary[:300]}\n"
                         f"تم توجيه المريض للاتصال بـ 123.")
    return h


def release(session: Session, conv: Conversation, staff: str) -> None:
    conv.state = "bot"
    for h in session.scalars(select(Handoff).where(Handoff.conversation_id == conv.id,
                                                   Handoff.status == "open")):
        h.status = "resolved"
        h.resolved_at = utcnow()
        h.resolved_by = staff
    session.add(AuditLog(actor=staff, action="conversation.release", details={"conversation_id": conv.id}))
    session.flush()


def take_over(session: Session, conv: Conversation, staff: str) -> None:
    open_handoff(session, conv, "staff_takeover", f"taken over by {staff}")
    session.add(AuditLog(actor=staff, action="conversation.takeover", details={"conversation_id": conv.id}))
    session.flush()
