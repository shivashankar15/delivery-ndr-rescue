import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

_PHONE_PATTERN = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
_SENSITIVE_KEYS = frozenset(
    {
        "phone",
        "customer_phone",
        "mobile",
        "address",
        "line1",
        "landmark",
        "tms_api_key",
        "api_key",
        "authorization",
        "gemini_api_key",
        "gateway_shared_secret",
        "gateway_shared_secret_next",
        "x-gateway-token",
        "x-tms-api-key",
        "ops_api_key",
        "tms_webhook_secret",
        "x-webhook-secret",
        "token",
        "secret",
    }
)


def hash_awb(awb: str, salt: str = "") -> str:
    """Compute a short non-reversible SHA-256 digest for AWB correlation in logs."""
    return hashlib.sha256(f"{salt}:{awb}".encode("utf-8")).hexdigest()[:12]


def scrub_pii_text(text: str) -> str:
    """Remove Indian mobile numbers from freeform log strings."""
    return _PHONE_PATTERN.sub("[PHONE_REDACTED]", text)


def scrub_pii_value(value: Any, key: str | None = None) -> Any:
    """Recursively redact sensitive keys, raw AWBs, and phone numbers from structured log payloads."""
    if key and key.lower() in _SENSITIVE_KEYS:
        return "[REDACTED]"
    if key and key.lower() == "awb" and isinstance(value, str):
        return hash_awb(value)
    if isinstance(value, dict):
        return {str(k): scrub_pii_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub_pii_value(item) for item in value]
    if isinstance(value, str):
        return scrub_pii_text(value)
    return value


def hash_phone(phone: str, salt: str) -> str:
    """Compute a salted SHA-256 digest for phone suppression matching without storing plain PII."""
    normalized = re.sub(r"\D", "", phone)[-10:]
    return hashlib.sha256(f"{salt}:{normalized}".encode("utf-8")).hexdigest()


def mask_phone(phone: str | None) -> str | None:
    """Return a masked customer identifier (e.g. ******1521) safe for ops UI display."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 4:
        return "****"
    return f"{'*' * max(4, len(digits) - 4)}{digits[-4:]}"


class PiiRedactingFormatter(logging.Formatter):
    """Structured JSON log formatter with automatic PII scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_pii_text(record.getMessage()),
        }
        extra_fields = getattr(record, "extra_fields", None)
        if isinstance(extra_fields, dict):
            payload["context"] = scrub_pii_value(extra_fields)
        if record.exc_info:
            payload["exception"] = scrub_pii_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler()
    handler.setFormatter(PiiRedactingFormatter())
    root.handlers = [handler]


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
