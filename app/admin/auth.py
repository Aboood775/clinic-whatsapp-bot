"""Session login + CSRF for the reception dashboard."""
from __future__ import annotations

from fastapi import HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.ratelimit import RateLimiter
from app.core.security import constant_time_eq, new_token, verify_password
from app.db.models import StaffUser

login_limiter = RateLimiter(limit=10, window_seconds=300)


class LoginRequired(Exception):
    pass


def authenticate(session: Session, username: str, password: str) -> StaffUser | None:
    user = session.scalar(select(StaffUser).where(StaffUser.username == username.strip(),
                                                  StaffUser.active.is_(True)))
    if user and verify_password(password, user.password_hash):
        return user
    return None


def current_user(request: Request) -> str:
    user = request.session.get("user")
    if not user:
        raise LoginRequired()
    return user


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = request.session["csrf"] = new_token()
    return tok


async def check_csrf(request: Request) -> None:
    sent = request.headers.get("x-csrf-token")
    if not sent:
        form = await request.form()
        sent = str(form.get("csrf_token", ""))
    if not constant_time_eq(sent or "", request.session.get("csrf", "") or "-"):
        raise HTTPException(status_code=403, detail="CSRF check failed")


def session_kwargs() -> dict:
    s = get_settings()
    return {"secret_key": s.session_secret, "session_cookie": "clinic_admin", "max_age": 12 * 3600,
            "same_site": "lax", "https_only": s.app_env == "prod"}
