"""Fireworks Nexus provider tests with dummy responses only."""

from __future__ import annotations

import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import providers
from quotacanvas.account_scope import account_scope, capture_account_scope
from quotacanvas.models import monthly_base_map
from quotacanvas.providers import CredentialError, _base, fireworks

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
UTC = timezone.utc

ACCOUNTS = {"accounts": [{"name": "accounts/dummy-account"}]}
USERS = {"users": [{"name": "accounts/dummy-account/users/dummy-user"}]}
PLAN = {
    "monthly": {
        "usedPercent": 42.5,
        "startTime": "2026-12-01T00:00:00Z",
        "endTime": "2027-01-01T00:00:00Z",
    },
    "rollingWindow": {
        "usedPercent": 12.25,
        "startTime": "2026-12-31T10:00:00Z",
        "endTime": "2026-12-31T15:00:00Z",
    },
}


def _plan():
    return json.loads(json.dumps(PLAN))


# ------------------------------------------------------------------ parser

def test_monthly_and_five_hours_are_separate_windows():
    windows = fireworks.parse_plan_usage(PLAN)
    by_key = {w.key: w for w in windows}
    assert list(by_key) == ["30d", "5h"]
    assert all(w.provider == "fireworks" and w.part_of is None for w in windows)

    monthly = by_key["30d"]
    assert monthly.id == "fireworks:30d"
    assert monthly.label == "月間"
    assert monthly.used_percent == pytest.approx(42.5)
    assert monthly.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    assert monthly.length == timedelta(days=31)

    short = by_key["5h"]
    assert short.id == "fireworks:5h"
    assert short.label == "5時間"
    assert short.used_percent == pytest.approx(12.25)
    assert short.resets_at == datetime(2026, 12, 31, 15, 0, tzinfo=UTC)
    assert short.length == timedelta(hours=5)

    assert monthly_base_map(
        [(w.id, w.provider, w.part_of, w.length.total_seconds()) for w in windows]
    ) == {"fireworks:5h": "fireworks:30d"}


def test_idle_rolling_window_allows_null_reset():
    data = _plan()
    data["rollingWindow"] = {
        "usedPercent": 0.0,
        "startTime": None,
        "endTime": None,
    }
    windows = fireworks.parse_plan_usage(data)
    by_key = {w.key: w for w in windows}
    assert by_key["5h"].used_percent == 0.0
    assert by_key["5h"].resets_at is None
    assert by_key["5h"].length == timedelta(hours=5)


def test_null_rolling_window_is_idle_five_hour_window():
    data = _plan()
    data["rollingWindow"] = None
    data["overageStatus"] = "NOT_ENABLED"
    windows = fireworks.parse_plan_usage(data)
    assert [w.key for w in windows] == ["30d", "5h"]
    assert windows[0].used_percent == pytest.approx(42.5)
    short = windows[1]
    assert short.id == "fireworks:5h"
    assert short.label == "5時間"
    assert short.used_percent == 0.0
    assert short.resets_at is None
    assert short.length == timedelta(hours=5)


def test_missing_rolling_window_key_is_an_error():
    with pytest.raises(ValueError, match="invalid Fireworks rollingWindow usage"):
        fireworks.parse_plan_usage({"monthly": PLAN["monthly"]})


def test_shortened_monthly_period_uses_reported_length():
    data = _plan()
    end = datetime(2026, 12, 11, tzinfo=UTC)
    data["monthly"].update({
        "startTime": "2026-12-01T00:00:00Z",
        "endTime": end.isoformat(),
    })
    monthly = fireworks.parse_plan_usage(data)[0]
    assert monthly.length == timedelta(days=10)
    assert monthly.resets_at == end


def test_expired_monthly_period_is_rejected():
    with pytest.raises(ValueError, match="expired monthly allowance"):
        fireworks.parse_plan_usage(PLAN, datetime(2027, 1, 1, tzinfo=UTC))


def test_naive_now_is_treated_as_utc():
    windows = fireworks.parse_plan_usage(PLAN, datetime(2026, 12, 31, 12, 0))
    assert [w.key for w in windows] == ["30d", "5h"]


def test_naive_now_detects_expired_monthly_period():
    with pytest.raises(ValueError, match="expired monthly allowance"):
        fireworks.parse_plan_usage(PLAN, datetime(2027, 1, 1, 0, 0))


def test_exactly_28_day_monthly_period_uses_measured_length():
    data = _plan()
    data["monthly"].update({
        "startTime": "2026-12-04T00:00:00Z",
        "endTime": "2027-01-01T00:00:00Z",
    })
    monthly = fireworks.parse_plan_usage(data)[0]
    assert monthly.length == timedelta(days=28)


@pytest.mark.parametrize("value", [
    None, "x", True, float("nan"), -0.1, 100.1,
])
@pytest.mark.parametrize("which", ["monthly", "rollingWindow"])
def test_broken_used_percent_is_an_error(which, value):
    data = _plan()
    data[which]["usedPercent"] = value
    with pytest.raises(ValueError):
        fireworks.parse_plan_usage(data)


