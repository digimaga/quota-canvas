"""Vercel AI Gateway token pass provider tests with dummy responses only."""

from __future__ import annotations

import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import providers
from quotacanvas.models import PaceStatus, monthly_base_map
from quotacanvas.pacing import compute_pace
from quotacanvas.providers import CredentialError, _base, vercel

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
UTC = timezone.utc

BOTH = {
    # Standard AI Gateway balance is intentionally ignored.
    "balance": {"amount": "999.99", "currency": "USD"},
    "token_pass": {
        "granted": "100.00",
        "remaining": "35.00",
        "resets_at": "2027-01-01T00:00:00Z",
        "window": {
            "limit": "20.00",
            "used": "5.00",
            "resets_at": "2026-12-31T18:00:00+09:00",
            "started_at": "2026-12-31T13:00:00+09:00",
        },
    },
}

PLUS_NO_SHORT = {
    "balance": {"amount": "25.00", "currency": "USD"},
    "token_pass": {
        "granted": "50.00",
        "remaining": "50.00",
        "resets_at": "2027-01-01T00:00:00Z",
    },
}


# ------------------------------------------------------------------ parser

def test_monthly_and_five_hours_are_separate_windows():
    windows = vercel.parse_credits(BOTH)
    by_key = {w.key: w for w in windows}
    assert list(by_key) == ["30d", "5h"]
    assert all(w.provider == "vercel" and w.part_of is None for w in windows)

    monthly = by_key["30d"]
    assert monthly.id == "vercel:30d"
    assert monthly.label == "月間"
    assert monthly.used_percent == pytest.approx(65.0)
    assert monthly.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert monthly.length == timedelta(days=31)
    assert monthly.reset_estimated is False

    short = by_key["5h"]
    assert short.id == "vercel:5h"
    assert short.label == "5時間"
    assert short.used_percent == pytest.approx(25.0)
    assert short.resets_at == datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
    assert short.length == timedelta(hours=5)

    # The 30-day monthly window is the routing base; usages are not mixed.
    assert monthly_base_map(
        [(w.id, w.provider, w.part_of, w.length.total_seconds()) for w in windows]
    ) == {"vercel:5h": "vercel:30d"}


@pytest.mark.parametrize(("reset", "now", "days"), [
    (datetime(2027, 1, 31, 8, tzinfo=UTC),
     datetime(2027, 1, 1, tzinfo=UTC), 31),
    (datetime(2027, 2, 28, 8, tzinfo=UTC),
     datetime(2027, 2, 1, tzinfo=UTC), 28),
    (datetime(2027, 2, 28, 8, tzinfo=UTC),
     datetime(2027, 1, 29, tzinfo=UTC), 31),
    (datetime(2028, 2, 29, 8, tzinfo=UTC),
     datetime(2028, 2, 1, tzinfo=UTC), 29),
    (datetime(2028, 2, 28, 8, tzinfo=UTC),
     datetime(2028, 2, 1, tzinfo=UTC), 31),
    (datetime(2027, 3, 31, 8, tzinfo=UTC),
     datetime(2027, 3, 1, tzinfo=UTC), 31),
    (datetime(2027, 4, 30, 8, tzinfo=UTC),
     datetime(2027, 4, 1, tzinfo=UTC), 30),
    (datetime(2027, 3, 1, 8, tzinfo=UTC),
     datetime(2027, 2, 15, tzinfo=UTC), 28),
    (datetime(2027, 1, 1, 0, tzinfo=UTC),
     datetime(2026, 12, 15, tzinfo=UTC), 31),
    (datetime(2027, 2, 28, 8, tzinfo=UTC), None, 28),
    (datetime(2027, 2, 28, 8, tzinfo=UTC),
     datetime(2027, 1, 31, 8, tzinfo=UTC), 31),
    (datetime(2027, 2, 28, 8, tzinfo=UTC),
     datetime(2027, 1, 31, 8, 0, 1, tzinfo=UTC), 28),
    (datetime(2027, 1, 31, 17, tzinfo=timezone(timedelta(hours=9))),
     datetime(2027, 1, 1, 2, tzinfo=timezone(timedelta(hours=9))), 31),
    (datetime(2027, 2, 28, 8, tzinfo=UTC),
     datetime(2027, 1, 29, 0), 31),
    (datetime(2027, 2, 28, 8),
     datetime(2027, 2, 1, 0, tzinfo=UTC), 28),
    (datetime(9999, 12, 31, 8, tzinfo=UTC),
     datetime(9999, 12, 15, tzinfo=UTC), 31),
])
def test_month_length_follows_calendar_month(reset, now, days):
    assert _base.month_length(reset, now) == timedelta(days=days)


