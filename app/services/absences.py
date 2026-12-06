"""Doctor absences: block the days and automatically inform patients who had bookings."""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.errors import InvalidRequest, NotFound
from app.db.models import (ACTIVE_STATUSES, CANCELLED_BY_CLINIC, Appointment, AuditLog,
                           Conversation, Doctor, DoctorAbsence)
from app.services import events
from app.services.formatting import fmt_date, fmt_time
from app.services.notifications import Button, Notifier

log = logging.getLogger(__name__)


def add_absence(session: Session, doctor_id: int, date_from: date, date_to: date,
                reason: str = "", actor: str = "staff") -> tuple[DoctorAbsence, list[Appointment]]:
    if date_to < date_from:
        raise InvalidRequest("تاريخ النهاية قبل البداية", "date_to is before date_from")
    doctor = session.get(Doctor, doctor_id)
    if doctor is None:
        raise NotFound("الدكتور مش موجود", "Doctor not found")
    absence = DoctorAbsence(doctor_id=doctor_id, date_from=date_from, date_to=date_to,
                            reason=reason, created_by=actor)
    session.add(absence)
    affected = list(session.scalars(select(Appointment).where(
        Appointment.doctor_id == doctor_id, Appointment.date >= date_from,
        Appointment.date <= date_to, Appointment.status.in_(ACTIVE_STATUSES))))
    for a in affected:
        a.status = CANCELLED_BY_CLINIC
        a.cancelled_at = utcnow()
        a.cancel_reason = f"doctor_absent: {reason}".strip()
    session.add(AuditLog(actor=actor, action="absence.create",
                         details={"doctor_id": doctor_id, "from": date_from.isoformat(),
                                  "to": date_to.isoformat(), "affected": [a.id for a in affected]}))
    session.flush()
    events.emit("absence.created", {"doctor_id": doctor_id, "from": date_from.isoformat(),
                                    "to": date_to.isoformat(), "affected_bookings": len(affected)})
    return absence, affected


def _conv_for(session: Session, channel: str, phone: str) -> Conversation | None:
    return session.scalar(select(Conversation).where(Conversation.channel == channel,
                                                     Conversation.phone == phone))


def absence_message(appt: Appointment, reason: str, lang: str) -> str:
    when = fmt_date(appt.date, lang)
    t = appt.start_time or (appt.queue_entry.estimated_time if appt.queue_entry else None)
    when_t = f" الساعة {fmt_time(t)}" if t and lang == "ar" else (f" at {fmt_time(t, 'en')}" if t else "")
    if lang == "en":
        return (f"We're very sorry 🙏 {appt.doctor.name_en} won't be available on {when}"
                f"{' (' + reason + ')' if reason else ''}, so {appt.patient.name}'s booking{when_t} "
                f"has been cancelled. Would you like me to book another day?")
    return (f"نعتذر جدًا لحضرتك 🙏 {appt.doctor.name} معتذر يوم {when}"
            f"{' (' + reason + ')' if reason else ''}، فحجز {appt.patient.name}{when_t} اتلغى. "
            f"تحب أحجزلك في يوم تاني؟")


def notify_affected(session: Session, absence: DoctorAbsence, affected: list[Appointment],
                    notifier: Notifier) -> int:
    sent = 0
    now_utc = utcnow()
    for a in affected:
        conv = _conv_for(session, a.channel, a.owner_phone)
        lang = conv.language if conv else "ar"
        inside_window = bool(conv and conv.last_inbound_at
                             and now_utc - conv.last_inbound_at < timedelta(hours=23, minutes=30))
        try:
            # template params: {{1}} patient, {{2}} doctor, {{3}} date, {{4}} reason
            notifier.send_reminder(a.channel, a.owner_phone, absence_message(a, absence.reason, lang),
                                   [Button("REBOOK:%d" % a.id, "احجز يوم تاني" if lang == "ar" else "Rebook")],
                                   [a.patient.name, a.doctor.name, fmt_date(a.date), absence.reason or "ظرف طارئ"],
                                   inside_window, template="clinic_notice")
            sent += 1
        except Exception:
            log.exception("failed to notify patient about absence")
    absence.processed_at = utcnow()
    session.flush()
    return sent
