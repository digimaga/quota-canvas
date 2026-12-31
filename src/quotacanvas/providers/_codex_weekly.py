"""Confirm early drops in Codex's main weekly quota before publishing them."""

from datetime import datetime, timedelta
from threading import Lock
from typing import NamedTuple

from ..models import ProviderUsage
from ._base import ErrorKind


_NEAR_ZERO_PERCENT = 1.0
_MIN_DROP_PERCENTAGE_POINTS = 10.0
_CONFIRMATION_MAX_AGE = timedelta(minutes=30)


class _Reading(NamedTuple):
    scope: tuple[str, str]
    resets_at: datetime | None
    used_percent: float


def _early_drop(previous: _Reading | None, current: _Reading | None, at: datetime) -> bool:
    return (previous is not None and current is not None and previous.scope == current.scope
            and previous.resets_at is not None and at < previous.resets_at
            and 0 <= current.used_percent <= _NEAR_ZERO_PERCENT
            and previous.used_percent - current.used_percent >= _MIN_DROP_PERCENTAGE_POINTS)


class WeeklyResetGuard:
    """In-process evidence only, scoped to the last observed account and plan."""

    def __init__(self) -> None:
        self._trusted: _Reading | None = None
        self._pending_at: datetime | None = None
        self._latest_at: datetime | None = None
        self._lock = Lock()

    def check(self, usage: ProviderUsage, account_id: str | None) -> ProviderUsage:
        if usage.error or usage.fetched_at is None:
            return usage
        weekly = next((win for win in usage.windows if win.key == "weekly"), None)
        reading = None
        if weekly is not None and account_id and usage.name not in ("Codex", "Codex Unknown"):
            reading = _Reading((account_id, usage.name), weekly.resets_at, weekly.used_percent)
        if self._accept(reading, usage.fetched_at):
            return usage
        return ProviderUsage("codex", "Codex", fetched_at=usage.fetched_at,
                             error="Codex: weekly reset awaiting confirmation",
                             error_kind=ErrorKind.TRANSIENT.value)

    def _accept(self, reading: _Reading | None, at: datetime) -> bool:
        with self._lock:
            early_drop = _early_drop(self._trusted, reading, at)
            if self._latest_at is not None and at < self._latest_at:
                return not early_drop  # Leave newer evidence intact.
            self._latest_at = at
            pending_at = self._pending_at
            if early_drop:
                if pending_at is None or at - pending_at > _CONFIRMATION_MAX_AGE:
                    self._pending_at = at
                    return False
                if at == pending_at:
                    return False
            # A different account or plan starts a new baseline.
            self._trusted = reading
            self._pending_at = None
            return True
