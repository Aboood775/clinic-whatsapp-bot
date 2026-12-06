import threading
from datetime import time

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.errors import InvalidRequest, NotFound, SlotUnavailable
from app.db import session as dbsession
from app.db.models import BOOKED, CANCELLED, Appointment
from app.services import availability, booking
from tests.conftest import ALICE, BOB, MON, SUN, TUE, doctor


def _book(db, phone, name, doc, day, start, visit="new"):
    return booking.book(db, owner_phone=phone, patient_name=name, age=30, doctor_id=doc.id,
                        day=day, start=start, visit_type=visit)


# ------------------------------------------------------------- no double-booking

def test_same_slot_cannot_be_booked_twice(db):
    peds = doctor(db, "pediatrics")
    _book(db, ALICE, "ليلى", peds, TUE, "16:00")
    with pytest.raises(SlotUnavailable):
        _book(db, BOB, "مازن", peds, TUE, "16:00")


def test_db_unique_index_blocks_double_booking_even_if_checks_are_bypassed(db):
    peds = doctor(db, "pediatrics")
    a = _book(db, ALICE, "ليلى", peds, TUE, "16:00")
    db.commit()
    db.add(Appointment(patient_id=a.patient_id, doctor_id=peds.id, owner_phone=BOB, date=TUE,
                       start_time=time(16, 0), visit_type="new", price=300, status=BOOKED))
    with pytest.raises(IntegrityError):
        db.flush()


def test_concurrent_bookings_for_same_slot_only_one_wins(engine):
    results = []

    def worker(phone, name):
        s = dbsession.SessionLocal()
        try:
            peds = doctor(s, "pediatrics")
            _book(s, phone, name, peds, TUE, "17:00")
            s.commit()
            results.append("ok")
        except SlotUnavailable:
            s.rollback()
            results.append("taken")
        finally:
            s.close()

    threads = [threading.Thread(target=worker, args=(f"2010333333{i:02d}", f"patient {i}")) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 1
    assert results.count("taken") == 5


def test_cancelled_slot_becomes_available_again(db):
    peds = doctor(db, "pediatrics")
    a = _book(db, ALICE, "ليلى", peds, TUE, "16:00")
    booking.cancel(db, ALICE, a.id)
    b = _book(db, BOB, "مازن", peds, TUE, "16:00")
    assert b.status == BOOKED


def test_slot_must_be_on_the_grid_and_in_working_hours(db):
    peds = doctor(db, "pediatrics")
    with pytest.raises(SlotUnavailable):
        _book(db, ALICE, "ليلى", peds, TUE, "16:07")
    with pytest.raises(SlotUnavailable):
        _book(db, ALICE, "ليلى", peds, TUE, "21:00")


def test_cannot_book_on_non_working_day_or_past(db):
    peds = doctor(db, "pediatrics")
    with pytest.raises(SlotUnavailable) as e:
        _book(db, ALICE, "ليلى", peds, MON, "16:00")  # pediatrics doesn't work Mondays
    assert e.value.extra["reason"] == "not_a_working_day"
    with pytest.raises(SlotUnavailable):
        _book(db, ALICE, "ليلى", peds, "2026-11-19", "16:00")  # past


def test_same_patient_same_doctor_same_day_rejected(db):
    peds = doctor(db, "pediatrics")
    _book(db, ALICE, "ليلى", peds, TUE, "16:00")
    with pytest.raises(InvalidRequest) as e:
        _book(db, ALICE, "ليلى", peds, TUE, "16:30")
    assert e.value.code == "already_booked"
    # ...but a sibling on the same number can book
    _book(db, ALICE, "آدم", peds, TUE, "16:30")


def test_available_slots_exclude_booked(db):
    peds = doctor(db, "pediatrics")
    before = availability.day_availability(db, peds, SUN)["slots_text"]
    _book(db, ALICE, "ليلى", peds, SUN, "16:00")
    after = availability.day_availability(db, peds, SUN)["slots_text"]
    assert "16:00" in before and "16:00" not in after
    assert len(before) == 16  # 4 hours / 15 minutes


def test_reschedule_moves_booking_atomically(db):
    peds = doctor(db, "pediatrics")
    a = _book(db, ALICE, "ليلى", peds, TUE, "16:00")
    new = booking.reschedule(db, ALICE, a.id, SUN, "18:00")
    db.refresh(a)
    assert a.status == CANCELLED and new.status == BOOKED
    assert new.rescheduled_from_id == a.id
    assert "16:00" in availability.day_availability(db, peds, TUE)["slots_text"]


def test_missing_doctor(db):
    with pytest.raises(NotFound):
        booking.book(db, owner_phone=ALICE, patient_name="x y", age=1, doctor_id=999,
                     day=TUE, start="16:00", visit_type="new")
