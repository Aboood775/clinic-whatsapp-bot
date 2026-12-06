from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.agent.llm import set_provider
from app.agent.llm.fake import FakeProvider
from app.agent.orchestrator import handle_incoming
from app.channels.base import IncomingMessage
from app.core.clock import local_to_utc
from app.db.models import CANCELLED, CONFIRMED, DONE, NO_SHOW, Appointment, Conversation
from app.scheduler.jobs import mark_no_shows, send_due_reminders
from app.services import booking
from tests.conftest import ALICE, SAT, TUE, doctor


@pytest.fixture
def peds_tuesday(db):
    peds = doctor(db, "pediatrics")
    a = booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id, day=TUE,
                     start="16:00", visit_type="new")
    db.commit()
    return a


MON_1605 = datetime(2026, 11, 23, 16, 5)   # ~24h before Tue 16:00
TUE_0810 = datetime(2026, 11, 24, 8, 10)   # morning of


def test_day_before_reminder_sent_once_with_buttons(db, notifier, peds_tuesday):
    assert send_due_reminders(db, notifier, datetime(2026, 11, 23, 12, 0)) == {"day_before": 0, "morning": 0}
    assert send_due_reminders(db, notifier, MON_1605)["day_before"] == 1
    assert send_due_reminders(db, notifier, MON_1605 + timedelta(minutes=5))["day_before"] == 0
    msg = notifier.sent[0]
    assert msg["to"] == ALICE and "بكرة" in msg["text"]
    assert msg["buttons"] == [f"CONFIRM:{peds_tuesday.id}", f"CANCEL:{peds_tuesday.id}"]


def test_morning_reminder(db, notifier, peds_tuesday):
    send_due_reminders(db, notifier, MON_1605)
    r = send_due_reminders(db, notifier, TUE_0810)
    assert r == {"day_before": 0, "morning": 1}
    assert "النهارده" in notifier.sent[-1]["text"]


def test_outside_24h_window_uses_template(db, notifier, peds_tuesday):
    send_due_reminders(db, notifier, MON_1605)
    assert notifier.sent[0]["kind"] == "template"  # patient never messaged -> template required


def test_inside_24h_window_uses_interactive_buttons(db, notifier, peds_tuesday):
    conv = Conversation(channel="whatsapp", phone=ALICE, last_inbound_at=local_to_utc(MON_1605 - timedelta(hours=2)))
    db.add(conv)
    db.commit()
    send_due_reminders(db, notifier, MON_1605)
    assert notifier.sent[0]["kind"] == "reminder"


def test_queue_reminder_mentions_number(db, notifier):
    internal = doctor(db, "internal")
    booking.book(db, owner_phone=ALICE, patient_name="أحمد", age=50, doctor_id=internal.id, day=SAT,
                 start=None, visit_type="new")
    db.commit()
    send_due_reminders(db, notifier, datetime(2026, 11, 27, 17, 5))
    assert "رقم الدور 1" in notifier.sent[0]["text"]


def test_confirm_and_cancel_buttons(engine, db, notifier, peds_tuesday):
    set_provider(FakeProvider())
    try:
        out = handle_incoming(IncomingMessage(channel="whatsapp", phone=ALICE, text="تأكيد الحضور",
                                              button_payload=f"CONFIRM:{peds_tuesday.id}", message_id="b1"))
        assert "اتأكد" in out[0].text
        db.refresh(peds_tuesday)
        assert peds_tuesday.status == CONFIRMED
        db.commit()
        out = handle_incoming(IncomingMessage(channel="whatsapp", phone=ALICE, text="إلغاء",
                                              button_payload=f"CANCEL:{peds_tuesday.id}", message_id="b2"))
        assert "إلغاء" in out[0].text
        db.refresh(peds_tuesday)
        assert peds_tuesday.status == CANCELLED
    finally:
        set_provider(None)


def test_button_from_another_number_cannot_cancel(engine, db, notifier, peds_tuesday):
    set_provider(FakeProvider())
    try:
        out = handle_incoming(IncomingMessage(channel="whatsapp", phone="201099999999", text="",
                                              button_payload=f"CANCEL:{peds_tuesday.id}", message_id="b3"))
        assert "مش لاقي" in out[0].text
        db.refresh(peds_tuesday)
        assert peds_tuesday.status == "booked"
    finally:
        set_provider(None)


def test_no_show_marking(db, peds_tuesday):
    assert mark_no_shows(db, datetime(2026, 11, 24, 22, 0)) == 0      # before cutoff hour
    assert mark_no_shows(db, datetime(2026, 11, 24, 23, 30)) == 1
    db.refresh(peds_tuesday)
    assert peds_tuesday.status == NO_SHOW


def test_done_visits_are_not_marked_no_show(db, peds_tuesday):
    peds_tuesday.status = DONE
    db.flush()
    assert mark_no_shows(db, datetime(2026, 11, 25, 9, 0)) == 0
