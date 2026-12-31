"""Shared conversions for persisted timestamps."""

from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Optional


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _to_iso(value: Optional[datetime]) -> Optional[str]:
    return _as_utc(value).isoformat() if value is not None else None


def _parse_iso(value: Any) -> Optional[datetime]:
    # Avoid retaining large strings or hashing arbitrary str subclasses.
    if type(value) is str and len(value) <= 128:
        return _parse_iso_cached(value)
    return _parse_iso_uncached(value)


@lru_cache(maxsize=128)
def _parse_iso_cached(value: str) -> Optional[datetime]:
    return _parse_iso_uncached(value)


def _parse_iso_uncached(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        return _as_utc(datetime.fromisoformat(text))
    except (ValueError, OverflowError):
        return None


