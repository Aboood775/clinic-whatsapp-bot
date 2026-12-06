"""Seed the database from config/clinic.yaml.

    python -m scripts.seed            # add missing doctors + first admin
    python -m scripts.seed --reset    # overwrite doctors from YAML
    python -m scripts.seed --demo     # also add a few demo patients/bookings (for the dashboard)
"""
from __future__ import annotations

import argparse
from datetime import timedelta

from app.config import get_clinic, get_settings
from app.core.logging import setup_logging
from app.db.seed import ensure_admin, sync_doctors
from app.db.session import create_all, session_scope


def add_demo_data() -> None:
    from sqlalchemy import select

    from app.core.clock import now_local
    from app.db.models import Doctor
    from app.services import availability, booking

    with session_scope() as s:
        today = now_local().date()
        doctors = s.scalars(select(Doctor)).all()
        names = ["محمد علي", "سارة حسن", "يوسف إبراهيم", "هبة محمود", "عمر خالد", "نور الدين"]
        i = 0
        for offset in range(0, 7):
            day = today + timedelta(days=offset)
            for doc in doctors:
                info = availability.day_availability(s, doc, day)
                if not info["open"]:
                    continue
                for _ in range(2):
                    try:
                        slot = info["slots"][i % max(len(info["slots"]), 1)] if info.get("slots") else None
                        booking.book(s, owner_phone=f"2010000000{i:02d}", patient_name=names[i % len(names)],
                                     age=20 + i, doctor_id=doc.id, day=day, start=slot,
                                     visit_type="new", channel="whatsapp")
                        i += 1
                    except Exception:
                        i += 1
        print(f"demo bookings attempted: {i}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--reset", action="store_true")
    p.add_argument("--demo", action="store_true")
    args = p.parse_args()
    settings = get_settings()
    setup_logging(settings.log_level)
    create_all()
    with session_scope() as s:
        n = sync_doctors(s, get_clinic(), overwrite=args.reset)
        ensure_admin(s, settings)
    print(f"seed ok: {n} new doctors")
    if args.demo:
        add_demo_data()


if __name__ == "__main__":
    main()
