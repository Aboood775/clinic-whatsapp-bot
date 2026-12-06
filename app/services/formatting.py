"""Human-friendly (WhatsApp-style) formatting of dates, times and bookings."""
from __future__ import annotations

from datetime import date, time

from app.config import WEEKDAY_AR, WEEKDAY_EN
from app.db.models import VISIT_AR, VISIT_EN, Appointment


def fmt_time(t: time | None, lang: str = "ar") -> str:
    if t is None:
        return ""
    h = t.hour % 12 or 12
    suffix = ("م" if t.hour >= 12 else "ص") if lang == "ar" else ("PM" if t.hour >= 12 else "AM")
    return f"{h}:{t.minute:02d} {suffix}"


def fmt_date(d: date, lang: str = "ar") -> str:
    if lang == "ar":
        return f"{WEEKDAY_AR[d.weekday()]} {d.day}/{d.month}"
    return f"{WEEKDAY_EN[d.weekday()]} {d.day}/{d.month}"


def appointment_dict(appt: Appointment, lang: str = "ar") -> dict:
    """Serializable summary used by tools (never includes other patients' data)."""
    d = {
        "appointment_id": appt.id,
        "patient_name": appt.patient.name,
        "doctor": appt.doctor.name if lang == "ar" else appt.doctor.name_en,
        "specialty": appt.doctor.specialty if lang == "ar" else appt.doctor.specialty_en,
        "date": appt.date.isoformat(),
        "date_text": fmt_date(appt.date, lang),
        "visit_type": appt.visit_type,
        "visit_type_text": (VISIT_AR if lang == "ar" else VISIT_EN)[appt.visit_type],
        "price": appt.price,
        "status": appt.status,
        "booking_mode": appt.doctor.booking_mode,
    }
    if appt.start_time:
        d["time"] = appt.start_time.strftime("%H:%M")
        d["time_text"] = fmt_time(appt.start_time, lang)
    if appt.queue_entry:
        d["queue_number"] = appt.queue_entry.number
        d["estimated_arrival"] = appt.queue_entry.estimated_time.strftime("%H:%M")
        d["estimated_arrival_text"] = fmt_time(appt.queue_entry.estimated_time, lang)
    return d
