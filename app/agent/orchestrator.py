"""Message pipeline:

  dedup -> store -> rate-limit -> reminder buttons -> handoff silence -> EMERGENCY (deterministic)
  -> LLM tool loop -> output safety guard -> store reply

Returns the replies; the channel layer sends them. Never raises to the caller.
"""
from __future__ import annotations

import logging
import re
import time

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import safety
from app.agent.llm import get_provider
from app.agent.llm.base import LLMError
from app.agent.prompts import build_context, build_static_prompt
from app.agent.tools import TOOL_SPECS, ToolContext, dumps, execute
from app.channels.base import IncomingMessage, OutgoingMessage
from app.config import get_clinic, get_settings
from app.core.clock import now_local, utcnow
from app.core.errors import DomainError
from app.core.ratelimit import RateLimiter, conversation_lock
from app.db.models import Conversation, Message, Patient
from app.db.session import SessionLocal
from app.services import booking, events
from app.services.formatting import appointment_dict
from app.services.handoff import flag_emergency, open_handoff
from app.services.notifications import Notifier, get_notifier

log = logging.getLogger(__name__)

_limiter: RateLimiter | None = None
_ARABIC = re.compile(r"[؀-ۿ]")
_LATIN = re.compile(r"[A-Za-z]")


def limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().rate_limit_per_minute, 60)
    return _limiter


def detect_language(text: str, current: str = "ar") -> str:
    ar, en = len(_ARABIC.findall(text)), len(_LATIN.findall(text))
    if en >= 3 and en > ar * 2:
        return "en"
    if ar >= 2:
        return "ar"
    return current


def _get_conversation(s: Session, msg: IncomingMessage) -> Conversation:
    phone = booking.normalize_phone(msg.phone)
    conv = s.scalar(select(Conversation).where(Conversation.channel == msg.channel,
                                               Conversation.phone == phone))
    if conv is None:
        conv = Conversation(channel=msg.channel, phone=phone, display_name=msg.display_name[:120],
                            language=detect_language(msg.text))
        s.add(conv)
        try:
            s.flush()
        except IntegrityError:
            s.rollback()
            conv = s.scalar(select(Conversation).where(Conversation.channel == msg.channel,
                                                       Conversation.phone == phone))
    return conv  # type: ignore[return-value]


def _save_out(s: Session, conv: Conversation, text: str, sender: str = "bot", meta: dict | None = None) -> None:
    s.add(Message(conversation_id=conv.id, direction="out", sender=sender, text=text, meta=meta))
    conv.last_message_at = utcnow()


