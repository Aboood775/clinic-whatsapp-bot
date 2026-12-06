"""Application settings (.env) and clinic configuration (YAML)."""
from __future__ import annotations

from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent

WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WEEKDAY_AR = {0: "الاتنين", 1: "التلات", 2: "الأربع", 3: "الخميس", 4: "الجمعة", 5: "السبت", 6: "الحد"}
WEEKDAY_EN = {0: "Monday", 1: "Tuesday", 2: "Wednesday", 3: "Thursday", 4: "Friday", 5: "Saturday", 6: "Sunday"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["dev", "prod", "test"] = "dev"
    database_url: str = "sqlite:///./data/clinic.db"
    clinic_config_path: str = "config/clinic.yaml"
    log_level: str = "INFO"
    public_base_url: str = "http://localhost:8000"

    llm_provider: Literal["anthropic", "openai", "groq", "gemini", "fake"] = "groq"
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    anthropic_fallbacks: str = "default"  # server-side refusal fallback ("" to disable)
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    # Free options (both speak the OpenAI chat-completions API)
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-lite-latest"
    llm_max_tool_rounds: int = 6
    history_messages: int = 20

    kb_dir: str = "knowledge_base"
    chroma_dir: str = "./data/chroma"
    embedding_provider: Literal["fastembed", "openai", "none"] = "fastembed"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = "change-me-verify-token"
    whatsapp_api_version: str = "v21.0"

    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""

    staff_alert_numbers: str = ""

    session_secret: str = "dev-insecure-session-secret-change-me"
    admin_username: str = "admin"
    admin_password: str = "admin"

    outbound_webhook_url: str = ""
    outbound_webhook_secret: str = ""

    rate_limit_per_minute: int = 12
    scheduler_enabled: bool = True

    @property
    def staff_numbers(self) -> list[str]:
        return [n.strip() for n in self.staff_alert_numbers.split(",") if n.strip()]

    @model_validator(mode="after")
    def _check_prod(self) -> "Settings":
        if self.app_env == "prod":
            if self.session_secret.startswith("dev-") or len(self.session_secret) < 32:
                raise ValueError("SESSION_SECRET must be a random string of 32+ chars in prod")
            if self.admin_password in ("admin", "change-me", ""):
                raise ValueError("ADMIN_PASSWORD must be changed in prod")
        return self


# ---------------------------------------------------------------- clinic.yaml

class ScheduleCfg(BaseModel):
    day: str
    start: time
    end: time
    max_patients: int | None = None

    @field_validator("day")
    @classmethod
    def _day(cls, v: str) -> str:
        v = v.lower()[:3]
        if v not in WEEKDAYS:
            raise ValueError(f"invalid weekday: {v}")
        return v

    @model_validator(mode="after")
    def _order(self) -> "ScheduleCfg":
        if self.end <= self.start:
            raise ValueError("schedule end must be after start")
        return self


class PricesCfg(BaseModel):
    new: int = Field(ge=0)
    follow_up: int = Field(ge=0)
    consultation: int = Field(ge=0)


class DoctorCfg(BaseModel):
    key: str
    name: str
    name_en: str
    specialty: str
    specialty_en: str
    title: str = ""
    booking_mode: Literal["slots", "queue"]
    slot_minutes: int = 15
    avg_minutes_per_patient: int = 10
    prices: PricesCfg
    follow_up_window_days: int = 14
    schedule: list[ScheduleCfg]


class ClinicInfo(BaseModel):
    name: str
    name_en: str
    city: str = ""
    address: str
    address_en: str = ""
    maps_url: str = ""
    phone: str = ""
    timezone: str = "Africa/Cairo"
    emergency_number: str = "123"
    currency: str = "جنيه"


class BookingCfg(BaseModel):
    max_days_ahead: int = 14
    min_minutes_before_slot: int = 30
    cancel_min_hours: int = 2
    reminder_morning_hour: int = 8
    reminder_hours_before: int = 24
    no_show_mark_hour: int = 23


class TemplatesCfg(BaseModel):
    reminder: str = "appointment_reminder"
    reminder_language: str = "ar"
    clinic_notice: str = "clinic_notice"


class ClinicConfig(BaseModel):
    clinic: ClinicInfo
    booking: BookingCfg = BookingCfg()
    whatsapp_templates: TemplatesCfg = TemplatesCfg()
    doctors: list[DoctorCfg]


@lru_cache
def get_settings() -> Settings:
    return Settings()


_clinic_cache: dict[str, ClinicConfig] = {}


def load_clinic_config(path: str | Path | None = None) -> ClinicConfig:
    p = Path(path or get_settings().clinic_config_path)
    if not p.is_absolute():
        p = BASE_DIR / p
    key = str(p)
    if key not in _clinic_cache:
        with open(p, encoding="utf-8") as f:
            _clinic_cache[key] = ClinicConfig.model_validate(yaml.safe_load(f))
    return _clinic_cache[key]


def get_clinic() -> ClinicConfig:
    return load_clinic_config()
