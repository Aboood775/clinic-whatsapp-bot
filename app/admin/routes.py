"""Reception dashboard (FastAPI + Jinja2 + HTMX, Arabic RTL)."""
from __future__ import annotations

import logging
import re
from datetime import date, time
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.admin.auth import (LoginRequired, authenticate, check_csrf, csrf_token, current_user,
                            login_limiter, session_kwargs)
from app.config import WEEKDAY_AR, get_clinic
from app.core.clock import now_local, utcnow
from app.core.errors import DomainError
from app.db.models import (ACTIVE_STATUSES, STATUS_AR, VISIT_AR, Appointment, AuditLog, Conversation,
                           Doctor, DoctorAbsence, DoctorSchedule, Handoff, Message)
from app.db.session import get_db
from app.services import absences, availability, booking, events, metrics
from app.services.formatting import fmt_time
from app.services.handoff import release, take_over
from app.services.notifications import get_notifier

log = logging.getLogger(__name__)
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))


def _local_time(dt, fmt: str = "%H:%M") -> str:
    """DB timestamps are naive UTC; show them in the clinic's timezone."""
    if dt is None:
        return "-"
    from datetime import timezone as _tz

    from app.core.clock import clinic_tz

    return dt.replace(tzinfo=_tz.utc).astimezone(clinic_tz()).strftime(fmt)


templates.env.filters["local"] = _local_time


