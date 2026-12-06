"""Visit pricing incl. the follow-up (إعادة) window rule. The LLM never computes prices."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (ARRIVED, DONE, VISIT_FOLLOW_UP, VISIT_NEW, VISIT_TYPES, Appointment,
                           Doctor)
from app.core.errors import InvalidRequest


@dataclass
class PriceQuote:
    visit_type: str          # effective visit type (may change follow_up -> new)
    price: int
    note_ar: str = ""
    note_en: str = ""


def last_completed_new_visit(session: Session, doctor_id: int, patient_id: int,
                             before: date) -> Appointment | None:
    return session.scalar(
        select(Appointment).where(
            Appointment.doctor_id == doctor_id, Appointment.patient_id == patient_id,
            Appointment.visit_type == VISIT_NEW, Appointment.status.in_((DONE, ARRIVED)),
            Appointment.date <= before)
        .order_by(Appointment.date.desc()).limit(1))


def quote_price(session: Session, doctor: Doctor, patient_id: int | None, visit_type: str,
                day: date) -> PriceQuote:
    if visit_type not in VISIT_TYPES:
        raise InvalidRequest("نوع الزيارة غير معروف", "Unknown visit type")
    if visit_type != VISIT_FOLLOW_UP:
        return PriceQuote(visit_type, doctor.price_for(visit_type))

    window = doctor.follow_up_window_days
    last = last_completed_new_visit(session, doctor.id, patient_id, day) if patient_id else None
    if last and (day - last.date).days <= window:
        price = doctor.price_follow_up
        note_ar = "الإعادة مجانية" if price == 0 else f"سعر الإعادة {price} جنيه"
        note_ar += f" لأنها خلال {window} يوم من الكشف ({last.date.isoformat()})"
        return PriceQuote(VISIT_FOLLOW_UP, price, note_ar,
                          f"Follow-up within {window} days of the visit on {last.date.isoformat()}")
    if last:
        return PriceQuote(VISIT_NEW, doctor.price_new,
                          f"الإعادة بتكون خلال {window} يوم من الكشف، وآخر كشف كان {last.date.isoformat()}، "
                          f"فهتتحسب كشف جديد",
                          f"Follow-up window ({window} days) has passed, so this is charged as a new visit")
    return PriceQuote(VISIT_NEW, doctor.price_new,
                      "مفيش كشف سابق مسجل عندنا مع الدكتور ده، فهتتحسب كشف جديد",
                      "No previous visit with this doctor on record, so this is charged as a new visit")
