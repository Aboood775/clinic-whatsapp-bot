"""End-to-end orchestrator tests with a scripted (fake) LLM: real DB, real tools, real safety layer."""
import pytest
from sqlalchemy import select

from app.agent.llm import set_provider
from app.agent.llm.base import LLMResponse
from app.agent.llm.fake import FakeProvider, tool
from app.agent.orchestrator import handle_incoming
from app.channels.base import IncomingMessage
from app.db.models import Appointment, Conversation, Handoff, Message
from tests.conftest import ALICE, BOB, SAT, TUE, doctor


@pytest.fixture
def fake(engine, notifier):
    p = FakeProvider()
    set_provider(p)
    yield p
    set_provider(None)


def send(text, phone=ALICE, mid=None, payload=None):
    return handle_incoming(IncomingMessage(channel="whatsapp", phone=phone, text=text,
                                           message_id=mid, button_payload=payload), None)


def script(fake, *responses):
    queue = list(responses)
    fake._script = lambda s, m, t: queue.pop(0) if queue else LLMResponse(text="تمام 👍")


def last_tool_result(fake, idx=-1):
    msgs = fake.calls[idx]["messages"]
    return [m for m in msgs if m["role"] == "tool"][-1]["content"]


# ------------------------------------------------------------ emergency

def test_emergency_replies_123_alerts_staff_and_skips_llm(fake, notifier, db):
    out = send("الحقوني ابويا عنده ألم جامد في صدره")
    assert "123" in out[0].text
    assert fake.calls == []                       # LLM never called
    assert notifier.staff_alerts and "طارئة" in notifier.staff_alerts[0]
    h = db.scalar(select(Handoff))
    assert h.reason == "emergency"
    conv = db.scalar(select(Conversation))
    assert conv.state == "bot"                    # patient can still talk to the bot


def test_emergency_in_english(fake, notifier):
    out = send("My son can't breathe please help")
    assert "123" in out[0].text and "ambulance" in out[0].text.lower()


# ------------------------------------------------------------ medical advice

def test_medical_advice_request_gets_hint_to_llm(fake):
    script(fake, LLMResponse(text="معلش مقدرش أوصف أدوية 🙏 الدكتور هيقولك في الكشف. تحب أحجزلك؟"))
    out = send("عندي صداع آخد ايه؟")
    assert "⚠️" in fake.calls[0]["context"] and "medical advice" in fake.calls[0]["context"]
    assert "أحجزلك" in out[0].text


def test_unsafe_llm_output_is_replaced_by_refusal(fake, db):
    script(fake, LLMResponse(text="خد بنادول 500 مجم كل 8 ساعات وهتبقى كويس"))
    out = send("عندي صداع آخد ايه؟")
    assert "بنادول" not in out[0].text
    assert "نصايح طبية" in out[0].text
    msg = db.scalars(select(Message).where(Message.direction == "out")).all()[-1]
    assert msg.meta["guard_blocked"]


def test_system_prompt_forbids_medical_advice(fake):
    send("السلام عليكم")
    system = fake.calls[0]["system"]
    assert "NO MEDICAL ADVICE" in system and "NEVER INVENT" in system


def test_llm_refusal_stop_reason_returns_safe_message(fake):
    script(fake, LLMResponse(stop_reason="refusal"))
    out = send("سؤال")
    assert "نصايح طبية" in out[0].text


# ------------------------------------------------------------ booking flow

def test_booking_requires_summary_then_confirmation(fake, db):
    peds = doctor(db, "pediatrics")
    args = dict(patient_name="ليلى", age=5, doctor_id=peds.id, date=TUE.isoformat(), time="16:00",
                visit_type="new")
    # 1) model tries to skip the summary step -> refused by the tool layer
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="محتاج أأكد الأول"))
    send("احجزلي لليلى عند دكتورة الأطفال يوم التلات 4")
    assert "confirmation_required" in last_tool_result(fake)
    assert db.scalar(select(Appointment)) is None
    db.commit()

    # 2) summary (confirmed=false)
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=False)]),
           LLMResponse(text="ملخص: ليلى - د. منى - التلات 4:00 م - 300 جنيه. أأكد؟"))
    send("تمام")
    assert '"needs_patient_confirmation"' in last_tool_result(fake)
    assert '"price": 300' in last_tool_result(fake)

    # 3) patient confirms -> booked
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="تم الحجز ✅"))
    out = send("أكد")
    assert out[0].text == "تم الحجز ✅"
    appt = db.scalar(select(Appointment))
    assert appt.owner_phone == ALICE and appt.price == 300


def test_queue_booking_returns_number(fake, db):
    internal = doctor(db, "internal")
    args = dict(patient_name="أحمد", age=50, doctor_id=internal.id, date=SAT.isoformat(), visit_type="new")
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=False)]),
           LLMResponse(text="ملخص"),
           LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="تم"))
    send("عايز احجز باطنة السبت")
    send("أكد")
    res = last_tool_result(fake)
    assert '"queue_number": 1' in res and '"estimated_arrival": "17:00"' in res


# ------------------------------------------------------------ privacy via tools