@pytest.mark.parametrize("which", ["monthly", "rollingWindow"])
def test_missing_used_percent_is_an_error(which):
    data = _plan()
    del data[which]["usedPercent"]
    with pytest.raises(ValueError):
        fireworks.parse_plan_usage(data)


@pytest.mark.parametrize("data", [
    None, [], "x", {}, {"monthly": PLAN["monthly"]},
    {"rollingWindow": PLAN["rollingWindow"]},
    {"monthly": [], "rollingWindow": []},
    {"monthly": None, "rollingWindow": None},
])
def test_unsupported_or_malformed_plan_shape_is_an_error(data):
    with pytest.raises(ValueError):
        fireworks.parse_plan_usage(data)


@pytest.mark.parametrize("field,value", [
    ("startTime", "not-a-date"),
    ("endTime", "not-a-date"),
    ("startTime", None),
    ("endTime", None),
    ("startTime", 123),
    ("endTime", True),
])
def test_broken_monthly_period_is_an_error(field, value):
    data = _plan()
    data["monthly"][field] = value
    with pytest.raises(ValueError):
        fireworks.parse_plan_usage(data)


def test_monthly_period_must_move_forward():
    data = _plan()
    data["monthly"]["startTime"] = "2027-01-01T00:00:00Z"
    data["monthly"]["endTime"] = "2026-12-01T00:00:00Z"
    with pytest.raises(ValueError):
        fireworks.parse_plan_usage(data)


@pytest.mark.parametrize("field,value", [
    ("startTime", "not-a-date"),
    ("endTime", "not-a-date"),
    ("endTime", 123),
    ("endTime", True),
])
def test_broken_rolling_window_reset_is_an_error(field, value):
    data = _plan()
    data["rollingWindow"][field] = value
    with pytest.raises(ValueError):
        fireworks.parse_plan_usage(data)


# ------------------------------------------------------- discovery / shape

def test_parse_accounts_and_users():
    account = fireworks.parse_accounts(ACCOUNTS)
    user = fireworks.parse_users(USERS, account)
    assert account == "dummy-account"
    assert user == "dummy-user"


@pytest.mark.parametrize("response", [
    {"accounts": []},
    {"accounts": [{"name": "accounts/a"}, {"name": "accounts/b"}]},
    {"accounts": [{"name": "accounts/a"}], "nextPageToken": "next"},
    {"accounts": [{"name": "accounts/a"}], "next_page_token": "next"},
    {"accounts": "x"},
    {"accounts": [None]},
    {"accounts": [{"name": 1}]},
    {"accounts": [{"name": "accounts/"}]},
    {"accounts": [{"name": "accounts/a/b"}]},
    {"accounts": [{"name": "accounts/../x"}]},
    {"accounts": [{"name": "accounts/a?b"}]},
    {"accounts": [{"name": "accounts/a b"}]},
    {"accounts": [{"name": "accounts/%2e%2e"}]},
    {},
    None,
])
def test_accounts_multiple_pages_or_invalid_shape_are_errors(response):
    with pytest.raises(ValueError) as excinfo:
        fireworks.parse_accounts(response)
    # Account names from the response must not leak into the error text.
    assert "accounts/" not in str(excinfo.value)
    assert "accounts/a" not in str(excinfo.value)


@pytest.mark.parametrize("response", [
    {"users": []},
    {"users": [{"name": "accounts/dummy-account/users/a"},
               {"name": "accounts/dummy-account/users/b"}]},
    {"users": [{"name": "accounts/dummy-account/users/a"}],
     "nextPageToken": "next"},
    {"users": [{"name": "accounts/other/users/a"}]},
    {"users": [{"name": "accounts/dummy-account/users/"}]},
    {"users": [{"name": "accounts/dummy-account/users/a/b"}]},
    {"users": [{"name": "accounts/dummy-account/users/.."}]},
    {"users": [{"name": "accounts/dummy-account/users/a?b"}]},
    {"users": "x"},
    {},
])
def test_users_multiple_pages_or_invalid_shape_are_errors(response):
    with pytest.raises(ValueError) as excinfo:
        fireworks.parse_users(response, "dummy-account")
    assert "dummy-user" not in str(excinfo.value)
    assert "accounts/other" not in str(excinfo.value)


# ---------------------------------------------------------- detect / fetch