def test_feb_end_boundary_never_drops_elapsed_to_zero():
    data = {
        "token_pass": {
            "granted": "100.00",
            "remaining": "85.00",
            "resets_at": "2027-02-28T08:00:00Z",
        },
    }
    for now, expected_days in (
        (datetime(2027, 1, 31, 7, 59, tzinfo=UTC), 31),
        (datetime(2027, 1, 31, 8, 0, 0, tzinfo=UTC), 31),
        (datetime(2027, 1, 31, 8, 0, 1, tzinfo=UTC), 28),
    ):
        monthly = vercel.parse_credits(data, now)[0]
        assert monthly.length == timedelta(days=expected_days)
        pace = compute_pace(monthly, [], now)
        assert pace.elapsed_fraction > 0
        assert pace.status == PaceStatus.OVER


def test_missing_reset_uses_30_day_fallback():
    data = json.loads(json.dumps(PLUS_NO_SHORT))
    del data["token_pass"]["resets_at"]
    windows = vercel.parse_credits(data)
    assert windows[0].key == "30d"
    assert windows[0].resets_at is None
    assert windows[0].length == timedelta(days=30)


def test_28_day_month_keeps_30d_key_and_routing_base():
    data = {
        "token_pass": {
            "granted": "100.00",
            "remaining": "80.00",
            "resets_at": "2027-02-28T08:00:00Z",
            "window": {
                "limit": "20.00",
                "used": "5.00",
                "resets_at": "2027-02-01T03:00:00Z",
            },
        },
    }
    now = datetime(2027, 2, 1, tzinfo=UTC)
    windows = vercel.parse_credits(data, now)
    assert [w.key for w in windows] == ["30d", "5h"]
    assert windows[0].length == timedelta(days=28)
    assert monthly_base_map(
        [(w.id, w.provider, w.part_of, w.length.total_seconds()) for w in windows]
    ) == {"vercel:5h": "vercel:30d"}


def test_first_day_of_31_day_cycle_is_not_on_track():
    data = {
        "token_pass": {
            "granted": "100.00",
            "remaining": "94.50",
            "resets_at": "2027-01-31T08:00:00Z",
        },
    }
    now = datetime(2026, 12, 31, 17, 0, tzinfo=UTC)
    windows = vercel.parse_credits(data, now)
    monthly = next(w for w in windows if w.key == "30d")
    assert monthly.length == timedelta(days=31)
    pace = compute_pace(monthly, [], now)
    assert pace.elapsed_fraction > 0
    assert pace.status == PaceStatus.OVER


@pytest.mark.parametrize("window", [None, "missing"])
def test_plus_without_short_window_only_has_monthly(window):
    data = json.loads(json.dumps(PLUS_NO_SHORT))
    if window is None:
        data["token_pass"]["window"] = None
    windows = vercel.parse_credits(data)
    assert [w.key for w in windows] == ["30d"]
    assert windows[0].used_percent == pytest.approx(0.0)
    assert windows[0].resets_at == datetime(2027, 1, 1, tzinfo=UTC)


def test_standard_balance_is_ignored_by_fetch(monkeypatch):
    monkeypatch.setattr(vercel, "locate_api_key", lambda *a: ("dummy-key", "env"))
    monkeypatch.setattr(vercel, "http_get_json", lambda url, headers: PLUS_NO_SHORT)
    usage = vercel.fetch(NOW)
    assert usage.balances == []
    assert usage.windows and usage.windows[0].key == "30d"


def test_expired_monthly_period_is_rejected():
    with pytest.raises(ValueError, match="expired monthly allowance"):
        vercel.parse_credits(BOTH, datetime(2027, 1, 1, tzinfo=UTC))