def test_tools_cannot_reach_other_numbers_bookings(fake, db):
    from app.services import booking

    peds = doctor(db, "pediatrics")
    a = booking.book(db, owner_phone=ALICE, patient_name="ليلى", age=5, doctor_id=peds.id, day=TUE,
                     start="16:00", visit_type="new")
    db.commit()
    # Bob's model tries to list / cancel Alice's booking, even injecting a phone argument
    script(fake, LLMResponse(tool_calls=[tool("get_my_appointments", phone=ALICE),
                                         tool("cancel_appointment", appointment_id=a.id, phone=ALICE)]),
           LLMResponse(text="مش لاقي حجوزات"))
    send("الغي حجز ليلى", phone=BOB)
    results = [m["content"] for m in fake.calls[-1]["messages"] if m["role"] == "tool"]
    assert '"appointments": []' in results[0]
    assert "not_found" in results[1]
    db.refresh(a)
    assert a.status == "booked"


# ------------------------------------------------------------ handoff

def test_handoff_silences_bot_until_released(fake, db, notifier):
    from app.services.handoff import release

    script(fake, LLMResponse(tool_calls=[tool("handoff_to_human", reason="patient_request", summary="عايز يكلم حد")]),
           LLMResponse(text="حاضر، حد من الاستقبال هيرد عليك حالًا 🙏"))
    send("عايز أكلم حد من العيادة")
    assert notifier.staff_alerts
    calls_before = len(fake.calls)
    assert send("ألو؟") == []                      # silent
    assert len(fake.calls) == calls_before        # LLM not called
    conv = db.scalar(select(Conversation))
    db.refresh(conv)
    assert conv.state == "human"
    release(db, conv, "reception")
    db.commit()
    assert send("شكرا")                           # bot answers again


# ------------------------------------------------------------ dedup & language

def test_duplicate_webhook_delivery_processed_once(fake, db):
    send("مرحبا", mid="wamid.1")
    assert send("مرحبا", mid="wamid.1") == []
    assert len(fake.calls) == 1
    assert len(db.scalars(select(Message).where(Message.direction == "in")).all()) == 1


def test_english_message_sets_english_context(fake):
    send("Hi, what are your working hours?")
    assert "Reply language: English" in fake.calls[0]["context"]


def test_llm_outage_hands_off_gracefully(fake, db, notifier):
    from app.agent.llm.base import LLMError

    def boom(*a):
        raise LLMError("down")
    fake._script = boom
    out = send("عايز احجز")
    assert "للاستقبال" in out[0].text
    assert db.scalar(select(Conversation)).state == "human"


def test_free_providers_use_openai_compatible_endpoints():
    from app.agent.llm import build_provider
    from app.agent.llm.base import LLMError
    from app.config import Settings

    groq = build_provider(Settings(llm_provider="groq", groq_api_key="x"))
    assert groq.name == "groq" and "api.groq.com" in groq.base_url
    gemini = build_provider(Settings(llm_provider="gemini", gemini_api_key="x"))
    assert gemini.name == "gemini" and "generativelanguage.googleapis.com" in gemini.base_url

    # no key -> a clear LLMError (the orchestrator turns it into a handoff), not a crash at startup
    import os
    old = os.environ.pop("OPENAI_API_KEY", None)
    try:
        missing = build_provider(Settings(llm_provider="groq", groq_api_key=""))
        with pytest.raises(LLMError):
            missing.chat("s", [{"role": "user", "content": "hi"}], [])
    finally:
        if old is not None:
            os.environ["OPENAI_API_KEY"] = old


def test_summary_and_confirmation_cannot_happen_in_the_same_message(fake, db):
    peds = doctor(db, "pediatrics")
    args = dict(patient_name="ليلى", age=5, doctor_id=peds.id, date=TUE.isoformat(), time="16:00",
                visit_type="new")
    # the model quotes and immediately confirms without letting the patient see the price
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=False)]),
           LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="ملخص الحجز... أأكد؟"))
    send("احجزلي لليلى التلات 4")
    assert "confirmation_required" in last_tool_result(fake)
    assert db.scalar(select(Appointment)) is None
    db.commit()
    # the patient answers in the next message -> now it books
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="تم الحجز ✅"))
    send("أكد")
    assert db.scalar(select(Appointment)) is not None


def test_markdown_bold_is_converted_to_whatsapp_bold(fake):
    script(fake, LLMResponse(text="الميعاد **5:30 م**"))
    assert send("ميعاد")[0].text == "الميعاد *5:30 م*"


def test_bot_cannot_claim_a_booking_that_was_not_made(fake, db):
    peds = doctor(db, "pediatrics")
    args = dict(patient_name="ليلى", age=5, doctor_id=peds.id, date=TUE.isoformat(), time="16:00",
                visit_type="new")
    # quote + premature confirm (refused by the tool layer) + the model says it is booked anyway
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=False)]),
           LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="تم تأكيد الحجز بنجاح ✅ نورتونا"))
    out = send("احجزلي لليلى التلات 4")[0].text
    assert db.scalar(select(Appointment)) is None
    assert "تم تأكيد" not in out
    assert "أأكد الحجز؟" in out and "300" in out and "4:00 م" in out


def test_real_booking_confirmation_is_left_alone(fake, db):
    peds = doctor(db, "pediatrics")
    args = dict(patient_name="ليلى", age=5, doctor_id=peds.id, date=TUE.isoformat(), time="16:00",
                visit_type="new")
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=False)]),
           LLMResponse(text="ملخص... أأكد؟"))
    send("احجزلي لليلى التلات 4")
    db.commit()
    script(fake, LLMResponse(tool_calls=[tool("book_appointment", **args, confirmed=True)]),
           LLMResponse(text="تم تأكيد الحجز بنجاح ✅"))
    assert send("أكد")[0].text == "تم تأكيد الحجز بنجاح ✅"