def _wa_format(text: str):
    """Render WhatsApp *bold* like the phone does (text is escaped first)."""
    import html

    from markupsafe import Markup

    return Markup(re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", html.escape(text or "")))


templates.env.filters["wa"] = _wa_format
templates.env.globals.update(STATUS_AR=STATUS_AR, VISIT_AR=VISIT_AR, WEEKDAY_AR=WEEKDAY_AR,
                             fmt_time=fmt_time, clinic=lambda: get_clinic().clinic)
router = APIRouter(prefix="/admin", include_in_schema=False)


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    ctx.setdefault("user", request.session.get("user"))
    ctx["csrf"] = csrf_token(request)
    ctx["open_handoffs"] = ctx.get("open_handoffs")
    if ctx["user"]:  # header chips + notification bell
        from app.config import get_settings
        from app.db.session import get_engine

        # Plain read on a raw DBAPI connection: no ORM session, so it never waits on the
        # request's own transaction (SQLite takes a write lock at BEGIN IMMEDIATE).
        raw = get_engine().raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("SELECT COUNT(DISTINCT conversation_id) FROM handoffs WHERE status = 'open'")
            ctx["alert_count"] = cur.fetchone()[0] or 0
            cur.close()
        finally:
            raw.close()
        ctx["llm_name"] = {"anthropic": "Claude", "openai": "OpenAI", "groq": "Groq", "gemini": "Gemini",
                           "fake": "تجريبي"}.get(get_settings().llm_provider, "")
    return templates.TemplateResponse(request, name, ctx)


def _open_handoffs(db: Session) -> list[Handoff]:
    return list(db.scalars(select(Handoff).where(Handoff.status == "open")
                          .order_by(Handoff.reason != "emergency", Handoff.created_at.desc()).limit(20)))


def _audit(db: Session, actor: str, action: str, **details) -> None:
    db.add(AuditLog(actor=actor, action=action, details=details))


# --------------------------------------------------------------------- auth

@router.get("/login")
def login_page(request: Request):
    return render(request, "login.html", error=None)


@router.post("/login")
async def login(request: Request, db: Session = Depends(get_db), username: str = Form(...),
                password: str = Form(...)):
    await check_csrf(request)
    ip = request.client.host if request.client else "?"
    if not login_limiter.allow(ip):
        return render(request, "login.html", error="محاولات كتير، استنى ٥ دقايق")
    user = authenticate(db, username, password)
    if not user:
        return render(request, "login.html", error="اسم المستخدم أو كلمة المرور غلط")
    request.session.clear()
    request.session["user"] = user.username
    request.session["role"] = user.role
    _audit(db, user.username, "login")
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


# --------------------------------------------------------------------- dashboard

@router.get("")
def dashboard(request: Request, db: Session = Depends(get_db), user: str = Depends(current_user)):
    m30 = metrics.compute(db, 30)
    m1 = metrics.compute(db, 1)
    today = now_local().date()
    per_doctor = []
    for d in db.scalars(select(Doctor).where(Doctor.active.is_(True)).order_by(Doctor.id)):
        rows = db.execute(select(Appointment.status, func.count()).where(
            Appointment.doctor_id == d.id, Appointment.date == today).group_by(Appointment.status)).all()
        per_doctor.append({"doctor": d, "counts": dict(rows), "total": sum(c for s, c in rows
                                                                           if s in ACTIVE_STATUSES + ("done",))})
    max_daily = max([x["messages"] for x in m30["daily"]] + [1])
    return render(request, "dashboard.html", m30=m30, m1=m1, per_doctor=per_doctor,
                  handoffs=_open_handoffs(db), max_daily=max_daily, today=today)


@router.get("/metrics.json")
def metrics_json(days: int = 30, db: Session = Depends(get_db), user: str = Depends(current_user)):
    return JSONResponse(metrics.compute(db, max(1, min(days, 365))))


# --------------------------------------------------------------------- today / appointments

@router.get("/appointments")
def appointments(request: Request, day: str = "", doctor_id: int | None = None,
                 db: Session = Depends(get_db), user: str = Depends(current_user)):
    d = date.fromisoformat(day) if day else now_local().date()
    doctors = list(db.scalars(select(Doctor).order_by(Doctor.id)))
    doc = next((x for x in doctors if x.id == doctor_id), doctors[0] if doctors else None)
    appts = []
    avail = None
    if doc:
        appts = list(db.scalars(select(Appointment).where(Appointment.doctor_id == doc.id, Appointment.date == d)))
        appts.sort(key=lambda a: (a.queue_entry.number if a.queue_entry else 0, a.start_time or time(0)))
        avail = availability.day_availability(db, doc, d)
    return render(request, "appointments.html", day=d, doctors=doctors, doc=doc, appts=appts, avail=avail,
                  absent=availability.absence_on(db, doc.id, d) if doc else None)


@router.post("/appointments/{appt_id}/status")
async def appointment_status(request: Request, appt_id: int, status: str = Form(...),
                             db: Session = Depends(get_db), user: str = Depends(current_user)):
    await check_csrf(request)
    try:
        if status == "cancelled":
            booking.cancel(db, None, appt_id, reason="staff", by_staff=user)
            events.emit("appointment.cancelled", {"appointment_id": appt_id, "by": "staff"})
        else:
            booking.set_status_by_staff(db, appt_id, status, user)
        db.commit()
    except DomainError as e:
        return HTMLResponse(f'<tr><td colspan="8" class="err">{e.message_ar}</td></tr>')
    a = db.get(Appointment, appt_id)
    return render(request, "_appt_row.html", a=a)


@router.post("/appointments/new")
async def appointment_new(request: Request, db: Session = Depends(get_db), user: str = Depends(current_user),
                          doctor_id: int = Form(...), day: str = Form(...), start: str = Form(""),
                          patient_name: str = Form(...), age: int = Form(0), phone: str = Form(...),
                          visit_type: str = Form("new")):
    await check_csrf(request)
    try:
        booking.book(db, owner_phone=phone, patient_name=patient_name, age=age or None, doctor_id=doctor_id,
                     day=day, start=start or None, visit_type=visit_type, channel="whatsapp",
                     created_via="staff")
        db.commit()
        msg = "ok"
    except DomainError as e:
        db.rollback()
        msg = e.message_ar
    return RedirectResponse(f"/admin/appointments?day={day}&doctor_id={doctor_id}&msg={msg}", status_code=303)


# --------------------------------------------------------------------- doctors / schedules / absences

@router.get("/doctors")
def doctors_page(request: Request, db: Session = Depends(get_db), user: str = Depends(current_user)):
    docs = list(db.scalars(select(Doctor).order_by(Doctor.id)))
    upcoming = list(db.scalars(select(DoctorAbsence).where(DoctorAbsence.date_to >= now_local().date())
                               .order_by(DoctorAbsence.date_from)))
    return render(request, "doctors.html", doctors=docs, absences=upcoming, msg=request.query_params.get("msg"))


@router.post("/doctors/{doctor_id}")
async def doctor_update(request: Request, doctor_id: int, db: Session = Depends(get_db),
                        user: str = Depends(current_user), name: str = Form(...), specialty: str = Form(...),
                        booking_mode: str = Form(...), slot_minutes: int = Form(15),
                        avg_minutes_per_patient: int = Form(10), price_new: int = Form(...),
                        price_follow_up: int = Form(...), price_consultation: int = Form(...),
                        follow_up_window_days: int = Form(14), active: str = Form("")):
    await check_csrf(request)
    d = db.get(Doctor, doctor_id)
    if d and booking_mode in ("slots", "queue"):
        d.name, d.specialty, d.booking_mode = name.strip(), specialty.strip(), booking_mode
        d.slot_minutes = max(5, slot_minutes)
        d.avg_minutes_per_patient = max(1, avg_minutes_per_patient)
        d.price_new, d.price_follow_up, d.price_consultation = (max(0, price_new), max(0, price_follow_up),
                                                                 max(0, price_consultation))
        d.follow_up_window_days = max(0, follow_up_window_days)
        d.active = bool(active)
        _audit(db, user, "doctor.update", doctor_id=doctor_id)
        db.commit()
    return RedirectResponse("/admin/doctors?msg=تم الحفظ", status_code=303)


@router.post("/doctors/{doctor_id}/schedules")
async def schedule_add(request: Request, doctor_id: int, db: Session = Depends(get_db),
                       user: str = Depends(current_user), weekday: int = Form(...), start: str = Form(...),
                       end: str = Form(...), max_patients: int = Form(0)):
    await check_csrf(request)
    st, en = time.fromisoformat(start), time.fromisoformat(end)
    if en > st and 0 <= weekday <= 6:
        db.add(DoctorSchedule(doctor_id=doctor_id, weekday=weekday, start_time=st, end_time=en,
                              max_patients=max_patients or None))
        _audit(db, user, "schedule.add", doctor_id=doctor_id)
        db.commit()
    return RedirectResponse("/admin/doctors?msg=تمت إضافة الموعد", status_code=303)


@router.post("/schedules/{schedule_id}/delete")
async def schedule_delete(request: Request, schedule_id: int, db: Session = Depends(get_db),
                          user: str = Depends(current_user)):
    await check_csrf(request)
    s = db.get(DoctorSchedule, schedule_id)
    if s:
        db.delete(s)
        _audit(db, user, "schedule.delete", schedule_id=schedule_id)
        db.commit()
    return RedirectResponse("/admin/doctors?msg=تم الحذف", status_code=303)


@router.post("/doctors/{doctor_id}/absences")
async def absence_add(request: Request, doctor_id: int, db: Session = Depends(get_db),
                      user: str = Depends(current_user), date_from: str = Form(...), date_to: str = Form(""),
                      reason: str = Form("")):
    await check_csrf(request)
    try:
        df = date.fromisoformat(date_from)
        ab, affected = absences.add_absence(db, doctor_id, df, date.fromisoformat(date_to) if date_to else df,
                                            reason.strip(), actor=user)
        db.commit()
        sent = absences.notify_affected(db, ab, affected, get_notifier())
        db.commit()
        msg = f"تم تسجيل الغياب - اتلغى {len(affected)} حجز واتبلغ {sent} مريض"
    except (DomainError, ValueError) as e:
        db.rollback()
        msg = getattr(e, "message_ar", "تاريخ غير صحيح")
    return RedirectResponse(f"/admin/doctors?msg={msg}", status_code=303)


@router.post("/absences/{absence_id}/delete")
async def absence_delete(request: Request, absence_id: int, db: Session = Depends(get_db),
                         user: str = Depends(current_user)):
    await check_csrf(request)
    ab = db.get(DoctorAbsence, absence_id)
    if ab:
        db.delete(ab)
        _audit(db, user, "absence.delete", absence_id=absence_id)
        db.commit()
    return RedirectResponse("/admin/doctors?msg=تم حذف الغياب (الحجوزات الملغية مش بترجع تلقائي)",
                            status_code=303)


# --------------------------------------------------------------------- conversations

@router.get("/conversations")
def conversations(request: Request, state: str = "", q: str = "", db: Session = Depends(get_db),
                  user: str = Depends(current_user)):
    query = select(Conversation).order_by(Conversation.last_message_at.desc().nulls_last()).limit(100)
    if state in ("bot", "human"):
        query = query.where(Conversation.state == state)
    if q:
        query = query.where((Conversation.phone.contains(q)) | (Conversation.display_name.contains(q)))
    convs = list(db.scalars(query))
    open_ids = set(db.scalars(select(Handoff.conversation_id).where(Handoff.status == "open")))
    emergency_ids = set(db.scalars(select(Handoff.conversation_id).where(Handoff.status == "open",
                                                                         Handoff.reason == "emergency")))
    return render(request, "conversations.html", convs=convs, open_ids=open_ids, emergency_ids=emergency_ids,
                  state=state, q=q)


@router.get("/conversations/{conv_id}")
def conversation_view(request: Request, conv_id: int, db: Session = Depends(get_db),
                      user: str = Depends(current_user)):
    conv = db.get(Conversation, conv_id)
    if not conv:
        return RedirectResponse("/admin/conversations", status_code=303)
    appts = booking.list_for_owner(db, conv.phone, upcoming_only=False)[-10:]
    handoffs = list(db.scalars(select(Handoff).where(Handoff.conversation_id == conv.id)
                               .order_by(Handoff.id.desc()).limit(10)))
    return render(request, "conversation.html", conv=conv, msgs=_messages(db, conv), appts=appts,
                  handoffs=handoffs)


def _messages(db: Session, conv: Conversation) -> list[Message]:
    return list(db.scalars(select(Message).where(Message.conversation_id == conv.id)
                           .order_by(Message.id.desc()).limit(200)))[::-1]


@router.get("/conversations/{conv_id}/messages")
def conversation_messages(request: Request, conv_id: int, db: Session = Depends(get_db),
                          user: str = Depends(current_user)):
    conv = db.get(Conversation, conv_id)
    return render(request, "_messages.html", conv=conv, msgs=_messages(db, conv) if conv else [])


@router.post("/conversations/{conv_id}/takeover")
async def conversation_takeover(request: Request, conv_id: int, db: Session = Depends(get_db),
                                user: str = Depends(current_user)):
    await check_csrf(request)
    conv = db.get(Conversation, conv_id)
    if conv:
        take_over(db, conv, user)
        db.commit()
    return RedirectResponse(f"/admin/conversations/{conv_id}", status_code=303)


@router.post("/conversations/{conv_id}/release")
async def conversation_release(request: Request, conv_id: int, db: Session = Depends(get_db),
                               user: str = Depends(current_user)):
    await check_csrf(request)
    conv = db.get(Conversation, conv_id)
    if conv:
        release(db, conv, user)
        db.commit()
    return RedirectResponse(f"/admin/conversations/{conv_id}", status_code=303)


@router.post("/conversations/{conv_id}/send")
async def conversation_send(request: Request, conv_id: int, text: str = Form(...),
                            db: Session = Depends(get_db), user: str = Depends(current_user)):
    await check_csrf(request)
    conv = db.get(Conversation, conv_id)
    text = text.strip()[:4000]
    if conv and text:
        if conv.state != "human":  # staff replying = taking over
            take_over(db, conv, user)
        from app.channels.registry import get_channel

        get_channel(conv.channel).send_text(conv.phone, text)
        db.add(Message(conversation_id=conv.id, direction="out", sender="staff", text=text,
                       meta={"staff": user}))
        conv.last_message_at = utcnow()
        db.commit()
    return RedirectResponse(f"/admin/conversations/{conv_id}", status_code=303)


# --------------------------------------------------------------------- try the bot

TRY_CHANNEL = "console"
TRY_SUGGESTIONS = [
    "العيادة فين ومواعيدها إيه؟",
    "عايزة أحجز لبنتي عند دكتورة الأطفال",
    "بكام الكشف عند دكتور الجلدية؟",
    "بتقبلوا تأمين نقابة المعلمين؟",
    "عندي صداع آخد دوا إيه؟",
    "الحقوني بابا عنده ألم جامد في صدره",
]


def _try_phone(request: Request, reset: bool = False) -> str:
    """A fake patient number per staff session, so each tester gets their own chat."""
    import secrets

    phone = request.session.get("try_phone")
    if reset or not phone:
        phone = "2019" + "".join(str(secrets.randbelow(10)) for _ in range(8))
        request.session["try_phone"] = phone
    return phone


def _try_messages(db: Session, phone: str) -> list[Message]:
    conv = db.scalar(select(Conversation).where(Conversation.channel == TRY_CHANNEL,
                                                Conversation.phone == phone))
    return _messages(db, conv) if conv else []


@router.get("/try")
def try_page(request: Request, db: Session = Depends(get_db), user: str = Depends(current_user)):
    from app.config import get_settings

    phone = _try_phone(request)
    return render(request, "try.html", msgs=_try_messages(db, phone), phone=phone,
                  suggestions=TRY_SUGGESTIONS, llm=get_settings().llm_provider)


@router.post("/try/send")
async def try_send(request: Request, text: str = Form(""), db: Session = Depends(get_db),
                   user: str = Depends(current_user)):
    from starlette.concurrency import run_in_threadpool

    from app.agent.orchestrator import handle_incoming
    from app.channels.base import IncomingMessage
    from app.services.notifications import RecordingNotifier

    await check_csrf(request)
    phone = _try_phone(request)
    text = text.strip()[:1000]
    if text:
        # RecordingNotifier: staff alerts from test chats are not sent to real staff phones.
        await run_in_threadpool(handle_incoming, IncomingMessage(channel=TRY_CHANNEL, phone=phone, text=text,
                                                                 display_name=f"تجربة ({user})"),
                                RecordingNotifier())
    db.expire_all()
    return render(request, "_try_messages.html", msgs=_try_messages(db, phone))


@router.post("/try/reset")
async def try_reset(request: Request, user: str = Depends(current_user)):
    await check_csrf(request)
    _try_phone(request, reset=True)
    return RedirectResponse("/admin/try", status_code=303)


# --------------------------------------------------------------------- knowledge base

def _kb_dir() -> Path:
    from app.rag.retriever import kb_path

    p = kb_path()
    p.mkdir(parents=True, exist_ok=True)
    return p


_SAFE_NAME = re.compile(r"^[\w\-]+\.md$")


@router.get("/kb")
def kb_page(request: Request, file: str = "", user: str = Depends(current_user)):
    files = sorted(p.name for p in _kb_dir().glob("*.md"))
    current = file if file in files else (files[0] if files else "")
    content = (_kb_dir() / current).read_text(encoding="utf-8") if current else ""
    return render(request, "kb.html", files=files, current=current, content=content,
                  msg=request.query_params.get("msg"))


@router.post("/kb")
async def kb_save(request: Request, user: str = Depends(current_user), db: Session = Depends(get_db),
                  filename: str = Form(...), content: str = Form("")):
    await check_csrf(request)
    filename = filename.strip()
    if not filename.endswith(".md"):
        filename += ".md"
    if not _SAFE_NAME.match(filename):  # no path traversal
        return RedirectResponse("/admin/kb?msg=اسم ملف غير صالح", status_code=303)
    (_kb_dir() / filename).write_text(content.replace("\r\n", "\n"), encoding="utf-8")
    _audit(db, user, "kb.save", file=filename)
    db.commit()
    from app.rag.retriever import get_kb

    stats = get_kb().build()
    return RedirectResponse(f"/admin/kb?file={filename}&msg=تم الحفظ وإعادة الفهرسة ({stats['chunks']} جزء)",
                            status_code=303)


def mount_admin(app: FastAPI) -> None:
    app.add_middleware(SessionMiddleware, **session_kwargs())
    app.mount("/admin/static", StaticFiles(directory=str(HERE / "static")), name="admin-static")
    app.include_router(router)

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired) -> Response:
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/admin/login"})
        return RedirectResponse("/admin/login", status_code=303)
