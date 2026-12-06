"""SQLAlchemy 2.0 models.

Dates/times of visits are stored as *clinic-local* naive values (the clinic lives in
one timezone: Africa/Cairo). Audit timestamps (created_at, ...) are naive UTC.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (JSON, Boolean, Date, DateTime, ForeignKey, Index, Integer, String,
                        Text, Time, UniqueConstraint, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.clock import utcnow


class Base(DeclarativeBase):
    pass


# Appointment statuses
BOOKED = "booked"
CONFIRMED = "confirmed"
ARRIVED = "arrived"
DONE = "done"
CANCELLED = "cancelled"
CANCELLED_BY_CLINIC = "cancelled_by_clinic"
NO_SHOW = "no_show"
ACTIVE_STATUSES = (BOOKED, CONFIRMED, ARRIVED)
STATUS_AR = {BOOKED: "محجوز", CONFIRMED: "مؤكد", ARRIVED: "وصل", DONE: "تم الكشف",
             CANCELLED: "ملغي", CANCELLED_BY_CLINIC: "ملغي من العيادة", NO_SHOW: "لم يحضر"}

# Visit types
VISIT_NEW = "new"
VISIT_FOLLOW_UP = "follow_up"
VISIT_CONSULTATION = "consultation"
VISIT_TYPES = (VISIT_NEW, VISIT_FOLLOW_UP, VISIT_CONSULTATION)
VISIT_AR = {VISIT_NEW: "كشف", VISIT_FOLLOW_UP: "إعادة", VISIT_CONSULTATION: "استشارة"}
VISIT_EN = {VISIT_NEW: "new visit", VISIT_FOLLOW_UP: "follow-up", VISIT_CONSULTATION: "consultation"}

_ACTIVE_SQL = text("status IN ('booked','confirmed','arrived')")


class Patient(Base):
    __tablename__ = "patients"
    __table_args__ = (UniqueConstraint("phone", "name", name="uq_patient_phone_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # The WhatsApp number that owns this patient record. One number can manage
    # several patients (e.g. a mother booking for her children).
    phone: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(120))
    age: Mapped[int | None] = mapped_column(Integer)
    contact_phone: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Doctor(Base):
    __tablename__ = "doctors"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    name_en: Mapped[str] = mapped_column(String(120), default="")
    specialty: Mapped[str] = mapped_column(String(80))
    specialty_en: Mapped[str] = mapped_column(String(80), default="")
    title: Mapped[str] = mapped_column(String(200), default="")
    booking_mode: Mapped[str] = mapped_column(String(10))  # slots | queue
    slot_minutes: Mapped[int] = mapped_column(Integer, default=15)
    avg_minutes_per_patient: Mapped[int] = mapped_column(Integer, default=10)
    price_new: Mapped[int] = mapped_column(Integer)
    price_follow_up: Mapped[int] = mapped_column(Integer)
    price_consultation: Mapped[int] = mapped_column(Integer)
    follow_up_window_days: Mapped[int] = mapped_column(Integer, default=14)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    schedules: Mapped[list["DoctorSchedule"]] = relationship(
        back_populates="doctor", cascade="all, delete-orphan", order_by="DoctorSchedule.weekday")
    absences: Mapped[list["DoctorAbsence"]] = relationship(
        back_populates="doctor", cascade="all, delete-orphan")

    def price_for(self, visit_type: str) -> int:
        return {VISIT_NEW: self.price_new, VISIT_FOLLOW_UP: self.price_follow_up,
                VISIT_CONSULTATION: self.price_consultation}[visit_type]


class DoctorSchedule(Base):
    __tablename__ = "doctor_schedules"

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id", ondelete="CASCADE"), index=True)
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = Monday ... 6 = Sunday (Python)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    max_patients: Mapped[int | None] = mapped_column(Integer)

    doctor: Mapped[Doctor] = relationship(back_populates="schedules")


class DoctorAbsence(Base):
    __tablename__ = "doctor_absences"

    id: Mapped[int] = mapped_column(primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id", ondelete="CASCADE"), index=True)
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(200), default="")
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)

    doctor: Mapped[Doctor] = relationship(back_populates="absences")


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        # Double-booking guard: at most one active booking per doctor/date/time.
        # Partial unique index -> cancelled bookings free the slot again.
        Index("uq_active_slot", "doctor_id", "date", "start_time", unique=True,
              sqlite_where=_ACTIVE_SQL, postgresql_where=_ACTIVE_SQL),
        Index("ix_appt_doctor_date", "doctor_id", "date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    owner_phone: Mapped[str] = mapped_column(String(32), index=True)  # who may view/cancel
    date: Mapped[date] = mapped_column(Date)
    start_time: Mapped[time | None] = mapped_column(Time)  # None for queue-mode bookings
    visit_type: Mapped[str] = mapped_column(String(20))
    price: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default=BOOKED, index=True)
    channel: Mapped[str] = mapped_column(String(20), default="whatsapp")
    created_via: Mapped[str] = mapped_column(String(20), default="bot")  # bot | staff
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancel_reason: Mapped[str] = mapped_column(String(200), default="")
    rescheduled_from_id: Mapped[int | None] = mapped_column(Integer)
    reminder_day_before_at: Mapped[datetime | None] = mapped_column(DateTime)
    reminder_morning_at: Mapped[datetime | None] = mapped_column(DateTime)

    patient: Mapped[Patient] = relationship()
    doctor: Mapped[Doctor] = relationship()
    queue_entry: Mapped["QueueEntry | None"] = relationship(back_populates="appointment", uselist=False)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES


class QueueEntry(Base):
    """نظام الدور: one number per booking, per doctor per day. Numbers are never reused."""
    __tablename__ = "queue_entries"
    __table_args__ = (UniqueConstraint("doctor_id", "date", "number", name="uq_queue_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id"), unique=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    date: Mapped[date] = mapped_column(Date)
    number: Mapped[int] = mapped_column(Integer)
    estimated_time: Mapped[time] = mapped_column(Time)

    appointment: Mapped[Appointment] = relationship(back_populates="queue_entry")


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("channel", "phone", name="uq_conversation_channel_phone"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20))
    phone: Mapped[str] = mapped_column(String(64), index=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    state: Mapped[str] = mapped_column(String(10), default="bot")  # bot | human
    language: Mapped[str] = mapped_column(String(5), default="ar")
    pending_booking: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime)

    messages: Mapped[list["Message"]] = relationship(back_populates="conversation",
                                                     order_by="Message.id")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    sender: Mapped[str] = mapped_column(String(10))  # patient | bot | staff | system
    text: Mapped[str] = mapped_column(Text, default="")
    provider_message_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class Handoff(Base):
    __tablename__ = "handoffs"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    reason: Mapped[str] = mapped_column(String(30))  # patient_request | emergency | unsure | staff_takeover
    note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | resolved
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)
    resolved_by: Mapped[str] = mapped_column(String(80), default="")

    conversation: Mapped[Conversation] = relationship()


class StaffUser(Base):
    __tablename__ = "staff_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default="reception")  # admin | reception
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
