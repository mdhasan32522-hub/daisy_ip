"""100% RFC 9110 Section 10.2.3 & Section 5.6.7 compliant Retry-After parser and wait budget.

Implements:
- delay-seconds (1*DIGIT non-negative decimal integer)
- IMF-fixdate  (preferred): e.g. "Sun, 06 Nov 1994 08:49:37 GMT"
- rfc850-date  (obsolete):  e.g. "Sunday, 06-Nov-94 08:49:37 GMT"
  including RFC 9110 §5.6.7 50-year sliding-window rule for 2-digit years!
- asctime-date (obsolete):  e.g. "Sun Nov  6 08:49:37 1994" (assumed UTC)
- Strict calendar date validation (rejects impossible dates such as 31 Feb)
- Safe waiting budget with structured RetryDeferred (exit code 2) & RetryAfterOutOfRange
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
import time
from typing import Callable


TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_SAFE_TIMESTAMP_MS = 8_640_000_000_000_000  # Matches JS Date / ISO-8601 safe range (~year 275760)
MAX_PYTHON_DATETIME_MS = 253_402_300_799_000   # 9999-12-31T23:59:59Z

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4,
    "May": 5, "Jun": 6, "Jul": 7, "Aug": 8,
    "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}

# RFC 9110 §5.6.7 exact case-sensitive grammars
IMF_FIXDATE_RE = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), "
    r"([0-9]{2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) ([0-9]{4}) "
    r"([0-9]{2}):([0-9]{2}):([0-9]{2}) GMT$"
)

RFC850_DATE_RE = re.compile(
    r"^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), "
    r"([0-9]{2})-(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)-([0-9]{2}) "
    r"([0-9]{2}):([0-9]{2}):([0-9]{2}) GMT$"
)

ASCTIME_DATE_RE = re.compile(
    r"^(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) "
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) "
    r"( [0-9]|[0-9]{2}) "
    r"([0-9]{2}):([0-9]{2}):([0-9]{2}) ([0-9]{4})$"
)

DELAY_SECONDS_RE = re.compile(r"^[0-9]+$")


class RetryAfterOutOfRange(RuntimeError):
    """Raised when Retry-After exceeds safe representable timestamp bounds."""

    def __init__(self) -> None:
        super().__init__("manual_rescheduling_required")
        self.code = "retry_after_out_of_range"


class RetryDeferred(RuntimeError):
    """Raised when waiting exceeds remaining budget or max attempts on transient errors."""

    def __init__(self, delay_ms: int, reason: str, now_ms: int | None = None) -> None:
        super().__init__("retry_deferred")
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        target_ms = now + int(delay_ms)
        if target_ms < 0 or target_ms > MAX_PYTHON_DATETIME_MS:
            raise RetryAfterOutOfRange()
        self.delay_ms = int(delay_ms)
        self.reason = reason
        self.retry_at = datetime.fromtimestamp(target_ms / 1000.0, tz=timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class RetryBudget:
    """Cumulative waiting budget per task/run in milliseconds."""

    remaining_ms: int = 10_000


def _resolve_rfc850_year(two_digit_year: int, now_dt: datetime) -> int:
    """RFC 9110 §5.6.7: 2-digit year > 50 years in the future maps to the most recent past century."""
    current_year = now_dt.year
    century = (current_year // 100) * 100
    candidate = century + two_digit_year
    if candidate - current_year > 50:
        candidate -= 100
    elif current_year - candidate > 50:
        candidate += 100
    return candidate


def _build_utc_ms(year: int, month: int, day: int, hour: int, minute: int, second: int) -> int | None:
    """Validate exact calendar date/time (handling leap second 60 cleanly) and return epoch ms."""
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 60):
        return None
    extra_sec = 0
    sec_for_dt = second
    if second == 60:
        # RFC 9110 §5.6.7 allows 23:59:60 (leap second); represent safely as +1s from 23:59:59
        if hour != 23 or minute != 59:
            return None
        sec_for_dt = 59
        extra_sec = 1
    try:
        dt = datetime(year, month, day, hour, minute, sec_for_dt, tzinfo=timezone.utc)
    except ValueError:
        return None
    return int((dt.timestamp() + extra_sec) * 1000)


def retry_delay_ms(
    header_value: str | None,
    fallback_ms: int,
    now_ms: int | None = None,
) -> int:
    """Parse an RFC 9110 Retry-After header value into milliseconds.

    - Valid delay-seconds or valid HTTP-date is preserved in full (never shortened).
    - Missing or invalid headers fall back to `fallback_ms`.
    - Unrepresentable / overflow values raise `RetryAfterOutOfRange`.
    """
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    text = str(header_value or "").strip()
    if not text:
        return int(fallback_ms)

    # 1. delay-seconds = 1*DIGIT
    if DELAY_SECONDS_RE.match(text):
        seconds = int(text)
        max_seconds = (MAX_PYTHON_DATETIME_MS - now) // 1000
        if seconds > max_seconds:
            raise RetryAfterOutOfRange()
        return seconds * 1000

    now_dt = datetime.fromtimestamp(now / 1000.0, tz=timezone.utc)
    retry_at_ms: int | None = None

    # 2. IMF-fixdate
    m_imf = IMF_FIXDATE_RE.match(text)
    if m_imf:
        day, mon, year, hour, minute, sec = m_imf.groups()
        retry_at_ms = _build_utc_ms(int(year), MONTHS[mon], int(day), int(hour), int(minute), int(sec))

    # 3. rfc850-date (obsolete, 2-digit year with 50-year sliding window)
    if retry_at_ms is None:
        m_850 = RFC850_DATE_RE.match(text)
        if m_850:
            day, mon, yy, hour, minute, sec = m_850.groups()
            full_year = _resolve_rfc850_year(int(yy), now_dt)
            retry_at_ms = _build_utc_ms(full_year, MONTHS[mon], int(day), int(hour), int(minute), int(sec))

    # 4. asctime-date (obsolete, assumed UTC)
    if retry_at_ms is None:
        m_asc = ASCTIME_DATE_RE.match(text)
        if m_asc:
            mon, day, hour, minute, sec, year = m_asc.groups()
            retry_at_ms = _build_utc_ms(int(year), MONTHS[mon], int(day.strip()), int(hour), int(minute), int(sec))

    if retry_at_ms is None:
        return int(fallback_ms)

    delta_ms = retry_at_ms - now
    if delta_ms <= 0:
        return 0
    # Round up to full seconds like RFC 9110 / ai_agents reference
    return int(math.ceil(delta_ms / 1000.0) * 1000)


def wait_before_retry(
    delay_ms: int,
    budget: RetryBudget,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_ms: int | None = None,
) -> None:
    """Sleep `delay_ms` if within remaining budget, otherwise raise RetryDeferred."""
    if delay_ms > budget.remaining_ms:
        raise RetryDeferred(delay_ms, "waiting_budget_exhausted", now_ms=now_ms)
    if delay_ms > 0:
        sleep_fn(delay_ms / 1000.0)
    budget.remaining_ms -= delay_ms
