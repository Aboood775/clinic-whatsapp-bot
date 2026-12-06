"""Single place to get "now" in clinic local time. Tests can freeze it."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

_frozen: datetime | None = None


def clinic_tz() -> ZoneInfo:
    from app.config import get_clinic

    return ZoneInfo(get_clinic().clinic.timezone)


def now_local() -> datetime:
    """Naive datetime in clinic local time (Africa/Cairo)."""
    if _frozen is not None:
        return _frozen
    return datetime.now(clinic_tz()).replace(tzinfo=None)


def utcnow() -> datetime:
    if _frozen is not None:  # keep UTC consistent with a frozen local clock in tests
        return _frozen.replace(tzinfo=clinic_tz()).astimezone(timezone.utc).replace(tzinfo=None)
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=clinic_tz()).astimezone(timezone.utc).replace(tzinfo=None)


def freeze(dt: datetime | None) -> None:
    global _frozen
    _frozen = dt
