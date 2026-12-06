from datetime import datetime, time

import pytest

from app.core.errors import SlotUnavailable
from app.services import availability, booking
from tests.conftest import ALICE, BOB, MON, SAT, WED, doctor


def _q(db, phone, name, day):
    doc = doctor(db, "internal")
    return booking.book(db, owner_phone=phone, patient_name=name, age=40, doctor_id=doc.id,
                        day=day, start=None, visit_type="new")


def test_queue_numbers_are_sequential_with_estimated_time(db):
    a = _q(db, ALICE, "أحمد", SAT)
    b = _q(db, BOB, "محمود", SAT)
    c = _q(db, ALICE, "سعاد", SAT)
    assert [x.queue_entry.number for x in (a, b, c)] == [1, 2, 3]
    # 17:00 start, 10 min / patient
    assert [x.queue_entry.estimated_time for x in (a, b, c)] == [time(17, 0), time(17, 10), time(17, 20)]
    assert a.start_time is None


def test_queue_numbering_is_per_doctor_per_day(db):
    a = _q(db, ALICE, "أحمد", SAT)
    b = _q(db, BOB, "محمود", WED)
    assert a.queue_entry.number == 1 and b.queue_entry.number == 1


def test_cancelled_numbers_are_not_reused(db):
    a = _q(db, ALICE, "أحمد", SAT)
    _q(db, BOB, "محمود", SAT)
    booking.cancel(db, ALICE, a.id)
    c = _q(db, ALICE, "سعاد", SAT)
    assert c.queue_entry.number == 3


def test_queue_capacity_is_enforced(db):
    doc = doctor(db, "internal")
    for s in doc.schedules:
        s.max_patients = 2
    db.flush()
    _q(db, ALICE, "أحمد", SAT)
    _q(db, BOB, "محمود", SAT)
    with pytest.raises(SlotUnavailable) as e:
        _q(db, ALICE, "سعاد", SAT)
    assert e.value.extra["reason"] == "fully_booked"


def test_queue_availability_reports_next_number(db):
    doc = doctor(db, "internal")
    _q(db, ALICE, "أحمد", SAT)
    info = availability.day_availability(db, doc, SAT)
    assert info["next_queue_number"] == 2
    assert info["estimated_arrival"] == "17:10"
    assert info["remaining"] == 24


def test_same_day_booking_after_session_started_estimates_now(db):
    doc = doctor(db, "internal")
    now = datetime(2026, 11, 23, 18, 0)  # Monday, session 17-21 running
    appt = booking.book(db, owner_phone=ALICE, patient_name="أحمد", age=40, doctor_id=doc.id,
                        day=MON, start=None, visit_type="new", now=now)
    assert appt.queue_entry.estimated_time == time(18, 0)
