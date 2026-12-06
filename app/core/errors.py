"""Domain errors carry a stable code + bilingual human message."""
from __future__ import annotations


class DomainError(Exception):
    code = "domain_error"

    def __init__(self, message_ar: str, message_en: str = "", code: str | None = None, **extra):
        super().__init__(message_en or message_ar)
        self.message_ar = message_ar
        self.message_en = message_en or message_ar
        if code:
            self.code = code
        self.extra = extra

    def to_dict(self) -> dict:
        return {"ok": False, "error": self.code, "message_ar": self.message_ar,
                "message_en": self.message_en, **self.extra}


class NotFound(DomainError):
    code = "not_found"


class SlotUnavailable(DomainError):
    code = "slot_unavailable"


class DoctorAbsent(DomainError):
    code = "doctor_absent"


class InvalidRequest(DomainError):
    code = "invalid_request"


class ConfirmationRequired(DomainError):
    code = "confirmation_required"
