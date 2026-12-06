import os

os.environ.update({
    "APP_ENV": "test",
    "LLM_PROVIDER": "fake",
    "EMBEDDING_PROVIDER": "none",
    "SCHEDULER_ENABLED": "false",
    "WHATSAPP_APP_SECRET": "test-app-secret",
    "WHATSAPP_VERIFY_TOKEN": "verify-me",
    "WHATSAPP_TOKEN": "",
    "TELEGRAM_WEBHOOK_SECRET": "tg-secret",
    "STAFF_ALERT_NUMBERS": "201000000999",
    "OUTBOUND_WEBHOOK_URL": "",
    "ADMIN_USERNAME": "admin",
    "ADMIN_PASSWORD": "admin-pass",
    "RATE_LIMIT_PER_MINUTE": "1000",
})

import shutil  # noqa: E402
from datetime import date, datetime  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.config import get_clinic, get_settings  # noqa: E402
from app.core import clock  # noqa: E402
from app.db import session as dbsession  # noqa: E402
from app.db.models import Doctor  # noqa: E402
from app.db.seed import ensure_admin, sync_doctors  # noqa: E402
from app.services.notifications import RecordingNotifier, set_notifier  # noqa: E402

# Monday 23 Nov 2026, 09:00 Cairo time.
#   internal (queue)  -> Sat / Mon / Wed 17-21
#   pediatrics (slots 15m) -> Sun / Tue / Thu 16-20
#   dermatology (slots 20m) -> Sat / Tue 18-22, Thu 12-15
NOW = datetime(2026, 11, 23, 9, 0)
MON = date(2026, 11, 23)
TUE = date(2026, 11, 24)
WED = date(2026, 11, 25)
SAT = date(2026, 11, 28)
SUN = date(2026, 11, 29)

ALICE = "201011111111"
BOB = "201022222222"


@pytest.fixture(autouse=True)
def _frozen_clock():
    assert NOW.weekday() == 0
    clock.freeze(NOW)
    yield
    clock.freeze(None)


@pytest.fixture(scope="session")
def template_db(tmp_path_factory):
    """Build the seeded schema once; each test gets a fresh copy (fast)."""
    path = tmp_path_factory.mktemp("tpl") / "template.db"
    eng = dbsession.init_engine(f"sqlite:///{path.as_posix()}")
    dbsession.create_all()
    with dbsession.session_scope() as s:
        sync_doctors(s, get_clinic())
        ensure_admin(s, get_settings())
    eng.dispose()  # closing the last connection checkpoints the WAL into the main file
    return path


@pytest.fixture
def engine(tmp_path, template_db):
    target = tmp_path / "test.db"
    shutil.copyfile(template_db, target)
    eng = dbsession.init_engine(f"sqlite:///{target.as_posix()}")
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine):
    s = dbsession.SessionLocal()
    yield s
    s.rollback()
    s.close()


@pytest.fixture
def notifier():
    n = RecordingNotifier()
    set_notifier(n)
    yield n
    set_notifier(None)


def doctor(db, key: str) -> Doctor:
    d = db.scalar(select(Doctor).where(Doctor.key == key))
    db.commit()  # don't keep SQLite's write lock (BEGIN IMMEDIATE) while the bot runs
    return d
