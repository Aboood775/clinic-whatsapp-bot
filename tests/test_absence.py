import pytest

from app.core.errors import DoctorAbsent
from app.db.models import BOOKED, CANCELLED_BY_CLINIC
from app.services import absences, availability, booking
from tests.conftest import ALICE, BOB, SAT, SUN, TUE, doctor


def test_absence_blocks_slots_and_booking(db):
    derm = doctor(db, "dermatology")
    absences.add_absence(db, derm.id, TUE, TUE, "مؤتمر طبي")
    info = availability.day_availability(db, derm, TUE)
    assert not info["open"] and info["reason"] == "doctor_absent"
    with pytest.raises(DoctorAbsent):
        booking.book(db, owner_phone=ALICE, patient_name="سارة", age=25, doctor_id=derm.id,
                     day=TUE, start="18:00", visit_type="new")


def test_absence_cancels_existing_bookings_and_notifies_patients(db, notifier):
    derm, peds = doctor(db, "dermatology"), doctor(db, "pediatrics")
    a = booking.book(db, owner_phone=ALICE, patient_name="سارة", age=25, doctor_id=derm.id,
                     day=SAT, start="18:00", visit_type="new")
    b = booking.book(db, owner_phone=BOB, patient_name="كريم", age=30, doctor_id=derm.id,
                     day=TUE, start="18:20", visit_type="new")
    other = booking.book(db, owner_phone=BOB, patient_name="كريم", age=30, doctor_id=peds.id,
                         day=SUN, start="16:00", visit_type="new")

    absence, affected = absences.add_absence(db, derm.id, TUE, SAT, "إجازة")
    assert {x.id for x in affected} == {a.id, b.id}
    sent = absences.notify_affected(db, absence, affected, notifier)

    assert sent == 2
    assert a.status == CANCELLED_BY_CLINIC and b.status == CANCELLED_BY_CLINIC
    assert other.status == BOOKED  # other doctor untouched
    recipients = {m["to"] for m in notifier.sent}
    assert recipients == {ALICE, BOB}
    assert all("معتذر" in m["text"] for m in notifier.sent)
    # patients never messaged -> outside WhatsApp's 24h window -> approved template required
    assert all(m["kind"] == "template" and m["template"] == "clinic_notice" for m in notifier.sent)
    assert notifier.sent[0]["buttons"][0].startswith("REBOOK:")
    assert absence.processed_at is not None


def test_days_outside_absence_stay_open(db):
    derm = doctor(db, "dermatology")
    absences.add_absence(db, derm.id, TUE, TUE, "")
    assert availability.day_availability(db, derm, SAT)["open"]
