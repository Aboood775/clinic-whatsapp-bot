import pytest

from app.core.errors import NotFound
from app.db.models import BOOKED
from app.services import booking
from tests.conftest import ALICE, BOB, SUN, TUE, doctor


@pytest.fixture
def alice_booking(db):
    peds = doctor(db, "pediatrics")
    return booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id,
                        day=TUE, start="16:00", visit_type="new")


def test_other_number_cannot_see_bookings(db, alice_booking):
    assert booking.list_for_owner(db, BOB) == []
    assert [a.id for a in booking.list_for_owner(db, ALICE)] == [alice_booking.id]


def test_other_number_cannot_cancel(db, alice_booking):
    with pytest.raises(NotFound):
        booking.cancel(db, BOB, alice_booking.id)
    assert alice_booking.status == BOOKED


def test_other_number_cannot_reschedule_or_confirm(db, alice_booking):
    with pytest.raises(NotFound):
        booking.reschedule(db, BOB, alice_booking.id, SUN, "17:00")
    with pytest.raises(NotFound):
        booking.confirm_attendance(db, BOB, alice_booking.id)


def test_not_found_message_is_identical_for_foreign_and_missing_ids(db, alice_booking):
    with pytest.raises(NotFound) as foreign:
        booking.get_owned(db, BOB, alice_booking.id)
    with pytest.raises(NotFound) as missing:
        booking.get_owned(db, BOB, 987654)
    assert foreign.value.message_ar == missing.value.message_ar


def test_local_and_international_formats_are_the_same_owner(db, alice_booking):
    assert booking.list_for_owner(db, "01011111111")  # 010... == 2010...
