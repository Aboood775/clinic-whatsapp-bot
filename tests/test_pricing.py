from datetime import date

from app.db.models import DONE, VISIT_FOLLOW_UP, VISIT_NEW, Appointment, Patient
from app.services import booking
from app.services.pricing import quote_price
from tests.conftest import ALICE, SUN, TUE, doctor


def _past_visit(db, doc, visit_date: date, status=DONE, phone=ALICE, name="ليلى"):
    p = booking.find_patient(db, phone, name) or Patient(phone=phone, name=name, age=5)
    db.add(p)
    db.flush()
    db.add(Appointment(patient_id=p.id, doctor_id=doc.id, owner_phone=phone, date=visit_date,
                       start_time=None, visit_type=VISIT_NEW, price=doc.price_new, status=status))
    db.flush()
    return p


def test_follow_up_inside_window_gets_follow_up_price(db):
    peds = doctor(db, "pediatrics")  # follow_up 100, window 10 days
    p = _past_visit(db, peds, date(2026, 11, 17))
    q = quote_price(db, peds, p.id, VISIT_FOLLOW_UP, TUE)  # 7 days later
    assert (q.visit_type, q.price) == (VISIT_FOLLOW_UP, 100)


def test_free_follow_up(db):
    derm = doctor(db, "dermatology")  # follow_up 0, window 14
    p = _past_visit(db, derm, date(2026, 11, 14))
    q = quote_price(db, derm, p.id, VISIT_FOLLOW_UP, TUE)
    assert q.price == 0 and "مجانية" in q.note_ar


def test_follow_up_on_window_boundary_is_included(db):
    peds = doctor(db, "pediatrics")
    p = _past_visit(db, peds, date(2026, 11, 14))
    assert quote_price(db, peds, p.id, VISIT_FOLLOW_UP, date(2026, 11, 24)).price == 100  # day 10


def test_follow_up_after_window_is_charged_as_new_visit(db):
    peds = doctor(db, "pediatrics")
    p = _past_visit(db, peds, date(2026, 11, 1))
    q = quote_price(db, peds, p.id, VISIT_FOLLOW_UP, TUE)
    assert (q.visit_type, q.price) == (VISIT_NEW, 300)
    assert "كشف جديد" in q.note_ar


def test_follow_up_without_previous_visit_is_new(db):
    peds = doctor(db, "pediatrics")
    q = quote_price(db, peds, None, VISIT_FOLLOW_UP, TUE)
    assert (q.visit_type, q.price) == (VISIT_NEW, 300)


def test_follow_up_with_a_different_doctor_does_not_count(db):
    peds, derm = doctor(db, "pediatrics"), doctor(db, "dermatology")
    p = _past_visit(db, derm, date(2026, 11, 20))
    assert quote_price(db, peds, p.id, VISIT_FOLLOW_UP, TUE).visit_type == VISIT_NEW


def test_no_show_visit_does_not_open_a_follow_up_window(db):
    peds = doctor(db, "pediatrics")
    p = _past_visit(db, peds, date(2026, 11, 20), status="no_show")
    assert quote_price(db, peds, p.id, VISIT_FOLLOW_UP, TUE).price == 300


def test_booking_stores_quoted_price(db):
    peds = doctor(db, "pediatrics")
    _past_visit(db, peds, date(2026, 11, 20))
    appt = booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id,
                        day=SUN, start="16:00", visit_type=VISIT_FOLLOW_UP)
    assert appt.visit_type == VISIT_FOLLOW_UP and appt.price == 100
