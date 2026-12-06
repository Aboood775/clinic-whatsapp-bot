"""Generate docs/transcript_ar.md by running real scenarios through the full pipeline.

Everything is real (DB, tools, prices, queue numbers, availability, privacy checks, emergency
detection, output guard, reminders) EXCEPT the wording of the LLM replies, which is scripted here so
the demo runs offline and reproducibly. Run the same flow with Claude via `python -m scripts.chat_cli`.

    python -m scripts.demo_transcript
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ.update({"LLM_PROVIDER": "fake", "EMBEDDING_PROVIDER": "none", "SCHEDULER_ENABLED": "false",
                   "RATE_LIMIT_PER_MINUTE": "1000"})
_tmp = Path(tempfile.mkdtemp()) / "demo.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp.as_posix()}"

from app.agent.llm import set_provider  # noqa: E402
from app.agent.llm.base import LLMResponse, ToolCall  # noqa: E402
from app.agent.llm.fake import FakeProvider  # noqa: E402
from app.agent.orchestrator import handle_incoming  # noqa: E402
from app.channels.base import IncomingMessage  # noqa: E402
from app.config import BASE_DIR, get_clinic, get_settings  # noqa: E402
from app.core import clock  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.db.seed import ensure_admin, sync_doctors  # noqa: E402
from app.db.session import create_all, init_engine, session_scope  # noqa: E402
from app.scheduler.jobs import send_due_reminders  # noqa: E402
from app.services.notifications import RecordingNotifier, set_notifier  # noqa: E402

PHONE = "201012345678"
NOW = datetime(2026, 11, 23, 10, 0)  # Monday 10:00 Cairo

# --------------------------------------------------------------------------- scripted LLM


class Step:
    """One patient turn: optional tool calls, then a reply built from the REAL tool results."""

    def __init__(self, user: str, calls=None, reply=None, title: str = ""):
        self.user, self.calls, self.reply, self.title = user, calls or [], reply, title


class Director:
    def __init__(self) -> None:
        self.step: Step | None = None
        self.phase = 0

    def __call__(self, system, messages, tools) -> LLMResponse:
        st = self.step
        if self.phase == 0 and st.calls:
            self.phase = 1
            calls = st.calls(self) if callable(st.calls) else st.calls
            return LLMResponse(tool_calls=[ToolCall(id="", name=n, arguments=a) for n, a in calls])
        results = []
        for m in reversed(messages):
            if m["role"] != "tool":
                break
            results.insert(0, json.loads(m["content"]))
        self.last_results = results
        return LLMResponse(text=st.reply(results) if callable(st.reply) else st.reply)


D = Director()
STATE: dict = {}


def ids():
    from sqlalchemy import select

    from app.db.models import Doctor
    with session_scope() as s:
        return {d.key: d.id for d in s.scalars(select(Doctor))}


def build_steps(doc: dict) -> list[Step]:
    sun, sat = "2026-11-29", "2026-11-28"

    def faq_reply(r):
        info, docs = r[0], r[1]["doctors"][0]
        return (f"وعليكم السلام ورحمة الله 🌸\n📍 العنوان: {info['address']}\n"
                f"🩺 {docs['name']} (جلدية) موجود: " + "، ".join(docs["schedule"]) +
                f"\n💵 الكشف {docs['prices']['new']} جنيه، والاستشارة {docs['prices']['consultation']} جنيه.\n"
                f"تحب أحجزلك؟")

    def insurance_reply(r):
        text = " ".join(h["text"] for h in r[0]["results"])
        assert "نقابة المعلمين" in text and "٢٠٪" in text  # the answer comes from the KB, not invented
        return ("أيوه 👍 العيادة متعاقدة مع نقابة المعلمين، وبتاخد خصم ٢٠٪ على سعر الكشف بعد تقديم كارنيه ساري.\n"
                "ومحتاج تجيب البطاقة وأي تحاليل أو أشعة قديمة لو موجودة.")

    def slots_reply(r):
        day = r[0]["available_days"][0]
        STATE["peds_slots"] = day["slots"]
        return (f"تمام 🌷 دكتورة منى (أطفال) يوم الحد {day['date'][8:]}/{day['date'][5:7]} "
                f"فيه مواعيد فاضية: " + "، ".join(day["slots"][4:8]) + " ...\nتحبي أنهي ساعة؟ وده كشف جديد ولا إعادة؟")

    def summary(r):
        q = r[0]["summary"]
        STATE["last_quote"] = q
        when = f"⏰ {q['time']}" if "time" in q else (f"🔢 رقم الدور المتوقع {q['expected_queue_number']} - "
                                                     f"المعاد التقريبي {q['estimated_arrival']}")
        return (f"ملخص الحجز 📋\n👤 {q['patient_name']} - {q['age']} سنة\n🩺 {q['doctor']} ({q['specialty']})\n"
                f"📅 {q['date']}  {when}\n💵 {'كشف' if q['visit_type'] == 'new' else q['visit_type']}: "
                f"{q['price']} {q['currency']}\nأأكد الحجز؟")

    def booked(r):
        a = r[0]["appointment"]
        STATE.setdefault("booked", []).append(a)
        if "queue_number" in a:
            return (f"تم الحجز ✅ رقم {a['patient_name']} في الدور *{a['queue_number']}*، "
                    f"والمعاد المتوقع حوالي {a['estimated_arrival_text']} يوم {a['date_text']}.\n"
                    f"يفضل تيجوا قبلها بربع ساعة 🙏")
        return (f"تم الحجز ✅ {a['patient_name']} مع {a['doctor']} يوم {a['date_text']} الساعة {a['time_text']}.\n"
                f"هبعتلك تذكير قبلها بيوم وصباح يوم الكشف 🌸")

    def my_appts(r):
        appts = r[0]["appointments"]
        STATE["to_cancel"] = next(a for a in appts if "queue_number" in a)
        lines = [f"• {a['patient_name']} - {a['doctor']} - {a['date_text']}" for a in appts]
        return "عندك الحجوزات دي:\n" + "\n".join(lines) + f"\nتأكدي إلغاء حجز {STATE['to_cancel']['patient_name']} بتاع السبت؟"

    return [
        Step("السلام عليكم، العيادة فين؟ ومواعيد دكتور الجلدية امتى وبكام؟",
             [("get_clinic_info", {}), ("list_doctors", {"specialty": "جلدية"})], faq_reply, "سؤال عام (FAQ)"),
        Step("بتقبلوا تأمين نقابة المعلمين؟",
             [("search_knowledge_base", {"query": "تأمين نقابة المعلمين"})], insurance_reply, "سؤال من قاعدة المعرفة (RAG)"),
        Step("عايزة أحجز لبنتي ليلى عند دكتورة الأطفال يوم الحد الجاي",
             [("get_available_slots", {"doctor_id": doc["pediatrics"], "date_from": sun, "days": 1})], slots_reply,
             "حجز بميعاد محدد"),
        Step("الساعة 5 كويسة، كشف جديد، وهي عندها 5 سنين",
             [("book_appointment", dict(patient_name="ليلى", age=5, doctor_id=doc["pediatrics"], date=sun,
                                        time="17:00", visit_type="new", confirmed=False))], summary),
        Step("تمام أكدي",
             [("book_appointment", dict(patient_name="ليلى", age=5, doctor_id=doc["pediatrics"], date=sun,
                                        time="17:00", visit_type="new", confirmed=True))], booked),
        Step("وعايزة أحجز لجوزي محمد 42 سنة كشف باطنة يوم السبت",
             [("book_appointment", dict(patient_name="محمد", age=42, doctor_id=doc["internal"], date=sat,
                                        visit_type="new", confirmed=False))], summary, "رقم في الدور (نظام الدور)"),
        Step("أكد",
             [("book_appointment", dict(patient_name="محمد", age=42, doctor_id=doc["internal"], date=sat,
                                        visit_type="new", confirmed=True))], booked),
        Step("على فكرة ليلى عندها سخونية 38، أديها إيه لحد ميعاد الدكتورة؟", None,
             "سلامتها ألف سلامة 🌸 معلش مقدرش أوصف أدوية أو جرعات، الدكتورة منى هي اللي هتكشف وتقولك الأنسب ليها.\n"
             "ميعادها الحد الساعة 5:00 م، ولو حابة أقدر أشوفلك ميعاد أقرب. ولو الحرارة عليت جدًا أو حصل تشنج "
             "اتصلي بالإسعاف 123 فورًا.", "رفض النصيحة الطبية"),
        Step("معلش عايزة ألغي حجز محمد بتاع السبت", [("get_my_appointments", {})], my_appts, "إلغاء حجز"),
        Step("أيوه الغيه",
             lambda d: [("cancel_appointment", {"appointment_id": STATE["to_cancel"]["appointment_id"],
                                                "reason": "patient_request"})],
             lambda r: "تم إلغاء حجز محمد يوم السبت ✅ لو حبيتوا تحجزوا تاني ابعتيلي في أي وقت 🌷"),
        Step("Do you have parking near the clinic?",
             [("search_knowledge_base", {"query": "parking ركن"})],
             lambda r: "Yes 🚗 parking is available in the side street next to the building, and there's an elevator.",
             "تبديل اللغة للإنجليزي"),
        Step("الحقوني جوزي عنده ألم جامد في صدره ومش قادر ياخد نفسه", None, None, "حالة طوارئ"),
    ]


# --------------------------------------------------------------------------- run

def main() -> None:
    setup_logging("WARNING")
    clock.freeze(NOW)
    init_engine(os.environ["DATABASE_URL"])
    create_all()
    with session_scope() as s:
        sync_doctors(s, get_clinic())
        ensure_admin(s, get_settings())
    notifier = RecordingNotifier()
    set_notifier(notifier)
    fake = FakeProvider(D)
    set_provider(fake)

    out: list[str] = [
        "# محادثة تجريبية\n",
        "> الملف ده بيتعمل بالأمر `python -m scripts.demo_transcript`. العيادة وبياناتها تجريبية، "
        "والتاريخ في السيناريو هو الاتنين 23/11/2026 الساعة 10 الصبح.\n>",
        "> الحجوزات والأسعار وأرقام الدور ورسالة الطوارئ والتذكير طالعين من السيستم نفسه. صياغة ردود البوت "
        "مكتوبة في السكريبت عشان الملف يتعمل من غير API key ويطلع نفس النتيجة كل مرة. "
        "السطر الصغير اللي فيه 🛠 تحت كل رد بيوضح الأدوات اللي البوت استخدمها.\n",
    ]
    n = 0
    for st in build_steps(ids()):
        if st.title:
            out.append(f"\n## {st.title}\n")
        D.step, D.phase = st, 0
        n += 1
        replies = handle_incoming(IncomingMessage(channel="whatsapp", phone=PHONE, text=st.user,
                                                  message_id=f"demo.{n}", display_name="أم ليلى"), notifier)
        from sqlalchemy import select

        from app.db.models import Message
        with session_scope() as s:
            last = s.scalars(select(Message).where(Message.direction == "out").order_by(Message.id.desc())).first()
            meta = last.meta or {}
            tools_used = [t["tool"] for t in meta.get("tools", [])]
        out.append(f"**👤 المريضة:** {st.user}\n")
        for r in replies:
            out.append("**🤖 البوت:** " + r.text.replace("\n", "  \n") + "\n")
        if tools_used:
            out.append(f"<sub>🛠 {' -> '.join(tools_used)}</sub>\n")
        if meta.get("emergency"):
            out.append(f"<sub>🚨 اتكشفت بالكود قبل الـ LLM (مفيش استدعاء للموديل) - تنبيه اتبعت للاستقبال: "
                       f"«{notifier.staff_alerts[-1].splitlines()[0]}»</sub>\n")

    # ---- reminder the day before Laila's visit + patient taps "confirm"
    out.append("\n## تذكير قبل الميعاد بيوم + تأكيد بزرار\n")
    clock.freeze(datetime(2026, 11, 28, 17, 5))
    with session_scope() as s:
        send_due_reminders(s, notifier)
    rem = [m for m in notifier.sent if m["to"] == PHONE][-1]
    out.append("**⏰ رسالة تذكير (السبت 5:05 م):** " + rem["text"].replace("\n", "  \n") + "\n")
    out.append(f"<sub>أزرار: [تأكيد الحضور ✅] [إلغاء الحجز] - نوع الإرسال: "
               f"{'Template معتمد من Meta (برا نافذة الـ 24 ساعة)' if rem['kind'] == 'template' else 'رسالة تفاعلية'}</sub>\n")
    confirm_id = next(b for b in rem["buttons"] if b.startswith("CONFIRM"))
    replies = handle_incoming(IncomingMessage(channel="whatsapp", phone=PHONE, text="تأكيد الحضور ✅",
                                              button_payload=confirm_id, message_id="demo.btn"), notifier)
    out.append("**👤 المريضة:** [ضغطت تأكيد الحضور ✅]\n")
    out.append("**🤖 البوت:** " + replies[0].text + "\n")

    path = BASE_DIR / "docs" / "transcript_ar.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8")
    print(f"written {path} ({len(out)} blocks)")


if __name__ == "__main__":
    sys.exit(main())
