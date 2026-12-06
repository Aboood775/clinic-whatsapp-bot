"""Background jobs (APScheduler, every 5 min, Africa/Cairo):
- day-before reminder (~24h) and morning-of reminder, each with Confirm / Cancel buttons
  (WhatsApp template when outside the 24h customer-service window)
- retry patient notifications for doctor absences that weren't processed
- mark unattended bookings as no-show at the end of the day
Each job is a pure function of (session, now, notifier) -> easy to test.
"""
from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_clinic
from app.core.clock import local_to_utc, now_local
from app.db.models import (BOOKED, CANCELLED_BY_CLINIC, CONFIRMED, NO_SHOW, Appointment,
                           Conversation, DoctorAbsence, Message)
from app.services import events
from app.services.absences import notify_affected
from app.services.formatting import fmt_date, fmt_time
from app.services.notifications import Button, Notifier

log = logging.getLogger(__name__)


def appt_datetime(a: Appointment) -> datetime:
    t = a.start_time or (a.queue_entry.estimated_time if a.queue_entry else time(0, 0))
    return datetime.combine(a.date, t)


def _conversation(s: Session, channel: str, phone: str) -> Conversation:
    conv = s.scalar(select(Conversation).where(Conversation.channel == channel, Conversation.phone == phone))
    if conv is None:
        conv = Conversation(channel=channel, phone=phone)
        s.add(conv)
        s.flush()
    return conv


def reminder_text(a: Appointment, kind: str, lang: str) -> str:
    t = a.start_time or (a.queue_entry.estimated_time if a.queue_entry else None)
    q = a.queue_entry.number if a.queue_entry else None
    if lang == "en":
        when = "tomorrow" if kind == "day_before" else "today"
        detail = f"queue number {q}, expected around {fmt_time(t, 'en')}" if q else f"at {fmt_time(t, 'en')}"
        return (f"⏰ Reminder: {a.patient.name}'s appointment with {a.doctor.name_en} is {when} "
                f"({fmt_date(a.date, 'en')}), {detail}. Please confirm or cancel 👇")
    when = "بكرة" if kind == "day_before" else "النهارده"
    detail = f"رقم الدور {q} والمعاد المتوقع {fmt_time(t)}" if q else f"الساعة {fmt_time(t)}"
    return (f"⏰ تذكير: ميعاد {a.patient.name} مع {a.doctor.name} {when} ({fmt_date(a.date)})، {detail}.\n"
            f"ياريت تأكد الحضور أو تلغي لو مش هتقدر تيجي 👇")


def _send_reminder(s: Session, a: Appointment, kind: str, notifier: Notifier, now: datetime) -> None:
    conv = _conversation(s, a.channel, a.owner_phone)
    lang = conv.language or "ar"
    inside_window = bool(conv.last_inbound_at and
                         local_to_utc(now) - conv.last_inbound_at < timedelta(hours=23, minutes=30))
    text = reminder_text(a, kind, lang)
    # Always both buttons, in this order: they must match the approved template's quick replies.
    buttons = [Button(f"CONFIRM:{a.id}", "تأكيد الحضور ✅" if lang == "ar" else "Confirm ✅"),
               Button(f"CANCEL:{a.id}", "إلغاء الحجز" if lang == "ar" else "Cancel")]
    t = a.start_time or (a.queue_entry.estimated_time if a.queue_entry else None)
    # template params: {{1}} patient, {{2}} doctor, {{3}} date, {{4}} time
    params = [a.patient.name, a.doctor.name, fmt_date(a.date), fmt_time(t)]
    notifier.send_reminder(a.channel, a.owner_phone, text, buttons, params, inside_window)
    s.add(Message(conversation_id=conv.id, direction="out", sender="system", text=text,
                  meta={"reminder": kind, "appointment_id": a.id, "template": not inside_window}))
    events.emit("reminder.sent", {"appointment_id": a.id, "kind": kind})


def send_due_reminders(s: Session, notifier: Notifier, now: datetime | None = None) -> dict:
    now = now or now_local()
    cfg = get_clinic().booking
    now_utc = local_to_utc(now)
    sent = {"day_before": 0, "morning": 0}
    upcoming = s.scalars(select(Appointment).where(
        Appointment.status.in_((BOOKED, CONFIRMED)),
        Appointment.date >= now.date(), Appointment.date <= now.date() + timedelta(days=2)))
    for a in upcoming:
        at = appt_datetime(a)
        if at <= now:
            continue
        # Day-before: ~24h ahead, only for bookings made well before that point.
        if (a.reminder_day_before_at is None and a.date > now.date()
                and now >= at - timedelta(hours=cfg.reminder_hours_before)):
            booked_long_ago = local_to_utc(at) - a.created_at > timedelta(hours=cfg.reminder_hours_before + 1)
            if booked_long_ago:
                _send_reminder(s, a, "day_before", notifier, now)
                sent["day_before"] += 1
            a.reminder_day_before_at = now_utc
        # Morning-of
        if (a.reminder_morning_at is None and a.date == now.date()
                and now.hour >= cfg.reminder_morning_hour):
            if now_utc - a.created_at > timedelta(hours=2):  # skip if just booked
                _send_reminder(s, a, "morning", notifier, now)
                sent["morning"] += 1
            a.reminder_morning_at = now_utc
    s.flush()
    return sent


def mark_no_shows(s: Session, now: datetime | None = None) -> int:
    now = now or now_local()
    cutoff = now.date() if now.hour >= get_clinic().booking.no_show_mark_hour else now.date() - timedelta(days=1)
    rows = s.scalars(select(Appointment).where(Appointment.status.in_((BOOKED, CONFIRMED)),
                                               Appointment.date <= cutoff)).all()
    for a in rows:
        a.status = NO_SHOW
    s.flush()
    return len(rows)


def retry_absence_notifications(s: Session, notifier: Notifier) -> int:
    n = 0
    for ab in s.scalars(select(DoctorAbsence).where(DoctorAbsence.processed_at.is_(None))):
        affected = list(s.scalars(select(Appointment).where(
            Appointment.doctor_id == ab.doctor_id, Appointment.date >= ab.date_from,
            Appointment.date <= ab.date_to, Appointment.status == CANCELLED_BY_CLINIC)))
        n += notify_affected(s, ab, affected, notifier)
    return n


def run_all() -> None:
    from app.db.session import session_scope
    from app.services.notifications import get_notifier

    try:
        with session_scope() as s:
            notifier = get_notifier()
            r = send_due_reminders(s, notifier)
            a = retry_absence_notifications(s, notifier)
            ns = mark_no_shows(s)
        if any(r.values()) or a or ns:
            log.info("jobs: reminders=%s absence_notices=%s no_shows=%s", r, a, ns)
    except Exception:
        log.exception("scheduled jobs failed")


def start_scheduler():
    from apscheduler.schedulers.background import BackgroundScheduler

    sched = BackgroundScheduler(timezone=get_clinic().clinic.timezone)
    sched.add_job(run_all, "interval", minutes=5, id="clinic_jobs", max_instances=1, coalesce=True,
                  next_run_time=datetime.now(ZoneInfo(get_clinic().clinic.timezone)))
    sched.start()
    return sched
