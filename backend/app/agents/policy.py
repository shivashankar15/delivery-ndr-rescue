import re
from datetime import date, datetime, timedelta

from app.core.time import ist_today, validate_reattempt_date_ist

_STOP_PATTERNS = (
    re.compile(r"^\s*stop\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(r"\bstop\s+(?:bhejna|messaging|messages|texting|contacting)\b", re.IGNORECASE),
    re.compile(r"\b(?:unsubscribe|opt\s*-?\s*out|do\s+not\s+message|don'?t\s+message)\b", re.IGNORECASE),
    re.compile(r"(?:bhejna\s+band\s+karo|message\s+mat\s+karo|mat\s+bhejo)", re.IGNORECASE),
    re.compile(r"(?:मैसेज\s*बंद\s*करो|संदेश\s*मत\s*भेजो|रोकें)"),
    re.compile(r"(?:செய்தி\s*அனுப்பாதீர்கள்|நிறுத்துங்கள்|niruthu|niruthunga)", re.IGNORECASE),
    re.compile(r"(?:ಸಂದೇಶ\s*ನಿಲ್ಲಿಸಿ|ಮೆಸೇಜ್\s*ಬೇಡ|ನಿಲ್ಲಿಸಿ|nillisi|message\s+beda)", re.IGNORECASE),
)

_ABUSE_MARKERS = (
    "useless",
    "idiot",
    "idiots",
    "stupid",
    "worst company",
    "go to hell",
    "shut up",
    "bloody",
    "pagal",
    "bekaar",
    "dimaag mat khao",
    "bakwas",
    "बेकार",
    "परेशान मत करो",
    "बकवास",
    "பயனற்றவர்கள்",
    "தொல்லை",
    "ಪ್ರಯೋಜನವಿಲ್ಲ",
    "ತೊಂದರೆ ಕೊಡಬೇಡಿ",
)

_PROMISE_MARKERS = (
    "discount",
    "refund",
    "free delivery",
    "free shipping",
    "cashback",
    "waive",
    "chhoot",
    "छूट",
    "रिफंड",
    "मुफ्त",
    "தள்ளுபடி",
    "thallupadi",
    "ರಿಯಾಯಿತಿ",
    "ಮರುಪಾವತಿ",
)

_FORBIDDEN_REPLY_PATTERNS = (
    re.compile(r"\b\d+%\s*(?:off|discount)\b", re.IGNORECASE),
    re.compile(r"\b(?:we\s+(?:will|can)\s+(?:give|offer|provide)\s+(?:a\s+)?(?:discount|refund|free\s+delivery))\b", re.IGNORECASE),
    re.compile(r"\b(?:refund\s+(?:approved|processed|issued))\b", re.IGNORECASE),
)

_FALSE_TMS_COMPLETION_PATTERNS = (
    re.compile(
        r"\b(?:has\s+been\s+(?:scheduled|updated|saved|cancelled|confirmed)\s+in\s+our\s+system)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bpayment\s+link\s*:\s*https?://", re.IGNORECASE),
)


def is_stop_message(text: str) -> bool:
    return any(p.search(text) for p in _STOP_PATTERNS)


def is_abusive_message(text: str) -> bool:
    lower = text.lower()
    return any(m in lower or m in text for m in _ABUSE_MARKERS)


def is_discount_or_refund_request(text: str) -> bool:
    lower = text.lower()
    return any(m in lower or m in text for m in _PROMISE_MARKERS)


def reply_violates_no_promise_policy(reply_text: str) -> bool:
    return any(p.search(reply_text) for p in _FORBIDDEN_REPLY_PATTERNS)


def reply_claims_tms_completion(reply_text: str) -> bool:
    return any(p.search(reply_text) for p in _FALSE_TMS_COMPLETION_PATTERNS)


def parse_explicit_date_from_text(
    text: str, reference_utc: datetime | None = None
) -> tuple[date | None, str | None]:
    """
    Detect explicit calendar dates, Sunday requests, or out-of-window phrases in IST.
    Returns (parsed_date, error_code) where error_code is SUNDAY | BEYOND_3_DAYS | PAST_DATE | None.
    """
    lower = text.lower()
    today = ist_today(reference_utc)

    # Explicit Sunday mention
    if any(
        k in lower or k in text
        for k in (
            "sunday",
            "itwar",
            "रविवार",
            "ஞாயிறு",
            "ஞாயிற்றுக்கிழமை",
            "nyayiru",
            "ಭಾನುವಾರ",
            "bhanuvara",
            "ರವಿವಾರ",
            "ravivara",
        )
    ):
        # Find upcoming Sunday in IST (could be today if today is Sunday)
        days_until_sun = (6 - today.weekday()) % 7
        return today + timedelta(days=days_until_sun), "SUNDAY"

    # Explicit ISO date YYYY-MM-DD
    iso_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if iso_match:
        try:
            parsed = date.fromisoformat(iso_match.group(1))
            ok, err = validate_reattempt_date_ist(parsed, reference_utc)
            return parsed, err if not ok else None
        except ValueError:
            pass

    # Explicit "in N days" / "N days later" / "next week" / "next month"
    if any(
        k in lower or k in text
        for k in (
            "next week",
            "agle hafte",
            "agla hafta",
            "next month",
            "अगले हफ्ते",
            "அடுத்த வாரம்",
            "ಮುಂದಿನ ವಾರ",
            "mundina vaara",
            "ಮುಂದಿನ ತಿಂಗಳು",
        )
    ):
        return today + timedelta(days=7), "BEYOND_3_DAYS"

    n_days_match = re.search(r"\b(?:in|after)\s+(\d{1,2})\s+days?\b", lower)
    if n_days_match:
        n = int(n_days_match.group(1))
        cand = today + timedelta(days=n)
        ok, err = validate_reattempt_date_ist(cand, reference_utc)
        return cand, err if not ok else None

    return None, None
