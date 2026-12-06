"""KPIs for the dashboard (and the CV): volume, automation rate, bookings, no-show rate."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.clock import local_to_utc, now_local
from app.db.models import (ARRIVED, CANCELLED, CANCELLED_BY_CLINIC, DONE, NO_SHOW, Appointment,
                           Handoff, Message)


def _pct(a: int, b: int) -> float | None:
    return round(100 * a / b, 1) if b else None


def compute(session: Session, days: int = 30, now: datetime | None = None) -> dict:
    now = now or now_local()
    start_local = datetime.combine(now.date() - timedelta(days=days - 1), datetime.min.time())
    start = local_to_utc(start_local)
    end = local_to_utc(now) + timedelta(seconds=1)

    inbound = select(Message).where(Message.direction == "in", Message.created_at >= start,
                                    Message.created_at < end)
    messages_handled = session.scalar(select(func.count()).select_from(inbound.subquery())) or 0
    convs = set(session.scalars(select(Message.conversation_id).distinct().where(
        Message.direction == "in", Message.created_at >= start, Message.created_at < end)))

    needed_staff = set(session.scalars(select(Handoff.conversation_id).distinct().where(
        Handoff.created_at >= start, Handoff.reason != "emergency")))
    needed_staff |= set(session.scalars(select(Message.conversation_id).distinct().where(
        Message.sender == "staff", Message.created_at >= start)))
    auto = len(convs - needed_staff)

    bookings = session.scalars(select(Appointment).where(Appointment.created_at >= start,
                                                         Appointment.created_at < end)).all()
    by_bot = sum(1 for a in bookings if a.created_via == "bot" and not a.rescheduled_from_id)
    cancelled = sum(1 for a in bookings if a.status in (CANCELLED, CANCELLED_BY_CLINIC))

    visits = session.execute(select(Appointment.status, func.count()).where(
        Appointment.date >= start_local.date(), Appointment.date <= now.date(),
        Appointment.status.in_((DONE, ARRIVED, NO_SHOW))).group_by(Appointment.status)).all()
    vc = dict(visits)
    attended = vc.get(DONE, 0) + vc.get(ARRIVED, 0)
    no_show = vc.get(NO_SHOW, 0)

    emergencies = session.scalar(select(func.count()).select_from(Handoff).where(
        Handoff.reason == "emergency", Handoff.created_at >= start)) or 0
    guard_blocks = sum(1 for (m,) in session.execute(select(Message.meta).where(
        Message.direction == "out", Message.created_at >= start)) if m and m.get("guard_blocked"))

    return {
        "days": days,
        "messages_handled": messages_handled,
        "conversations": len(convs),
        "resolved_without_staff": auto,
        "resolved_without_staff_pct": _pct(auto, len(convs)),
        "bookings_made": len(bookings),
        "bookings_by_bot": by_bot,
        "bookings_cancelled": cancelled,
        "visits_attended": attended,
        "no_shows": no_show,
        "no_show_rate_pct": _pct(no_show, attended + no_show),
        "emergencies_flagged": emergencies,
        "unsafe_replies_blocked": guard_blocks,
        "daily": daily_series(session, min(days, 14), now),
    }


def daily_series(session: Session, days: int, now: datetime) -> list[dict]:
    out = []
    for i in range(days - 1, -1, -1):
        d: date = now.date() - timedelta(days=i)
        s = local_to_utc(datetime.combine(d, datetime.min.time()))
        e = s + timedelta(days=1)
        msgs = session.scalar(select(func.count()).select_from(Message).where(
            and_(Message.direction == "in", Message.created_at >= s, Message.created_at < e))) or 0
        bk = session.scalar(select(func.count()).select_from(Appointment).where(
            and_(Appointment.created_at >= s, Appointment.created_at < e))) or 0
        out.append({"date": d.isoformat(), "label": f"{d.day}/{d.month}", "messages": msgs, "bookings": bk})
    return out
