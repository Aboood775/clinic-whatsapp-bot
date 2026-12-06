"""Bootstrap the DB from clinic.yaml (idempotent) and create the first admin user."""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import WEEKDAYS, ClinicConfig, Settings
from app.core.security import hash_password
from app.db.models import Doctor, DoctorSchedule, StaffUser

log = logging.getLogger(__name__)


def sync_doctors(session: Session, clinic: ClinicConfig, overwrite: bool = False) -> int:
    """Insert doctors missing from the DB. With overwrite=True also refresh existing ones."""
    created = 0
    for d in clinic.doctors:
        doc = session.scalar(select(Doctor).where(Doctor.key == d.key))
        if doc and not overwrite:
            continue
        if doc is None:
            doc = Doctor(key=d.key)
            session.add(doc)
            created += 1
        doc.name, doc.name_en = d.name, d.name_en
        doc.specialty, doc.specialty_en, doc.title = d.specialty, d.specialty_en, d.title
        doc.booking_mode = d.booking_mode
        doc.slot_minutes, doc.avg_minutes_per_patient = d.slot_minutes, d.avg_minutes_per_patient
        doc.price_new, doc.price_follow_up = d.prices.new, d.prices.follow_up
        doc.price_consultation = d.prices.consultation
        doc.follow_up_window_days = d.follow_up_window_days
        doc.active = True
        doc.schedules.clear()
        for s in d.schedule:
            doc.schedules.append(DoctorSchedule(weekday=WEEKDAYS[s.day], start_time=s.start,
                                                end_time=s.end, max_patients=s.max_patients))
    session.flush()
    return created


def ensure_admin(session: Session, settings: Settings) -> None:
    if session.scalar(select(StaffUser).limit(1)) is not None:
        return
    session.add(StaffUser(username=settings.admin_username,
                          password_hash=hash_password(settings.admin_password), role="admin"))
    log.info("created initial admin user", extra={"event": "admin_created"})
    session.flush()
