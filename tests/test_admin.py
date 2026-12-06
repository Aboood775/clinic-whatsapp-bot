import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.admin.auth import login_limiter
from app.admin.routes import mount_admin
from app.db.models import ARRIVED, CANCELLED_BY_CLINIC, DONE, Appointment, Conversation, Handoff, Message
from app.services import booking, metrics
from tests.conftest import ALICE, BOB, MON, TUE, doctor


@pytest.fixture
def app_client(engine, notifier):
    login_limiter.reset()
    app = FastAPI()
    mount_admin(app)
    with TestClient(app) as c:
        yield c


def csrf_of(html: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


@pytest.fixture
def admin(app_client):
    page = app_client.get("/admin/login")
    r = app_client.post("/admin/login", data={"username": "admin", "password": "admin-pass",
                                              "csrf_token": csrf_of(page.text)}, follow_redirects=False)
    assert r.status_code == 303
    app_client.csrf = csrf_of(app_client.get("/admin/doctors").text)
    return app_client


def test_pages_require_login(app_client):
    for path in ("/admin", "/admin/appointments", "/admin/conversations", "/admin/doctors", "/admin/kb",
                 "/admin/metrics.json"):
        r = app_client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login", path


def test_wrong_password_and_csrf(app_client):
    page = app_client.get("/admin/login")
    r = app_client.post("/admin/login", data={"username": "admin", "password": "nope",
                                              "csrf_token": csrf_of(page.text)})
    assert "غلط" in r.text
    r = app_client.post("/admin/login", data={"username": "admin", "password": "admin-pass",
                                              "csrf_token": "forged"})
    assert r.status_code == 403


def test_all_pages_render(admin, db):
    peds = doctor(db, "pediatrics")
    booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id, day=TUE,
                 start="16:00", visit_type="new")
    db.commit()
    for path in ("/admin", f"/admin/appointments?day={TUE}&doctor_id={peds.id}", "/admin/conversations",
                 "/admin/doctors", "/admin/kb", "/admin/metrics.json"):
        r = admin.get(path)
        assert r.status_code == 200, path
    assert "ليلى" in admin.get(f"/admin/appointments?day={TUE}&doctor_id={peds.id}").text


def test_mark_arrived_then_done_via_htmx(admin, db):
    peds = doctor(db, "pediatrics")
    a = booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id, day=TUE,
                     start="16:00", visit_type="new")
    db.commit()
    h = {"X-CSRF-Token": admin.csrf, "HX-Request": "true"}
    assert "وصل" in admin.post(f"/admin/appointments/{a.id}/status", data={"status": "arrived"}, headers=h).text
    admin.post(f"/admin/appointments/{a.id}/status", data={"status": "done"}, headers=h)
    db.refresh(a)
    assert a.status == DONE


def test_staff_booking_and_absence_notifies_patients(admin, db, notifier):
    derm = doctor(db, "dermatology")
    r = admin.post("/admin/appointments/new", data={"csrf_token": admin.csrf, "doctor_id": derm.id,
                                                     "day": TUE.isoformat(), "start": "18:00",
                                                     "patient_name": "منى", "age": 30, "phone": "01033333333",
                                                     "visit_type": "new"}, follow_redirects=False)
    assert "msg=ok" in r.headers["location"]
    appt = db.scalar(select(Appointment))
    assert appt.owner_phone == "201033333333" and appt.created_via == "staff"
    db.commit()  # end the read transaction (SQLite dev locking)

    admin.post(f"/admin/doctors/{derm.id}/absences", data={"csrf_token": admin.csrf, "date_from": TUE.isoformat(),
                                                           "reason": "مؤتمر"})
    db.refresh(appt)
    assert appt.status == CANCELLED_BY_CLINIC
    assert notifier.sent and notifier.sent[0]["to"] == "201033333333"


def test_takeover_send_and_release(admin, db):
    conv = Conversation(channel="console", phone=ALICE)
    db.add(conv)
    db.commit()
    admin.post(f"/admin/conversations/{conv.id}/send", data={"csrf_token": admin.csrf, "text": "أهلا، معاك الاستقبال"})
    db.refresh(conv)
    assert conv.state == "human"
    assert db.scalar(select(Message).where(Message.sender == "staff")).meta["staff"] == "admin"
    db.commit()
    admin.post(f"/admin/conversations/{conv.id}/release", data={"csrf_token": admin.csrf})
    db.refresh(conv)
    assert conv.state == "bot"
    assert all(h.status == "resolved" for h in db.scalars(select(Handoff)))


def test_kb_rejects_path_traversal(admin):
    r = admin.post("/admin/kb", data={"csrf_token": admin.csrf, "filename": "../../evil", "content": "x"},
                   follow_redirects=False)
    assert "msg=" in r.headers["location"] and "file=" not in r.headers["location"]


def test_metrics(db):
    peds = doctor(db, "pediatrics")
    a = booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id, day=TUE,
                     start="16:00", visit_type="new")
    b = booking.book(db, owner_phone=BOB, patient_name="مازن", age=6, doctor_id=peds.id, day=TUE,
                     start="16:15", visit_type="new")
    c1 = Conversation(channel="whatsapp", phone=ALICE)
    c2 = Conversation(channel="whatsapp", phone=BOB)
    db.add_all([c1, c2])
    db.flush()
    db.add_all([Message(conversation_id=c1.id, direction="in", sender="patient", text="x"),
                Message(conversation_id=c2.id, direction="in", sender="patient", text="y"),
                Handoff(conversation_id=c2.id, reason="patient_request")])
    a.date = b.date = MON
    a.status, b.status = ARRIVED, "no_show"
    db.flush()
    m = metrics.compute(db, 30)
    assert m["messages_handled"] == 2 and m["conversations"] == 2
    assert m["resolved_without_staff_pct"] == 50.0
    assert m["bookings_made"] == 2 and m["bookings_by_bot"] == 2
    assert m["no_show_rate_pct"] == 50.0


def test_try_bot_page_chats_through_the_real_pipeline(admin, db):
    from app.agent.llm import set_provider
    from app.agent.llm.base import LLMResponse
    from app.agent.llm.fake import FakeProvider

    set_provider(FakeProvider([LLMResponse(text="أهلًا بيك في العيادة")]))
    try:
        assert "تجربة الرد الآلي" in admin.get("/admin/try").text
        h = {"X-CSRF-Token": admin.csrf, "HX-Request": "true"}
        r = admin.post("/admin/try/send", data={"text": "السلام عليكم"}, headers=h)
        assert "السلام عليكم" in r.text and "أهلًا بيك في العيادة" in r.text
        # emergencies are handled before the LLM, and test chats never alert real staff
        r = admin.post("/admin/try/send", data={"text": "الحقوني عندي ألم جامد في صدري"}, headers=h)
        assert "123" in r.text
        # a new chat starts empty
        admin.post("/admin/try/reset", data={"csrf_token": admin.csrf})
        assert "ابدأ المحادثة" in admin.get("/admin/try").text
    finally:
        set_provider(None)
