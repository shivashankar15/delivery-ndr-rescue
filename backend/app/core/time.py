from datetime import date, datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

DateValidationError = Literal["SUNDAY", "PAST_DATE", "BEYOND_3_DAYS"]


def utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def ist_today(reference_utc: datetime | None = None) -> date:
    """Return current calendar date in IST."""
    now = reference_utc or utc_now()
    return now.astimezone(IST).date()


def is_sunday(target_date: date) -> bool:
    return target_date.weekday() == 6


def validate_reattempt_date_ist(
    target_date: date, reference_utc: datetime | None = None
) -> tuple[bool, DateValidationError | None]:
    """Validate a candidate delivery date against IST rules: today..+3 days, no Sundays."""
    today = ist_today(reference_utc)
    if is_sunday(target_date):
        return False, "SUNDAY"
    if target_date < today:
        return False, "PAST_DATE"
    if target_date > today + timedelta(days=3):
        return False, "BEYOND_3_DAYS"
    return True, None


def is_valid_reattempt_date(target_date: date, reference_utc: datetime | None = None) -> bool:
    """TMS allows today through +3 days ahead (IST), excluding Sundays."""
    ok, _ = validate_reattempt_date_ist(target_date, reference_utc)
    return ok


def resolve_day_offset_ist(
    day_offset: int, reference_utc: datetime | None = None
) -> tuple[date, bool]:
    """
    Resolve an offset in IST and indicate whether it was rejected/shifted.
    """
    today = ist_today(reference_utc)
    candidate = today + timedelta(days=day_offset)
    shifted = False
    if is_sunday(candidate):
        shifted = True
        candidate = candidate + timedelta(days=1)
    if candidate > today + timedelta(days=3):
        candidate = today + timedelta(days=max(0, day_offset - 1))
    return candidate, shifted


def valid_reattempt_dates_ist(reference_utc: datetime | None = None) -> list[date]:
    today = ist_today(reference_utc)
    return [
        today + timedelta(days=d)
        for d in range(0, 4)
        if not is_sunday(today + timedelta(days=d))
    ]