def _history(s: Session, conv: Conversation) -> list[dict]:
    n = get_settings().history_messages
    rows = list(s.scalars(select(Message).where(Message.conversation_id == conv.id)
                          .order_by(Message.id.desc()).limit(n)))[::-1]
    out: list[dict] = []
    for m in rows:
        if not m.text:
            continue
        if m.direction == "in":
            out.append({"role": "user", "content": m.text})
        else:
            prefix = "[رد من الاستقبال] " if m.sender == "staff" else ""
            out.append({"role": "assistant", "content": prefix + m.text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


# ------------------------------------------------------------------ booking claims

_BOOKED_CLAIM = [re.compile(p) for p in (
    r"تم (تاكيد )?(ال)?حجز", r"اتحجز(لك|لكو|لها|له)?\b", r"حجزك (اتاكد|اتسجل|تم)", r"تاكيد الحجز بنجاح",
    r"booking (is |has been )?confirmed", r"you('| a)re (all )?booked", r"has been booked",
)]


def _claims_booking(text: str) -> bool:
    n = safety.normalize(text)
    return any(p.search(n) for p in _BOOKED_CLAIM)


def _pending_summary(q: dict | None, lang: str) -> str:
    """Deterministic summary shown instead of a false 'booked' message."""
    from datetime import date as _date, time as _time

    from app.services.formatting import fmt_date, fmt_time

    if not q:
        return ("معلش، الحجز لسه متأكدش 🙏 ممكن تقولّي الميعاد اللي يناسبك وأنا أبعتلك الملخص تأكده؟" if lang == "ar"
                else "Sorry, the booking isn't confirmed yet 🙏 Which time suits you? I'll send a summary to confirm.")
    day = fmt_date(_date.fromisoformat(q["date"]), lang)
    if q.get("time"):
        when = (" الساعة " if lang == "ar" else " at ") + fmt_time(_time.fromisoformat(q["time"]), lang)
    else:
        when = (f" - رقم الدور المتوقع {q.get('expected_queue_number')} والمعاد التقريبي {q.get('estimated_arrival')}"
                if lang == "ar" else
                f" - expected queue number {q.get('expected_queue_number')}, around {q.get('estimated_arrival')}")
    age = f" ({q['age']} سنة)" if q.get("age") and lang == "ar" else (f" ({q['age']})" if q.get("age") else "")
    if lang == "en":
        return (f"Booking summary 📋\n👤 {q['patient_name']}{age}\n🩺 {q.get('doctor_en') or q['doctor']}\n"
                f"📅 {day}{when}\n💵 {q['price']} EGP\n\nNot booked yet. Shall I confirm it?")
    note = f"\n{q['price_note_ar']}" if q.get("price_note_ar") else ""
    return (f"ملخص الحجز 📋\n👤 {q['patient_name']}{age}\n🩺 {q['doctor']} ({q['specialty']})\n"
            f"📅 {day}{when}\n💵 {q['price']} {q.get('currency', 'جنيه')}{note}\n\nالحجز لسه متأكدش. أأكد الحجز؟")


# ------------------------------------------------------------------ buttons

def _handle_button(s: Session, conv: Conversation, payload: str, lang: str) -> str | None:
    """Deterministic handling of reminder / notification buttons (no LLM needed)."""
    action, _, ref = payload.partition(":")
    action = action.upper()
    try:
        if action == "CONFIRM":
            appt = booking.confirm_attendance(s, conv.phone, int(ref))
            d = appointment_dict(appt, lang)
            when = d.get("time_text") or d.get("estimated_arrival_text", "")
            return (f"تمام ✅ اتأكد حضور {d['patient_name']} مع {d['doctor']} يوم {d['date_text']} {when}. "
                    f"في انتظاركم 🙏" if lang == "ar" else
                    f"Confirmed ✅ {d['patient_name']} with {d['doctor']} on {d['date_text']} {when}. See you!")
        if action == "CANCEL":
            appt = booking.cancel(s, conv.phone, int(ref), reason="reminder_button")
            events.emit("appointment.cancelled", {"appointment_id": appt.id, "by": "patient_button"})
            return ("تم إلغاء الحجز ✅ لو حابب تحجز ميعاد تاني ابعتلي في أي وقت." if lang == "ar"
                    else "Your booking has been cancelled ✅ Message me anytime to book again.")
    except DomainError as e:
        return e.message_ar if lang == "ar" else e.message_en
    except ValueError:
        return None
    return None  # REBOOK etc. -> handled by the LLM as normal text


# ------------------------------------------------------------------ main entry

def handle_incoming(msg: IncomingMessage, notifier: Notifier | None = None) -> list[OutgoingMessage]:
    notifier = notifier or get_notifier()
    key = f"{msg.channel}:{booking.normalize_phone(msg.phone)}"
    with conversation_lock(key):
        s = SessionLocal()
        try:
            return _process(s, msg, notifier)
        except Exception:
            log.exception("failed to process message")
            s.rollback()
            return [OutgoingMessage("معلش حصلت مشكلة تقنية 🙏 جرب تاني بعد شوية أو كلم العيادة.")]
        finally:
            s.close()


def _process(s: Session, msg: IncomingMessage, notifier: Notifier) -> list[OutgoingMessage]:
    t0 = time.monotonic()
    # 1) dedup (WhatsApp retries webhooks; the same message id must be handled once)
    if msg.message_id and s.scalar(select(Message.id).where(Message.provider_message_id == msg.message_id)):
        log.info("duplicate message ignored", extra={"event": "dedup"})
        return []

    conv = _get_conversation(s, msg)
    text = (msg.text or "").strip()[:2000]
    inbound = Message(conversation_id=conv.id, direction="in", sender="patient",
                      text=text or (f"[button] {msg.button_payload}" if msg.button_payload else ""),
                      provider_message_id=msg.message_id,
                      meta={"kind": msg.kind, "button": msg.button_payload} if msg.button_payload else None)
    s.add(inbound)
    conv.last_inbound_at = conv.last_message_at = utcnow()
    if msg.display_name and not conv.display_name:
        conv.display_name = msg.display_name[:120]
    try:
        s.commit()
    except IntegrityError:  # concurrent duplicate delivery
        s.rollback()
        return []

    # 2) rate limit (abuse / loops)
    if not limiter().allow(conv.phone):
        return []

    lang = conv.language = detect_language(text, conv.language) if text else conv.language
    clinic = get_clinic().clinic

    def reply(out_text: str, sender: str = "bot", meta: dict | None = None,
              buttons=None) -> list[OutgoingMessage]:
        _save_out(s, conv, out_text, sender, meta)
        s.commit()
        log.info("replied", extra={"event": "reply", "conversation_id": conv.id,
                                   "duration_ms": int((time.monotonic() - t0) * 1000)})
        return [OutgoingMessage(out_text, buttons or [])]

    # 3) reminder buttons (confirm / cancel) - deterministic
    if msg.button_payload:
        answer = _handle_button(s, conv, msg.button_payload, lang)
        if answer is not None:
            if conv.state == "human":
                s.commit()
                return []
            return reply(answer, meta={"resolved_by": "button"})
        if not text:
            text = "عايز أحجز ميعاد تاني" if lang == "ar" else "I'd like to book another appointment"

    if msg.kind == "unsupported" and not text:
        if conv.state == "human":
            return []
        return reply("معلش أنا بقرا الرسايل المكتوبة بس 🙏 ممكن تكتبلي طلبك؟" if lang == "ar"
                     else "Sorry, I can only read text messages 🙏 Could you type your request?")

    # 4) human handoff: bot stays silent
    if conv.state == "human":
        s.commit()
        return []

    # 5) emergency - deterministic, before the LLM
    if safety.detect_emergency(text).matched:
        flag_emergency(s, conv, text, notifier)
        return reply(safety.emergency_reply(lang, clinic.phone, clinic.emergency_number),
                     meta={"emergency": True, "resolved_by": "safety"})

    # 6) LLM tool loop
    return _run_agent(s, conv, text, lang, notifier, reply)


def _run_agent(s: Session, conv: Conversation, text: str, lang: str, notifier: Notifier, reply):
    settings = get_settings()
    provider = get_provider()
    known = [p.name for p in s.scalars(select(Patient).where(Patient.phone == conv.phone))]
    medical_hint = safety.detect_medical_advice_request(text)
    system = build_static_prompt(get_clinic())
    context = build_context(now_local(), lang, known, medical_hint, conv.channel)
    messages = _history(s, conv)
    s.commit()  # release DB locks during the (slow) LLM call

    ctx = ToolContext(session=s, conversation=conv, notifier=notifier, lang=lang)
    tool_log: list[dict] = []
    usage = {"input": 0, "output": 0}
    final = ""
    try:
        for _ in range(settings.llm_max_tool_rounds):
            resp = provider.chat(system, messages, TOOL_SPECS, context=context)
            for k in usage:
                usage[k] += resp.usage.get(k, 0)
            if resp.stop_reason == "refusal":
                final = safety.refusal_reply(lang)
                break
            if not resp.tool_calls:
                final = resp.text
                break
            messages.append({"role": "assistant", "content": resp.text, "tool_calls": resp.tool_calls,
                             "raw": resp.raw, "provider": provider.name})
            for tc in resp.tool_calls:
                result, is_error = execute(ctx, tc.name, tc.arguments)
                tool_log.append({"tool": tc.name, "args": tc.arguments, "ok": not is_error,
                                 "error": result.get("error") if is_error else None})
                messages.append({"role": "tool", "tool_call_id": tc.id, "name": tc.name,
                                 "content": dumps(result), "is_error": is_error})
            s.commit()
        else:
            final = ""
    except LLMError:
        log.exception("LLM unavailable")
        open_handoff(s, conv, "unsure", "LLM unavailable - please answer the patient", notifier)
        return reply("معلش عندي مشكلة تقنية دلوقتي 🙏 حوّلت رسالتك للاستقبال وهيردوا عليك في أقرب وقت."
                     if lang == "ar" else
                     "Sorry, I'm having a technical issue 🙏 I've passed your message to reception.",
                     meta={"error": "llm_unavailable"})

    if not final:
        final = ("معلش مقدرتش أكمل الطلب ده 🙏 تحب أحولك للاستقبال؟" if lang == "ar"
                 else "Sorry, I couldn't complete that 🙏 Would you like me to connect you with reception?")

    meta = {"tools": tool_log, "usage": usage, "medical_hint": medical_hint,
            "resolved_by": "human" if ctx.handoff_requested else "bot"}
    # WhatsApp bold is *text*; models often write markdown **text**.
    final = re.sub(r"\*\*(.+?)\*\*", r"*\1*", final)
    # Never let the patient believe they are booked when no booking was made in this turn.
    if _claims_booking(final) and not ({"booked", "rescheduled"} & set(ctx.events)):
        log.warning("model claimed a booking that was not made", extra={"event": "false_booking_claim"})
        meta["false_booking_claim"] = final[:300]
        final = _pending_summary(ctx.last_quote, lang)
    # 7) output guard - no dosing / prescribing ever leaves the bot
    if safety.unsafe_medical_output(final):
        log.warning("unsafe medical output blocked", extra={"event": "guard_block"})
        meta["guard_blocked"] = final[:500]
        final = safety.refusal_reply(lang)
    if ctx.emergency_flagged and get_clinic().clinic.emergency_number not in final:
        final = safety.emergency_reply(lang, get_clinic().clinic.phone, get_clinic().clinic.emergency_number)
    return reply(final, meta=meta)
