"""Tools exposed to the LLM. Thin adapters over services.

Security note: the patient's identity (`ctx.phone`) is injected server-side from the channel.
No tool accepts a phone number from the model, so prompt-injection can't reach other
patients' data.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.llm.base import ToolSpec
from app.config import get_clinic
from app.core.clock import now_local
from app.core.errors import ConfirmationRequired, DomainError, InvalidRequest
from app.db.models import Conversation, Doctor, Handoff
from app.services import availability, booking, events
from app.services.formatting import appointment_dict, fmt_time
from app.services.notifications import Notifier

log = logging.getLogger(__name__)

PENDING_TTL_MIN = 30


@dataclass
class ToolContext:
    session: Session
    conversation: Conversation
    notifier: Notifier
    lang: str = "ar"
    handoff_requested: bool = False
    emergency_flagged: bool = False
    quoted_this_turn: bool = False  # a booking summary was produced while handling this message
    last_quote: dict | None = None  # that summary, used if the model claims a booking that didn't happen
    events: list[str] = field(default_factory=list)

    @property
    def phone(self) -> str:
        return self.conversation.phone

    @property
    def channel(self) -> str:
        return self.conversation.channel


# ------------------------------------------------------------------ schemas

def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec("search_knowledge_base",
             "Search the clinic knowledge base (services, insurance, required documents, policies, "
             "location directions, payment, FAQs). Use for ANY clinic fact question. Query in Arabic or English.",
             _obj({"query": {"type": "string", "description": "What to look up"}}, ["query"])),
    ToolSpec("get_clinic_info",
             "Official clinic basics from configuration: name, address, maps link, phone, emergency number.",
             _obj({}, [])),
    ToolSpec("list_doctors",
             "List doctors with specialty, booking mode (slots = exact time, queue = نظام الدور), working days/hours, "
             "prices (new / follow_up / consultation) and follow-up window. Optionally filter by specialty text.",
             _obj({"specialty": {"type": "string", "description": "Optional filter, e.g. أطفال / dermatology"}}, [])),
    ToolSpec("get_available_slots",
             "Available days for a doctor. For slot doctors returns free times; for queue doctors returns the next "
             "queue number and estimated arrival. Absent days and full days are excluded.",
             _obj({"doctor_id": {"type": "integer"},
                   "date_from": {"type": "string", "description": "YYYY-MM-DD, default today"},
                   "days": {"type": "integer", "description": "How many days to scan (1-14), default 7"}},
                  ["doctor_id"])),
    ToolSpec("book_appointment",
             "Book a visit. Step 1: call with confirmed=false to validate + get the price and send the patient a "
             "summary. Step 2: only after the patient explicitly agrees, call again with identical details and "
             "confirmed=true. `time` is required for slot doctors and ignored for queue doctors.",
             _obj({"patient_name": {"type": "string"},
                   "age": {"type": "integer"},
                   "doctor_id": {"type": "integer"},
                   "date": {"type": "string", "description": "YYYY-MM-DD"},
                   "time": {"type": "string", "description": "HH:MM (24h) for slot doctors"},
                   "visit_type": {"type": "string", "enum": ["new", "follow_up", "consultation"]},
                   "confirmed": {"type": "boolean"}},
                  ["patient_name", "age", "doctor_id", "date", "visit_type", "confirmed"])),
    ToolSpec("get_queue_number",
             "Queue number + estimated arrival time for the patient's queue-based booking(s). "
             "Omit appointment_id to get all upcoming queue bookings of this number.",
             _obj({"appointment_id": {"type": "integer"}}, [])),
    ToolSpec("get_my_appointments",
             "Upcoming bookings that belong to THIS WhatsApp number only.",
             _obj({}, [])),
    ToolSpec("cancel_appointment",
             "Cancel one of this number's bookings (confirm with the patient first).",
             _obj({"appointment_id": {"type": "integer"},
                   "reason": {"type": "string"}}, ["appointment_id"])),
    ToolSpec("reschedule_appointment",
             "Move one of this number's bookings to another day/time with the same doctor (confirm first).",
             _obj({"appointment_id": {"type": "integer"},
                   "new_date": {"type": "string", "description": "YYYY-MM-DD"},
                   "new_time": {"type": "string", "description": "HH:MM for slot doctors"}},
                  ["appointment_id", "new_date"])),
    ToolSpec("handoff_to_human",
             "Transfer the chat to reception staff. The bot stays silent until staff release the chat.",
             _obj({"reason": {"type": "string", "enum": ["patient_request", "complaint", "unsure", "billing", "other"]},
                   "summary": {"type": "string", "description": "1-2 lines for the staff"}},
                  ["reason", "summary"])),
    ToolSpec("flag_emergency",
             "Alert clinic staff immediately about a possible medical emergency in this chat.",
             _obj({"summary": {"type": "string"}}, ["summary"])),
]


# ------------------------------------------------------------------ handlers

def _ok(**data: Any) -> dict:
    return {"ok": True, **data}


def t_search_kb(ctx: ToolContext, query: str) -> dict:
    from app.rag.retriever import get_kb

    hits = get_kb().search(query, k=4)
    if not hits:
        return _ok(results=[], note="No matching information in the knowledge base. Don't guess; offer reception.")
    return _ok(results=[{"section": h["section"], "text": h["text"]} for h in hits])


def t_clinic_info(ctx: ToolContext) -> dict:
    c = get_clinic().clinic
    return _ok(name=c.name, name_en=c.name_en, address=c.address, address_en=c.address_en,
               maps_url=c.maps_url, phone=c.phone, emergency_number=c.emergency_number)


def _doctor_dict(d: Doctor, lang: str) -> dict:
    from app.config import WEEKDAY_AR, WEEKDAY_EN

    wd = WEEKDAY_AR if lang == "ar" else WEEKDAY_EN
    return {
        "doctor_id": d.id, "name": d.name, "name_en": d.name_en, "specialty": d.specialty,
        "specialty_en": d.specialty_en, "title": d.title,
        "booking_mode": d.booking_mode,
        "schedule": [f"{wd[s.weekday]} {fmt_time(s.start_time, lang)} - {fmt_time(s.end_time, lang)}"
                     for s in sorted(d.schedules, key=lambda s: ((s.weekday + 2) % 7, s.start_time))],  # week starts Saturday
        "prices": {"new": d.price_new, "follow_up": d.price_follow_up, "consultation": d.price_consultation},
        "follow_up_window_days": d.follow_up_window_days,
        "currency": get_clinic().clinic.currency,
    }


def t_list_doctors(ctx: ToolContext, specialty: str = "") -> dict:
    from app.agent.safety import normalize

    docs = ctx.session.scalars(select(Doctor).where(Doctor.active.is_(True)).order_by(Doctor.id)).all()
    if specialty:
        q = normalize(specialty)
        filtered = [d for d in docs if q in normalize(d.specialty) or q in normalize(d.specialty_en)
                    or normalize(d.specialty) in q or normalize(d.specialty_en) in q]
        docs = filtered or docs
    return _ok(doctors=[_doctor_dict(d, ctx.lang) for d in docs])


def t_slots(ctx: ToolContext, doctor_id: int, date_from: str = "", days: int = 7) -> dict:
    doc = booking.get_doctor(ctx.session, doctor_id)
    start = date.fromisoformat(date_from) if date_from else now_local().date()
    days_out = availability.availability(ctx.session, doc, start, days)
    for d in days_out:  # keep the answer compact for the model
        if "slots" in d and len(d["slots"]) > 12:
            d["slots"] = d["slots"][:12]
            d["more_slots_available"] = True
    absent = [a for a in availability.availability(ctx.session, doc, start, days, only_open=False)
              if a.get("reason") == "doctor_absent"]
    return _ok(doctor=doc.name, booking_mode=doc.booking_mode, available_days=days_out,
               absent_days=[{"date": a["date"], "reason": a.get("absence_reason", "")} for a in absent])


def _pending_key(a: dict) -> dict:
    return {"patient_name": a["patient_name"].strip(), "doctor_id": int(a["doctor_id"]), "date": a["date"],
            "time": (a.get("time") or "")[:5], "visit_type": a["visit_type"]}


def t_book(ctx: ToolContext, patient_name: str, age: int, doctor_id: int, date: str, visit_type: str,
           confirmed: bool, time: str = "") -> dict:
    args = {"patient_name": patient_name, "doctor_id": doctor_id, "date": date, "time": time,
            "visit_type": visit_type}
    doc = booking.get_doctor(ctx.session, doctor_id)
    if doc.booking_mode == "queue":
        args["time"] = ""
    key = _pending_key(args)
    if not confirmed:
        q = booking.quote(ctx.session, owner_phone=ctx.phone, patient_name=patient_name, age=age,
                          doctor_id=doctor_id, day=date, start=args["time"] or None, visit_type=visit_type)
        ctx.conversation.pending_booking = {**key, "age": age, "at": now_local().isoformat()}
        ctx.quoted_this_turn = True
        ctx.last_quote = q
        return _ok(stage="needs_patient_confirmation", summary=q,
                   instruction="NOT booked yet. Send this summary to the patient and ask them to confirm.")

    if ctx.quoted_this_turn:
        # The patient must SEE the summary (with the price) and answer in a later message.
        raise ConfirmationRequired(
            "الحجز لسه متعملش. لازم المريض يشوف ملخص الحجز والسعر ويرد عليه الأول",
            "The booking was NOT made. Do not tell the patient it is booked. Send the summary with the "
            "price now and wait for their reply before calling confirmed=true",
            code="confirmation_required")
    pending = ctx.conversation.pending_booking or {}
    fresh =pending.get("at") and now_local() - datetime.fromisoformat(pending["at"]) < timedelta(minutes=PENDING_TTL_MIN)
    if not fresh or {k: pending.get(k) for k in key} != key:
        raise ConfirmationRequired(
            "الحجز لسه متعملش. لازم الأول نبعت ملخص الحجز للمريض ويوافق عليه",
            "The booking was NOT made. Send the summary (confirmed=false) and get the patient's explicit "
            "approval before confirming", code="confirmation_required")
    appt = booking.book(ctx.session, owner_phone=ctx.phone, patient_name=patient_name, age=age,
                        doctor_id=doctor_id, day=date, start=args["time"] or None, visit_type=visit_type,
                        channel=ctx.channel)
    ctx.conversation.pending_booking = None
    events.emit("appointment.booked", {"appointment_id": appt.id, "doctor_id": appt.doctor_id,
                                       "date": appt.date.isoformat(), "channel": ctx.channel})
    ctx.events.append("booked")
    return _ok(stage="booked", appointment=appointment_dict(appt, ctx.lang))


def t_queue(ctx: ToolContext, appointment_id: int | None = None) -> dict:
    if appointment_id:
        appts = [booking.get_owned(ctx.session, ctx.phone, appointment_id)]
    else:
        appts = booking.list_for_owner(ctx.session, ctx.phone)
    out = [appointment_dict(a, ctx.lang) for a in appts if a.queue_entry]
    if not out:
        return _ok(queue_bookings=[], note="No queue-based bookings on this number.")
    return _ok(queue_bookings=out, tip_ar="يفضل الحضور قبل المعاد المتوقع بربع ساعة")


def t_my_appointments(ctx: ToolContext) -> dict:
    appts = booking.list_for_owner(ctx.session, ctx.phone)
    return _ok(appointments=[appointment_dict(a, ctx.lang) for a in appts])


def t_cancel(ctx: ToolContext, appointment_id: int, reason: str = "") -> dict:
    appt = booking.cancel(ctx.session, ctx.phone, appointment_id, reason=reason)
    events.emit("appointment.cancelled", {"appointment_id": appt.id, "by": "patient"})
    ctx.events.append("cancelled")
    return _ok(cancelled=appointment_dict(appt, ctx.lang))


def t_reschedule(ctx: ToolContext, appointment_id: int, new_date: str, new_time: str = "") -> dict:
    new = booking.reschedule(ctx.session, ctx.phone, appointment_id, new_date, new_time or None)
    events.emit("appointment.rescheduled", {"from": appointment_id, "to": new.id})
    ctx.events.append("rescheduled")
    return _ok(new_appointment=appointment_dict(new, ctx.lang))


def t_handoff(ctx: ToolContext, reason: str, summary: str) -> dict:
    from app.services.handoff import open_handoff

    open_handoff(ctx.session, ctx.conversation, reason, summary, ctx.notifier)
    ctx.handoff_requested = True
    return _ok(handed_off=True, instruction="Tell the patient a staff member will reply shortly. Then stop.")


def t_emergency(ctx: ToolContext, summary: str) -> dict:
    from app.services.handoff import flag_emergency

    if not ctx.emergency_flagged:
        flag_emergency(ctx.session, ctx.conversation, summary, ctx.notifier)
        ctx.emergency_flagged = True
    n = get_clinic().clinic.emergency_number
    return _ok(staff_alerted=True, instruction=f"Tell the patient to call {n} or go to the nearest ER now.")


HANDLERS: dict[str, Callable[..., dict]] = {
    "search_knowledge_base": t_search_kb,
    "get_clinic_info": t_clinic_info,
    "list_doctors": t_list_doctors,
    "get_available_slots": t_slots,
    "book_appointment": t_book,
    "get_queue_number": t_queue,
    "get_my_appointments": t_my_appointments,
    "cancel_appointment": t_cancel,
    "reschedule_appointment": t_reschedule,
    "handoff_to_human": t_handoff,
    "flag_emergency": t_emergency,
}

_ALLOWED_ARGS = {spec.name: set(spec.parameters["properties"]) for spec in TOOL_SPECS}


def execute(ctx: ToolContext, name: str, arguments: dict) -> tuple[dict, bool]:
    """Run a tool; returns (result, is_error). Never raises."""
    handler = HANDLERS.get(name)
    if handler is None:
        return {"ok": False, "error": "unknown_tool"}, True
    # Drop anything not in the schema (e.g. an injected "phone" argument).
    args = {k: v for k, v in (arguments or {}).items() if k in _ALLOWED_ARGS[name] and v is not None}
    try:
        with ctx.session.begin_nested():
            result = handler(ctx, **args)
        return result, False
    except DomainError as e:
        return e.to_dict(), True
    except (TypeError, ValueError) as e:
        return InvalidRequest("بيانات ناقصة أو غير صحيحة", f"Invalid arguments: {e}").to_dict(), True
    except Exception:
        log.exception("tool failed", extra={"tool": name})
        return {"ok": False, "error": "internal_error",
                "message_ar": "حصلت مشكلة تقنية، ممكن أحولك للاستقبال",
                "message_en": "Technical problem; offer to hand off to reception"}, True


def dumps(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)
