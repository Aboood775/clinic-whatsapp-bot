"""Which days/slots a doctor can take bookings on (schedule − absences − bookings − past)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import WEEKDAY_AR, get_clinic
from app.core.clock import now_local
from app.db.models import (ACTIVE_STATUSES, CANCELLED, CANCELLED_BY_CLINIC, Appointment, Doctor,
                           DoctorAbsence, DoctorSchedule, QueueEntry)
from app.services.formatting import fmt_time


def schedules_for(doctor: Doctor, day: date) -> list[DoctorSchedule]:
    return sorted((s for s in doctor.schedules if s.weekday == day.weekday()),
                  key=lambda s: s.start_time)


def absence_on(session: Session, doctor_id: int, day: date) -> DoctorAbsence | None:
    return session.scalar(select(DoctorAbsence).where(
        DoctorAbsence.doctor_id == doctor_id,
        DoctorAbsence.date_from <= day, DoctorAbsence.date_to >= day))


def slot_grid(doctor: Doctor, sched: DoctorSchedule) -> list[time]:
    out: list[time] = []
    step = timedelta(minutes=doctor.slot_minutes)
    cur = datetime.combine(date.min, sched.start_time)
    end = datetime.combine(date.min, sched.end_time)
    while cur + step <= end:
        out.append(cur.time())
        cur += step
    return out


def booked_times(session: Session, doctor_id: int, day: date) -> set[time]:
    rows = session.scalars(select(Appointment.start_time).where(
        Appointment.doctor_id == doctor_id, Appointment.date == day,
        Appointment.status.in_(ACTIVE_STATUSES), Appointment.start_time.is_not(None)))
    return set(rows)


def queue_capacity(doctor: Doctor, scheds: list[DoctorSchedule]) -> int:
    total = 0
    for s in scheds:
        if s.max_patients:
            total += s.max_patients
        else:
            minutes = (datetime.combine(date.min, s.end_time) - datetime.combine(date.min, s.start_time)).seconds // 60
            total += max(minutes // max(doctor.avg_minutes_per_patient, 1), 1)
    return total


def queue_taken(session: Session, doctor_id: int, day: date) -> int:
    """Bookings that still occupy a place in the day's queue (cancelled ones free capacity)."""
    return session.scalar(select(func.count()).select_from(Appointment).where(
        Appointment.doctor_id == doctor_id, Appointment.date == day,
        Appointment.status.not_in((CANCELLED, CANCELLED_BY_CLINIC)))) or 0


def next_queue_number(session: Session, doctor_id: int, day: date) -> int:
    """Numbers are never reused, even after a cancellation (patients already know their number)."""
    current = session.scalar(select(func.max(QueueEntry.number)).where(
        QueueEntry.doctor_id == doctor_id, QueueEntry.date == day))
    return (current or 0) + 1


def estimated_time_for(doctor: Doctor, scheds: list[DoctorSchedule], number: int) -> time:
    """Estimated arrival for queue number N = session start + (N-1) * avg minutes.
    Spills into later sessions of the same day if the first one is full."""
    remaining = number - 1
    for s in scheds:
        cap = queue_capacity(doctor, [s])
        if remaining < cap:
            t = datetime.combine(date.min, s.start_time) + timedelta(
                minutes=remaining * doctor.avg_minutes_per_patient)
            return t.time()
        remaining -= cap
    return scheds[-1].start_time if scheds else time(0, 0)


def day_availability(session: Session, doctor: Doctor, day: date, now: datetime | None = None) -> dict:
    """Availability of one doctor on one day. Never raises; `open` + `reason` explain."""
    now = now or now_local()
    cfg = get_clinic().booking
    info: dict = {"date": day.isoformat(), "weekday": WEEKDAY_AR[day.weekday()], "open": False,
                  "booking_mode": doctor.booking_mode}
    scheds = schedules_for(doctor, day)
    if not doctor.active:
        info["reason"] = "doctor_inactive"
        return info
    if day < now.date():
        info["reason"] = "past_date"
        return info
    if day > now.date() + timedelta(days=cfg.max_days_ahead):
        info["reason"] = "too_far_ahead"
        return info
    if not scheds:
        info["reason"] = "not_a_working_day"
        return info
    absence = absence_on(session, doctor.id, day)
    if absence:
        info["reason"] = "doctor_absent"
        info["absence_reason"] = absence.reason
        return info

    info["hours"] = [f"{fmt_time(s.start_time)} - {fmt_time(s.end_time)}" for s in scheds]
    earliest = now + timedelta(minutes=cfg.min_minutes_before_slot)

    if doctor.booking_mode == "slots":
        taken = booked_times(session, doctor.id, day)
        free = [t for s in scheds for t in slot_grid(doctor, s)
                if t not in taken and datetime.combine(day, t) >= earliest]
        info["slots"] = free
        info["slots_text"] = [t.strftime("%H:%M") for t in free]
        info["open"] = bool(free)
        if not free:
            info["reason"] = "fully_booked"
        return info

    # queue mode
    last_end = max(datetime.combine(day, s.end_time) for s in scheds)
    if last_end <= earliest:
        info["reason"] = "session_over"
        return info
    capacity = queue_capacity(doctor, scheds)
    taken = queue_taken(session, doctor.id, day)
    remaining = capacity - taken
    info["capacity"] = capacity
    info["remaining"] = max(remaining, 0)
    if remaining <= 0:
        info["reason"] = "fully_booked"
        return info
    number = next_queue_number(session, doctor.id, day)
    est = estimated_time_for(doctor, scheds, number)
    if day == now.date() and datetime.combine(day, est) < now:
        est = now.time().replace(second=0, microsecond=0)
    info["next_queue_number"] = number
    info["estimated_arrival"] = est.strftime("%H:%M")
    info["open"] = True
    return info


def availability(session: Session, doctor: Doctor, date_from: date, days: int = 7,
                 only_open: bool = True) -> list[dict]:
    days = max(1, min(days, get_clinic().booking.max_days_ahead + 1))
    out = []
    for i in range(days):
        info = day_availability(session, doctor, date_from + timedelta(days=i))
        if info["open"] or not only_open:
            if "slots" in info:
                info = {**info, "slots": info["slots_text"]}
                info.pop("slots_text", None)
            out.append(info)
    return out