def test_naive_now_is_treated_as_utc():
    monthly = vercel.parse_credits(BOTH, datetime(2026, 12, 31, 12, 0))[0]
    assert monthly.key == "30d"
    assert monthly.length == timedelta(days=31)


def test_naive_now_detects_expired_monthly_period():
    with pytest.raises(ValueError, match="expired monthly allowance"):
        vercel.parse_credits(BOTH, datetime(2027, 1, 1, 0, 0))


@pytest.mark.parametrize("data", [
    None, [], "x",
    {},
    {"balance": {"amount": "10", "currency": "USD"}},
    {"token_pass": None},
    {"token_pass": []},
])
def test_missing_token_pass_is_an_error(data):
    with pytest.raises(ValueError):
        vercel.parse_credits(data)


@pytest.mark.parametrize("patch", [
    {"granted": None},
    {"granted": ""},
    {"granted": "abc"},
    {"granted": True},
    {"granted": float("nan")},
    {"granted": "0"},
    {"granted": "-1"},
    {"remaining": None},
    {"remaining": "x"},
    {"remaining": -1},
    {"remaining": float("inf")},
])
def test_broken_monthly_amounts_are_not_guessed_as_zero(patch):
    data = json.loads(json.dumps(BOTH))
    data["token_pass"].update(patch)
    with pytest.raises(ValueError):
        vercel.parse_credits(data)


@pytest.mark.parametrize("value", ["not-a-date", 123, True, ""])
def test_broken_monthly_reset_is_an_error(value):
    data = json.loads(json.dumps(BOTH))
    data["token_pass"]["resets_at"] = value
    with pytest.raises(ValueError):
        vercel.parse_credits(data)


@pytest.mark.parametrize("patch", [
    {"limit": None},
    {"limit": "0"},
    {"limit": "-5"},
    {"limit": "abc"},
    {"used": None},
    {"used": "abc"},
    {"used": True},
    {"used": -1},
    {"used": float("nan")},
    {"started_at": "broken"},
    {"resets_at": "broken"},
    {"resets_at": 123},
])
def test_broken_short_window_is_an_error(patch):
    data = json.loads(json.dumps(BOTH))
    data["token_pass"]["window"].update(patch)
    with pytest.raises(ValueError):
        vercel.parse_credits(data)


@pytest.mark.parametrize("window", [[], "x", 1])
def test_non_object_short_window_is_an_error(window):
    data = json.loads(json.dumps(BOTH))
    data["token_pass"]["window"] = window
    with pytest.raises(ValueError):
        vercel.parse_credits(data)


# ---------------------------------------------------------- detect / fetch

def test_detect_uses_env_without_network(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available", lambda account: None)
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "dummy-env-key")

    def no_network(*args, **kwargs):
        raise AssertionError("detect must not make a request")

    monkeypatch.setattr(vercel, "http_get_json", no_network)
    detected = vercel.detect()
    assert detected.detected is True and detected.error is None


def test_detect_reports_missing_key(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available", lambda account: None)
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    detected = vercel.detect()
    assert detected.detected is False
    assert detected.error == "API キーが未設定"


def test_fetch_requests_credits_with_bearer_token(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")
    captured = {}

    def fake_http(url, headers, timeout=providers.TIMEOUT):
        captured.update(url=url, headers=headers, timeout=timeout)
        return BOTH

    monkeypatch.setattr(vercel, "http_get_json", fake_http)
    usage = vercel.fetch(NOW)
    assert captured["url"] == "https://ai-gateway.vercel.sh/v1/credits"
    assert captured["headers"]["Authorization"] == "Bearer dummy-key"
    assert captured["headers"]["User-Agent"] == "quota-canvas"
    assert usage.provider == "vercel"
    assert usage.error is None and usage.fetched_at == NOW
    assert [w.key for w in usage.windows] == ["30d", "5h"]


def test_fetch_propagates_http_errors(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")

    def unauthorized(url, headers, timeout=providers.TIMEOUT):
        raise urllib.error.HTTPError(url, 401, "Unauthorized", None, None)

    monkeypatch.setattr(vercel, "http_get_json", unauthorized)
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        vercel.fetch(NOW)
    assert excinfo.value.code == 401


def test_missing_key_raises_credential_error(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available", lambda account: None)
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    with pytest.raises(CredentialError):
        vercel.fetch(NOW)
