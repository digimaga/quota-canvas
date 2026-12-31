"""Kimi Code membership usage, fetched with a dedicated API key."""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from ..account_scope import note_account_scope
from ..i18n import t
from ..models import ProviderUsage, Window
from ._base import (
    USER_AGENT, Detection, Provider, _parse_iso, detect_api_key, finite_number,
    http_get_json, locate_api_key, month_length,
)

ID = "kimicode"
NAME = "Kimi Code"
KEY_ENV = "KIMI_CODE_API_KEY"
DEFAULT_REGION = "international"
USAGE_URLS = {
    DEFAULT_REGION: "https://api.kimi.ai/coding/v1/usages",
    "china": "https://api.kimi.com/coding/v1/usages",
}

_POOLS = (
    ("5h", "limit_5h", "five_hours", timedelta(hours=5)),
    ("monthly", "limit_month_total", "kimicode_monthly", timedelta(days=30)),
    ("weekly", "limit_7d", "weekly", timedelta(days=7)),
)
_LEGACY_UNIT_SECONDS = {"TIME_UNIT_MINUTE": 60, "TIME_UNIT_HOUR": 3600, "TIME_UNIT_DAY": 86400}


def _object(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _nonnegative_number(value: Any) -> Optional[float]:
    try:
        number = finite_number(value)
    except (ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _ratio(entry: Dict[str, Any]) -> Optional[float]:
    ratio = _nonnegative_number(entry.get("used_ratio"))
    return ratio if ratio is not None and ratio <= 1 else None


def _legacy_ratio(detail: Dict[str, Any]) -> Optional[float]:
    limit = _nonnegative_number(detail.get("limit"))
    if not limit:
        return None
    used = _nonnegative_number(detail.get("used"))
    if used is not None:
        return min(used, limit) / limit
    remaining = _nonnegative_number(detail.get("remaining"))
    if remaining is not None and remaining <= limit:
        return (limit - remaining) / limit
    return None


def _legacy_details(data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    details: Dict[str, Dict[str, Any]] = {}
    monthly = _object(_object(data.get("usages")).get("limit_month_total"))
    if _ratio(monthly) is None:
        details["weekly"] = _object(data.get("usage"))
    limits = data.get("limits")
    if not isinstance(limits, list):
        return details
    for limit in limits:
        item = _object(limit)
        detail = _object(item.get("detail"))
        if _legacy_ratio(detail) is None:
            continue
        # Older endpoints omit window metadata for the 5h limit.
        window = _object(item.get("window"))
        unit = window.get("timeUnit", window.get("time_unit"))
        duration = _nonnegative_number(window.get("duration"))
        if duration is not None and isinstance(unit, str):
            seconds = duration * _LEGACY_UNIT_SECONDS.get(unit, 0)
        else:
            seconds = 5 * 3600 if item.get("window") is None else 0
        if seconds == 5 * 3600:
            details.setdefault("5h", detail)
        elif seconds == 7 * 86400 and _legacy_ratio(details.get("weekly", {})) is None:
            details["weekly"] = detail
    return details


def parse_usage(response: Any, now: Optional[datetime] = None) -> List[Window]:
    data = _object(response)
    usages = _object(data.get("usages"))
    legacy = _legacy_details(data)
    windows = []
    for key, pool, label, length in _POOLS:
        entry = _object(usages.get(pool))
        ratio = _ratio(entry)
        if ratio is None:
            entry = legacy.get(key, {})
            ratio = _legacy_ratio(entry)
        if ratio is None:
            continue
        reset = _parse_iso(entry.get("reset_time", entry.get("resetTime")))
        window_length = (
            month_length(reset, now)
            if key == "monthly" and reset is not None else length
        )
        window = Window(ID, key, t(f"providers.window.{label}"), ratio * 100,
                        reset, window_length)
        windows.append(window)
        if key == "monthly":
            code = _ratio(_object(usages.get("limit_month_code")))
            if code is not None and code <= ratio:
                windows.append(Window(ID, "monthly_code", NAME, code * 100,
                                      reset, window_length, part_of=key))
    if not windows:
        raise ValueError("no valid Kimi Code quota windows")
    return windows


def detect() -> Detection:
    return detect_api_key(ID, NAME, KEY_ENV)


def fetch(now: datetime, *, region: Optional[str] = None) -> ProviderUsage:
    if region is None:
        raise RuntimeError("Kimi Code is disabled")
    url = USAGE_URLS[region]
    key, _ = locate_api_key(ID, KEY_ENV)
    note_account_scope(ID, key, region)
    data = http_get_json(url, {"Authorization": "Bearer " + key,
                               "Accept": "application/json", "User-Agent": USER_AGENT})
    return ProviderUsage(ID, NAME, parse_usage(data, now), None, now)


PROVIDER = Provider(ID, NAME, True, detect, fetch, recommendable=False)
