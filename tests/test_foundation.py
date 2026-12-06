from sqlalchemy import func, select

from app.config import get_clinic
from app.db.models import Doctor, DoctorSchedule, StaffUser
from app.db.seed import sync_doctors


def test_clinic_yaml_is_valid():
    cfg = get_clinic()
    assert cfg.clinic.timezone == "Africa/Cairo"
    assert len(cfg.doctors) == 3
    assert {d.booking_mode for d in cfg.doctors} == {"queue", "slots"}


def test_seed_creates_doctors_schedules_and_admin(db):
    assert db.scalar(select(func.count()).select_from(Doctor)) == 3
    assert db.scalar(select(func.count()).select_from(DoctorSchedule)) == 9
    assert db.scalar(select(StaffUser)).role == "admin"


def test_seed_is_idempotent(db):
    assert sync_doctors(db, get_clinic()) == 0
    assert db.scalar(select(func.count()).select_from(Doctor)) == 3