def test_detect_uses_env_without_network(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available", lambda account: None)
    monkeypatch.setenv("FIREWORKS_API_KEY", "dummy-env-key")

    def no_network(*args, **kwargs):
        raise AssertionError("detect must not make a request")

    monkeypatch.setattr(fireworks, "http_get_json", no_network)
    detected = fireworks.detect()
    assert detected.detected is True and detected.error is None


def test_detect_reports_missing_key(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available", lambda account: None)
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    detected = fireworks.detect()
    assert detected.detected is False
    assert detected.error == "API キーが未設定"


def _fake_api(responses, calls):
    def fake_http(url, headers, timeout=providers.TIMEOUT):
        calls.append((url, headers))
        value = responses[url]
        if isinstance(value, BaseException):
            raise value
        return value

    return fake_http


def test_fetch_discovers_single_account_user_and_usage(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")
    calls = []
    responses = {
        "https://api.fireworks.ai/v1/accounts?pageSize=2": ACCOUNTS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users?pageSize=2": USERS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users/dummy-user/"
        "nexusPlanUsage": PLAN,
    }
    monkeypatch.setattr(fireworks, "http_get_json", _fake_api(responses, calls))

    with capture_account_scope() as scopes:
        usage = fireworks.fetch(NOW)
        assert scopes["fireworks"] == account_scope("fireworks", "dummy-key")

    assert [url for url, _ in calls] == list(responses)
    for _, headers in calls:
        assert headers["Authorization"] == "Bearer dummy-key"
        assert headers["User-Agent"] == "quota-canvas"
    assert usage.provider == "fireworks"
    assert usage.name == "Fireworks"
    assert usage.error is None and usage.fetched_at == NOW
    assert [w.key for w in usage.windows] == ["30d", "5h"]
    # Discovered account/user must not appear in the returned public value.
    assert "dummy-account" not in repr(usage)
    assert "dummy-user" not in repr(usage)


def test_fetch_accepts_null_rolling_window(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")
    calls = []
    usage_response = _plan()
    usage_response["rollingWindow"] = None
    usage_response["overageStatus"] = "NOT_ENABLED"
    responses = {
        "https://api.fireworks.ai/v1/accounts?pageSize=2": ACCOUNTS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users?pageSize=2": USERS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users/dummy-user/"
        "nexusPlanUsage": usage_response,
    }
    monkeypatch.setattr(fireworks, "http_get_json", _fake_api(responses, calls))

    usage = fireworks.fetch(NOW)
    assert usage.provider == "fireworks"
    assert usage.error is None
    assert [w.key for w in usage.windows] == ["30d", "5h"]
    short = usage.windows[1]
    assert short.used_percent == 0.0
    assert short.resets_at is None
    assert short.length == timedelta(hours=5)


def test_fetch_uses_extra_account_key(monkeypatch):
    reads = []

    def read_key(account):
        reads.append(account)
        return "dummy-extra-key"

    monkeypatch.setattr(_base.keychain, "read_available", read_key)
    calls = []
    responses = {
        "https://api.fireworks.ai/v1/accounts?pageSize=2": ACCOUNTS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users?pageSize=2": USERS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users/dummy-user/"
        "nexusPlanUsage": PLAN,
    }
    monkeypatch.setattr(fireworks, "http_get_json", _fake_api(responses, calls))
    usage = fireworks.fetch(NOW, account="fireworks@work")
    assert usage.provider == "fireworks"
    assert reads == ["fireworks@work"]
    assert all(h["Authorization"] == "Bearer dummy-extra-key" for _, h in calls)


def test_fetch_rejects_multiple_account_candidates(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")
    calls = []
    responses = {
        "https://api.fireworks.ai/v1/accounts?pageSize=2": {
            "accounts": [{"name": "accounts/dummy-account"},
                         {"name": "accounts/dummy-other"}],
        },
    }
    monkeypatch.setattr(fireworks, "http_get_json", _fake_api(responses, calls))
    with pytest.raises(ValueError) as excinfo:
        fireworks.fetch(NOW)
    assert len(calls) == 1
    assert "dummy-account" not in str(excinfo.value)
    assert "dummy-other" not in str(excinfo.value)


def test_fetch_rejects_paginated_users(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")
    calls = []
    responses = {
        "https://api.fireworks.ai/v1/accounts?pageSize=2": ACCOUNTS,
        "https://api.fireworks.ai/v1/accounts/dummy-account/users?pageSize=2": {
            "users": [{"name": "accounts/dummy-account/users/dummy-user"}],
            "nextPageToken": "next",
        },
    }
    monkeypatch.setattr(fireworks, "http_get_json", _fake_api(responses, calls))
    with pytest.raises(ValueError):
        fireworks.fetch(NOW)
    assert len(calls) == 2


def test_fetch_propagates_http_errors_without_leaking_names(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available",
                        lambda account: "dummy-key")
    calls = []
    responses = {
        "https://api.fireworks.ai/v1/accounts?pageSize=2": urllib.error.HTTPError(
            "https://api.fireworks.ai/v1/accounts?pageSize=2", 401,
            "Unauthorized", {}, None),
    }
    monkeypatch.setattr(fireworks, "http_get_json", _fake_api(responses, calls))
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        fireworks.fetch(NOW)
    assert excinfo.value.code == 401


def test_missing_key_raises_credential_error(monkeypatch):
    monkeypatch.setattr(_base.keychain, "read_available", lambda account: None)
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    with pytest.raises(CredentialError):
        fireworks.fetch(NOW)
