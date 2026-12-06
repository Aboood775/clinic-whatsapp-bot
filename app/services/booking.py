"""Book / cancel / reschedule. Every patient-facing operation is scoped to `owner_phone`.

Privacy rule: an appointment that belongs to another number is reported as *not found*
(identical to a non-existent id), so the bot can't even confirm it exists.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.config import get_clinic
from app.core.clock import now_local, utcnow
from app.core.errors import DoctorAbsent, InvalidRequest, NotFound, SlotUnavailable
from app.db.models import (ACTIVE_STATUSES, ARRIVED, BOOKED, CANCELLED, CONFIRMED, DONE,
                           NO_SHOW, VISIT_TYPES, Appointment, AuditLog, Doctor, Patient,
                           QueueEntry)
from app.services import availability as av
from app.services.pricing import PriceQuote, quote_price

log = logging.getLogger(__name__)

_REASON_MSG = {
    "doctor_inactive": ("الدكتور ده مش بيستقبل حجوزات حاليًا", "This doctor is not taking bookings"),
    "past_date": ("التاريخ ده عدى", "That date is in the past"),
    "too_far_ahead": ("الحجز متاح لحد {n} يوم قدام بس", "Bookings open only {n} days ahead"),
    "not_a_working_day": ("الدكتور مش موجود اليوم ده", "The doctor doesn't work on that day"),
    "doctor_absent": ("الدكتور معتذر اليوم ده", "The doctor is absent on that day"),
    "fully_booked": ("اليوم ده كامل العدد", "That day is fully booked"),
    "session_over": ("العيادة خلصت النهارده", "Today's session is over"),
}


def normalize_phone(phone: str) -> str:
    p = "".join(ch for ch in phone if ch.isdigit() or ch == ":" or ch.isalpha())
    if p.isdigit() and p.startswith("01") and len(p) == 11:  # local Egyptian -> international
        p = "2" + p
    return p


def _parse_day(day: date | str) -> date:
    if isinstance(day, date):
        return day
    try:
        return date.fromisoformat(day)
    except ValueError as e:
        raise InvalidRequest("التاريخ مش واضح (المطلوب YYYY-MM-DD)", "Invalid date (YYYY-MM-DD)") from e


def _parse_time(t: time | str | None) -> time | None:
    if t is None or isinstance(t, time):
        return t
    try:
        return time.fromisoformat(t.strip()[:5])
    except ValueError as e:
        raise InvalidRequest("الساعة مش واضحة (المطلوب HH:MM)", "Invalid time (HH:MM)") from e


def get_doctor(session: Session, doctor_id: int) -> Doctor:
    doc = session.get(Doctor, doctor_id)
    if doc is None or not doc.active:
        raise NotFound("الدكتور ده مش موجود", "Doctor not found")
    return doc


def find_patient(session: Session, owner_phone: str, name: str) -> Patient | None:
    return session.scalar(select(Patient).where(Patient.phone == owner_phone,
                                                Patient.name == name.strip()))


def _get_or_create_patient(session: Session, owner_phone: str, name: str, age: int | None) -> Patient:
    name = name.strip()
    if len(name) < 2:
        raise InvalidRequest("محتاجين اسم المريض", "Patient name is required")
    p = find_patient(session, owner_phone, name)
    if p is None:
        p = Patient(phone=owner_phone, name=name, age=age)
        session.add(p)
        session.flush()
    elif age and p.age != age:
        p.age = age
    return p


def _check_slot(session: Session, doctor: Doctor, day: date, start: time | None,
                now: datetime) -> dict:
    info = av.day_availability(session, doctor, day, now)
    if not info["open"]:
        reason = info.get("reason", "fully_booked")
        ar, en = _REASON_MSG.get(reason, ("الميعاد ده مش متاح", "Not available"))
        n = get_clinic().booking.max_days_ahead
        exc = DoctorAbsent if reason == "doctor_absent" else SlotUnavailable
        raise exc(ar.format(n=n), en.format(n=n), reason=reason)
    if doctor.booking_mode == "slots":
        if start is None:
            raise InvalidRequest("محتاجين نحدد الساعة", "A time slot is required",
                                 available_slots=info["slots_text"])
        if start not in info["slots"]:
            raise SlotUnavailable("الساعة دي مش متاحة", "That time slot is not available",
                                  available_slots=info["slots_text"])
    return info


def _check_duplicate(session: Session, owner_phone: str, patient_name: str, doctor_id: int,
                     day: date, exclude_id: int | None = None) -> None:
    q = (select(Appointment).join(Patient)
         .where(Appointment.owner_phone == owner_phone, Patient.name == patient_name.strip(),
                Appointment.doctor_id == doctor_id, Appointment.date == day,
                Appointment.status.in_(ACTIVE_STATUSES)))
    existing = session.scalar(q)
    if existing and existing.id != exclude_id:
        raise InvalidRequest("المريض ده عنده حجز بالفعل مع نفس الدكتور في نفس اليوم",
                             "This patient already has a booking with this doctor that day",
                             code="already_booked", appointment_id=existing.id)


def quote(session: Session, *, owner_phone: str, patient_name: str, age: int | None,
          doctor_id: int, day: date | str, start: time | str | None, visit_type: str,
          now: datetime | None = None) -> dict:
    """Validate a booking request and compute its price, without writing anything."""
    now = now or now_local()
    owner_phone = normalize_phone(owner_phone)
    day, start = _parse_day(day), _parse_time(start)
    if visit_type not in VISIT_TYPES:
        raise InvalidRequest("نوع الزيارة لازم يكون كشف أو إعادة أو استشارة",
                             "visit_type must be new, follow_up or consultation")
    doctor = get_doctor(session, doctor_id)
    info = _check_slot(session, doctor, day, start, now)
    _check_duplicate(session, owner_phone, patient_name, doctor.id, day)
    patient = find_patient(session, owner_phone, patient_name)
    pq: PriceQuote = quote_price(session, doctor, patient.id if patient else None, visit_type, day)
    out = {
        "doctor_id": doctor.id, "doctor": doctor.name, "doctor_en": doctor.name_en,
        "specialty": doctor.specialty, "date": day.isoformat(),
        "patient_name": patient_name.strip(), "age": age,
        "requested_visit_type": visit_type, "visit_type": pq.visit_type, "price": pq.price,
        "currency": get_clinic().clinic.currency, "booking_mode": doctor.booking_mode,
    }
    if pq.note_ar:
        out["price_note_ar"], out["price_note_en"] = pq.note_ar, pq.note_en
    if doctor.booking_mode == "slots":
        out["time"] = start.strftime("%H:%M")  # type: ignore[union-attr]
    else:
        out["expected_queue_number"] = info["next_queue_number"]
        out["estimated_arrival"] = info["estimated_arrival"]
    return out


def book(session: Session, *, owner_phone: str, patient_name: str, age: int | None,
         doctor_id: int, day: date | str, start: time | str | None, visit_type: str,
         channel: str = "whatsapp", created_via: str = "bot", now: datetime | None = None,
         notes: str = "") -> Appointment:
    now = now or now_local()
    owner_phone = normalize_phone(owner_phone)
    day, start = _parse_day(day), _parse_time(start)
    q = quote(session, owner_phone=owner_phone, patient_name=patient_name, age=age,
              doctor_id=doctor_id, day=day, start=start, visit_type=visit_type, now=now)
    doctor = get_doctor(session, doctor_id)

    for attempt in range(3):
        try:
            with session.begin_nested():
                patient = _get_or_create_patient(session, owner_phone, patient_name, age)
                appt = Appointment(
                    patient_id=patient.id, doctor_id=doctor.id, owner_phone=owner_phone, date=day,
                    start_time=start if doctor.booking_mode == "slots" else None,
                    visit_type=q["visit_type"], price=q["price"], status=BOOKED,
                    channel=channel, created_via=created_via, notes=notes)
                session.add(appt)
                session.flush()
                if doctor.booking_mode == "queue":
                    scheds = av.schedules_for(doctor, day)
                    number = av.next_queue_number(session, doctor.id, day)
                    est = av.estimated_time_for(doctor, scheds, number)
                    if day == now.date() and datetime.combine(day, est) < now:
                        est = now.time().replace(second=0, microsecond=0)
                    session.add(QueueEntry(appointment_id=appt.id, doctor_id=doctor.id, date=day,
                                           number=number, estimated_time=est))
                    session.flush()
            session.refresh(appt)
            log.info("appointment booked", extra={"event": "booked"})
            return appt
        except IntegrityError:
            if doctor.booking_mode == "queue" and attempt < 2:
                continue  # someone grabbed the same queue number concurrently -> retry
            raise SlotUnavailable("للأسف الميعاد ده لسه اتحجز حالًا، اختار ميعاد تاني",
                                  "That slot was just taken, please pick another one")
        except OperationalError as e:  # sqlite busy etc.
            raise SlotUnavailable("حصل ضغط على السيستم، جرب تاني", "System busy, please retry") from e
    raise SlotUnavailable("الميعاد مش متاح", "Slot unavailable")  # pragma: no cover


def get_owned(session: Session, owner_phone: str, appointment_id: int) -> Appointment:
    appt = session.get(Appointment, int(appointment_id))
    if appt is None or appt.owner_phone != normalize_phone(owner_phone):
        raise NotFound("مش لاقي حجز بالرقم ده على رقمك", "No such booking on your number")
    return appt


def list_for_owner(session: Session, owner_phone: str, upcoming_only: bool = True,
                   now: datetime | None = None) -> list[Appointment]:
    now = now or now_local()
    q = select(Appointment).where(Appointment.owner_phone == normalize_phone(owner_phone))
    if upcoming_only:
        q = q.where(Appointment.date >= now.date(), Appointment.status.in_(ACTIVE_STATUSES))
    return list(session.scalars(q.order_by(Appointment.date, Appointment.start_time)))


def cancel(session: Session, owner_phone: str | None, appointment_id: int, reason: str = "",
           by_staff: str | None = None, now: datetime | None = None) -> Appointment:
    """Patients cancel their own bookings; staff (by_staff=username) can cancel any."""
    now = now or now_local()
    if by_staff:
        appt = session.get(Appointment, int(appointment_id))
        if appt is None:
            raise NotFound("الحجز مش موجود", "Booking not found")
    else:
        appt = get_owned(session, owner_phone or "", appointment_id)
    if appt.status not in (BOOKED, CONFIRMED):
        raise InvalidRequest("الحجز ده مينفعش يتلغي (حالته: %s)" % appt.status,
                             f"This booking can't be cancelled (status: {appt.status})")
    if not by_staff:
        start = datetime.combine(appt.date, appt.start_time or (appt.queue_entry.estimated_time
                                                                if appt.queue_entry else time(0)))
        min_h = get_clinic().booking.cancel_min_hours
        if start - now < timedelta(hours=min_h) and start > now:
            raise InvalidRequest(f"مينفعش الإلغاء قبل الميعاد بأقل من {min_h} ساعة، كلم الاستقبال",
                                 f"Can't cancel less than {min_h}h before; please contact reception",
                                 code="too_late_to_cancel")
    appt.status = CANCELLED
    appt.cancelled_at = utcnow()
    appt.cancel_reason = reason or ("staff" if by_staff else "patient")
    session.add(AuditLog(actor=by_staff or "patient", action="appointment.cancel",
                         details={"appointment_id": appt.id}))
    session.flush()
    return appt


def reschedule(session: Session, owner_phone: str, appointment_id: int, new_day: date | str,
               new_start: time | str | None, now: datetime | None = None) -> Appointment:
    """Atomically book the new slot and cancel the old one."""
    now = now or now_local()
    old = get_owned(session, owner_phone, appointment_id)
    if old.status not in (BOOKED, CONFIRMED):
        raise InvalidRequest("الحجز ده مينفعش يتغير", "This booking can't be rescheduled")
    new_day, new_start = _parse_day(new_day), _parse_time(new_start)
    doctor = old.doctor
    _check_slot(session, doctor, new_day, new_start, now)
    _check_duplicate(session, old.owner_phone, old.patient.name, doctor.id, new_day, exclude_id=old.id)
    with session.begin_nested():
        old.status = CANCELLED
        old.cancelled_at = utcnow()
        old.cancel_reason = "rescheduled"
        session.flush()
        new = book(session, owner_phone=old.owner_phone, patient_name=old.patient.name,
                   age=old.patient.age, doctor_id=doctor.id, day=new_day, start=new_start,
                   visit_type=old.visit_type, channel=old.channel, now=now)
        new.rescheduled_from_id = old.id
        new.price = old.price  # keep the price agreed at the original booking
        session.flush()
    return new


def confirm_attendance(session: Session, owner_phone: str, appointment_id: int) -> Appointment:
    appt = get_owned(session, owner_phone, appointment_id)
    if appt.status == BOOKED:
        appt.status = CONFIRMED
        appt.confirmed_at = utcnow()
    elif appt.status != CONFIRMED:
        raise InvalidRequest("الحجز ده مش نشط", "This booking is not active")
    session.flush()
    return appt


def set_status_by_staff(session: Session, appointment_id: int, status: str, staff: str) -> Appointment:
    if status not in (ARRIVED, DONE, NO_SHOW, CONFIRMED, BOOKED):
        raise InvalidRequest("حالة غير صحيحة", "Invalid status")
    appt = session.get(Appointment, appointment_id)
    if appt is None:
        raise NotFound("الحجز مش موجود", "Booking not found")
    appt.status = status
    if status == ARRIVED:
        appt.arrived_at = utcnow()
    session.add(AuditLog(actor=staff, action=f"appointment.{status}",
                         details={"appointment_id": appt.id}))
    session.flush()
    return appt
