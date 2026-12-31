"""Command Code provider: parser, key lookup order, offline detect and fetch.

Dummy values only; no network or real credentials.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import providers
from quotacanvas.providers import CredentialError, commandcode

NOW = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)
UTC = timezone.utc

CREDITS = {
    "credits": {"belowThreshold": False, "creditThreshold": 0,
                "monthlyCredits": 56.0, "purchasedCredits": 0, "freeCredits": 0},
    "windowLimits": {
        "limited": True, "exceeded": None,
        "fiveHour": {"used": 3.5, "cap": 14, "exceeded": False,
                     "resetAt": 1795000000000},
        "weekly": {"used": 7, "cap": 35, "exceeded": False, "resetAt": 0},
    },
    "sandboxAccess": True,
}
SUBSCRIPTION = {
    "success": True,
    "data": {"status": "active", "planId": "individual-goat",
             "currentPeriodStart": "2026-11-17T04:45:43.000Z",
             "currentPeriodEnd": "2026-12-17T04:45:43.000Z"},
}


def _auth_file(monkeypatch, tmp_path, payload):
    path = tmp_path / "cc-auth.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setattr(commandcode, "_auth_file", lambda: path)
    return path


# --------------------------------------------------------------- parser

def test_parse_windows_and_name():
    name, windows, balances = commandcode.parse_commandcode(CREDITS, SUBSCRIPTION, NOW)
    assert name == "Command Code GOAT"
    by_key = {w.key: w for w in windows}
    assert list(by_key) == ["5h", "weekly", "30d"]

    five = by_key["5h"]
    assert five.id == "commandcode:5h"
    assert five.used_percent == pytest.approx(25.0)
    assert five.resets_at == datetime.fromtimestamp(1795000000, tz=UTC)  # ミリ秒
    assert five.length == timedelta(hours=5)

    weekly = by_key["weekly"]
    assert weekly.id == "commandcode:weekly"
    assert weekly.used_percent == pytest.approx(20.0)
    assert weekly.resets_at is None  # 窓がまだ開いていない (resetAt 0)
    assert weekly.length == timedelta(days=7)

    month = by_key["30d"]
    assert month.used_percent == pytest.approx(20.0)  # (70 - 56) / 70
    assert month.resets_at == datetime(2026, 12, 17, 4, 45, 43, tzinfo=UTC)
    assert month.length == timedelta(days=30)
    assert balances == []


def test_reset_at_seconds_and_millis():
    assert commandcode._reset_at(1795000000) == datetime.fromtimestamp(1795000000, tz=UTC)
    assert commandcode._reset_at(1795000000000) == datetime.fromtimestamp(1795000000, tz=UTC)
    for bad in (0, -5, None, "x", True, float("nan"), float("inf")):
        assert commandcode._reset_at(bad) is None


def test_exceeded_forces_full():
    data = {"windowLimits": {"limited": True,
            "fiveHour": {"used": 1, "cap": 14, "exceeded": True, "resetAt": 0},
            "weekly": {"used": 99, "cap": 35, "exceeded": False, "resetAt": 0}}}
    _, windows, _ = commandcode.parse_commandcode(data)
    by_key = {w.key: w for w in windows}
    assert by_key["5h"].used_percent == 100.0
    assert by_key["weekly"].used_percent == 100.0  # 99/35 を 100 に丸める


def test_bad_windows_are_skipped_and_none_valid_raises():
    data = {"windowLimits": {"limited": True,
            "fiveHour": {"used": "x", "cap": 14},
            "weekly": {"used": 1, "cap": 0}}}
    with pytest.raises(ValueError):
        commandcode.parse_commandcode(data)
    data["windowLimits"]["weekly"] = {"used": 5, "cap": 10}
    _, windows, _ = commandcode.parse_commandcode(data)
    assert [w.key for w in windows] == ["weekly"]


def test_not_limited_account_has_no_cap_windows():
    data = {"credits": {"monthlyCredits": 10},
            "windowLimits": {"limited": False,
                             "fiveHour": {"used": 1, "cap": 14},
                             "weekly": {"used": 1, "cap": 35}}}
    with pytest.raises(ValueError):
        commandcode.parse_commandcode(data)  # 購読が無く、月間の窓も出ない
    _, windows, _ = commandcode.parse_commandcode(data, SUBSCRIPTION)
    assert [w.key for w in windows] == ["30d"]


@pytest.mark.parametrize("sub", [
    None, {}, {"data": None},
    {"data": {"status": "canceled", "planId": "individual-goat"}},
    {"data": {"status": "active", "planId": "individual-unknown"}},
    {"data": {"status": "active", "planId": 5}},
])
def test_monthly_needs_active_known_plan(sub):
    _, windows, _ = commandcode.parse_commandcode(CREDITS, sub)
    assert [w.key for w in windows] == ["5h", "weekly"]


def test_monthly_pool_with_purchased_and_free_and_balance():
    data = dict(CREDITS)
    data["credits"] = {"monthlyCredits": 35, "purchasedCredits": 20, "freeCredits": 5}
    _, windows, balances = commandcode.parse_commandcode(data, SUBSCRIPTION)
    month = {w.key: w for w in windows}["30d"]
    # pool = 70 + 20 + 5 = 95、残り = 35 + 20 + 5 = 60
    assert month.used_percent == pytest.approx(35 / 95 * 100)
    assert [(b.currency, b.amount) for b in balances] == [("USD", 25.0)]


def test_monthly_remaining_above_plan_total_extends_pool():
    data = dict(CREDITS)
    data["credits"] = {"monthlyCredits": 100}  # プラン表より大きい (表が古い)
    _, windows, _ = commandcode.parse_commandcode(data, SUBSCRIPTION)
    assert {w.key: w for w in windows}["30d"].used_percent == 0.0


def test_monthly_period_length_uses_measured_duration():
    sub = {"success": True, "data": {
        "status": "active", "planId": "individual-goat",
        "currentPeriodStart": "2026-11-16T04:45:43.000Z",
        "currentPeriodEnd": "2026-12-17T04:45:43.000Z",
    }}
    _, windows, _ = commandcode.parse_commandcode(CREDITS, sub, NOW)
    month = {w.key: w for w in windows}["30d"]
    assert month.key == "30d"
    assert month.length == timedelta(days=31)


def test_monthly_period_without_start_falls_back_to_calendar_month():
    sub = {"success": True, "data": {
        "status": "active", "planId": "individual-goat",
        "currentPeriodEnd": "2027-01-01T00:00:00Z",
    }}
    now = datetime(2026, 12, 15, tzinfo=UTC)
    _, windows, _ = commandcode.parse_commandcode(CREDITS, sub, now)
    month = {w.key: w for w in windows}["30d"]
    assert month.key == "30d"
    assert month.length == timedelta(days=31)


def test_naive_now_is_accepted_by_parser_and_fallback():
    naive_now = datetime(2026, 11, 17, 12, 0, 0)
    _, windows, _ = commandcode.parse_commandcode(CREDITS, SUBSCRIPTION, naive_now)
    month = {w.key: w for w in windows}["30d"]
    assert month.resets_at == datetime(2026, 12, 17, 4, 45, 43, tzinfo=UTC)

    commandcode._remember_subscription(SUBSCRIPTION, "dummy-key", None, None)
    fallback = commandcode._fallback_subscription(naive_now, "dummy-key", None, None)
    assert fallback is not None
    expired = commandcode._fallback_subscription(
        datetime(2026, 12, 18, 0, 0), "dummy-key", None, None)
    assert expired is None


def test_plan_prefix_matching_prefers_longest():
    assert commandcode._plan_prefix("individual-pro-v1") == "individual-pro-v1"
    assert commandcode._plan_prefix("individual_pro") == "individual-pro"
    assert commandcode._plan_prefix("teams-pro-2026") == "teams-pro"
    assert commandcode._plan_prefix(None) is None
    sub = {"data": {"status": "active", "planId": "individual-pro-v1"}}
    name, _, _ = commandcode.parse_commandcode(CREDITS, sub)
    assert name == "Command Code Pro"


def test_negative_extra_credits_count_as_zero():
    data = dict(CREDITS)
    data["credits"] = {"monthlyCredits": 0, "purchasedCredits": -3, "freeCredits": None}
    _, windows, balances = commandcode.parse_commandcode(data, SUBSCRIPTION)
    assert {w.key: w for w in windows}["30d"].used_percent == 100.0
    assert balances == []


@pytest.mark.parametrize("credits", [{}, None, {"monthlyCredits": "x"},
                                     {"monthlyCredits": None, "purchasedCredits": 5}])
def test_missing_monthly_credits_gives_no_monthly_window(credits):
    data = dict(CREDITS)
    data["credits"] = credits
    _, windows, _ = commandcode.parse_commandcode(data, SUBSCRIPTION)
    assert [w.key for w in windows] == ["5h", "weekly"]


@pytest.mark.parametrize("bad", [None, [], "x", 3])
def test_parse_rejects_non_object(bad):
    with pytest.raises(ValueError):
        commandcode.parse_commandcode(bad)


def test_parse_rejects_non_object_credits():
    with pytest.raises(ValueError):
        commandcode.parse_commandcode({"credits": [], "windowLimits": CREDITS["windowLimits"]})


# ---------------------------------------------------------- credentials

def test_key_order_keychain_env_file(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "file-key"})
    assert commandcode.locate_commandcode_key()[0] == "file-key"

    monkeypatch.setenv("COMMANDCODE_API_KEY", " env-key ")
    key, source = commandcode.locate_commandcode_key()
    assert key == "env-key" and "COMMANDCODE_API_KEY" in source

    from quotacanvas import keychain
    monkeypatch.setattr(keychain, "read_available",
                        lambda provider: "kc-key" if provider == "commandcode" else None)
    assert commandcode.locate_commandcode_key()[0] == "kc-key"


@pytest.mark.parametrize("payload", [{}, {"apiKey": ""}, {"apiKey": 5}, [], "x"])
def test_bad_auth_file_means_no_key(monkeypatch, tmp_path, payload):
    _auth_file(monkeypatch, tmp_path, payload)
    with pytest.raises(CredentialError):
        commandcode.locate_commandcode_key()


def test_missing_and_corrupt_auth_file(monkeypatch, tmp_path):
    with pytest.raises(CredentialError):
        commandcode.locate_commandcode_key()
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(commandcode, "_auth_file", lambda: path)
    with pytest.raises(CredentialError):
        commandcode.locate_commandcode_key()


def test_detect_does_not_touch_network(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise AssertionError("detect must not use the network")
    monkeypatch.setattr(commandcode, "http_get_json", boom)
    missing = commandcode.detect()
    assert missing.detected is False and missing.error
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    found = commandcode.detect()
    assert found.detected is True
    assert "Command Code" in found.source


# ---------------------------------------------------------------- fetch

class _Api:
    def __init__(self, whoami, credits=CREDITS, subscription=SUBSCRIPTION):
        self.calls = []
        self.responses = {
            "/alpha/whoami?limits=1": whoami,
            "/alpha/billing/credits": credits,
            "/alpha/billing/subscriptions": subscription,
        }

    def __call__(self, url, headers=None, timeout=None):
        path = url[len(commandcode.COMMANDCODE_API_URL):]
        self.calls.append((path, headers, timeout))
        value = self.responses[path.split("?orgId=")[0]]
        if isinstance(value, BaseException):
            raise value
        return value


def _http_error(code):
    return urllib.error.HTTPError("https://example.test", code, "x", {}, None)


def test_fetch_individual(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "dummy-key"})
    api = _Api({"success": True, "org": None})
    monkeypatch.setattr(commandcode, "http_get_json", api)
    usage = commandcode.fetch(NOW)
    assert usage.provider == "commandcode"
    assert usage.name == "Command Code GOAT"
    assert [w.key for w in usage.windows] == ["5h", "weekly", "30d"]
    assert usage.fetched_at == NOW and usage.error is None
    assert [c[0] for c in api.calls] == [
        "/alpha/whoami?limits=1", "/alpha/billing/credits", "/alpha/billing/subscriptions"]
    for _, headers, _ in api.calls:
        assert headers["Authorization"] == "Bearer dummy-key"
        assert headers["User-Agent"] == "quota-canvas"


def test_fetch_passes_org_id(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _Api({"org": {"id": "org 1"}})
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    assert api.calls[1][0] == "/alpha/billing/credits?orgId=org+1"
    assert api.calls[2][0] == "/alpha/billing/subscriptions?orgId=org+1"


def test_fetch_survives_optional_failures(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _Api(_http_error(500), subscription=urllib.error.URLError("down"))
    monkeypatch.setattr(commandcode, "http_get_json", api)
    usage = commandcode.fetch(NOW)
    assert usage.name == "Command Code"
    assert [w.key for w in usage.windows] == ["5h", "weekly"]


def test_fetch_survives_truncated_optional_body(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _Api({"org": None}, subscription=http.client.IncompleteRead(b"{"))
    monkeypatch.setattr(commandcode, "http_get_json", api)
    usage = commandcode.fetch(NOW)
    assert [w.key for w in usage.windows] == ["5h", "weekly"]


@pytest.mark.parametrize("code", [401, 403])
@pytest.mark.parametrize("failing", ["whoami", "credits", "subscription"])
def test_fetch_auth_failure_is_credential_error(monkeypatch, tmp_path, code, failing):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    kwargs = {"whoami": {"org": None}}
    if failing == "whoami":
        kwargs["whoami"] = _http_error(code)
    elif failing == "credits":
        kwargs["credits"] = _http_error(code)
    else:
        kwargs["subscription"] = _http_error(code)
    monkeypatch.setattr(commandcode, "http_get_json", _Api(**kwargs))
    with pytest.raises(CredentialError):
        commandcode.fetch(NOW)


def test_fetch_server_error_on_credits_propagates(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    monkeypatch.setattr(commandcode, "http_get_json",
                        _Api({"org": None}, credits=_http_error(500)))
    with pytest.raises(urllib.error.HTTPError):
        commandcode.fetch(NOW)


def test_fetch_without_key_raises_credential_error():
    with pytest.raises(CredentialError):
        commandcode.fetch(NOW)


def test_registered():
    assert providers.REGISTRY["commandcode"] is commandcode.PROVIDER
    assert commandcode.PROVIDER.needs_key is True


# ------------------------------------------- subscriptions の一時的な失敗

@pytest.fixture(autouse=True)
def _clear_subscription_cache():
    """前回の購読のキャッシュはプロセス内で共有するので、テストごとに空にする。"""
    commandcode._clear_subscription()
    yield
    commandcode._clear_subscription()


class _SequenceApi:
    """パスごとに応答 (または例外) を順番に返す偽 API。最後の 1 つは繰り返す。"""

    def __init__(self, whoami=None, credits=None, subscriptions=None):
        self.responses = {
            "/alpha/whoami?limits=1": whoami if whoami is not None
            else [{"success": True, "org": None}],
            "/alpha/billing/credits": credits if credits is not None else [CREDITS],
            "/alpha/billing/subscriptions":
                subscriptions if subscriptions is not None else [SUBSCRIPTION],
        }
        self.calls = []

    def __call__(self, url, headers=None, timeout=None):
        path = url[len(commandcode.COMMANDCODE_API_URL):]
        path = path.split("?orgId=")[0]
        self.calls.append(path)
        queue = self.responses[path]
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(value, BaseException):
            raise value
        return value


def _subscription_ok(period_end="2026-12-17T04:45:43.000Z",
                     period_start="2026-11-17T04:45:43.000Z",
                     plan_id="individual-goat", status="active"):
    return {"success": True, "data": {
        "status": status, "planId": plan_id,
        "currentPeriodStart": period_start, "currentPeriodEnd": period_end}}


def test_transient_subscription_failure_keeps_monthly_window(monkeypatch, tmp_path):
    """2 回目の subscriptions だけ失敗しても、同じ請求期間の月間枠を出し続ける。"""
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[
        _subscription_ok(), urllib.error.URLError("temporary")])
    monkeypatch.setattr(commandcode, "http_get_json", api)

    first = commandcode.fetch(NOW)
    second = commandcode.fetch(NOW + timedelta(hours=1))

    for usage in (first, second):
        assert usage.name == "Command Code GOAT"
        month = {w.key: w for w in usage.windows}["30d"]
        # 前回の請求期間のリセット時刻をそのまま使う (作り直さない)
        assert month.resets_at == datetime(2026, 12, 17, 4, 45, 43, tzinfo=UTC)
        assert month.resets_at > NOW
        assert month.used_percent == pytest.approx(20.0)
    assert [w.key for w in second.windows] == ["5h", "weekly", "30d"]


@pytest.mark.parametrize("failure", [
    urllib.error.HTTPError("https://example.test", 500, "x", {}, None),
    urllib.error.URLError("down"),
    http.client.IncompleteRead(b"{"),
    ValueError("broken json"),
])
def test_subscription_fallback_covers_common_transient_failures(monkeypatch, tmp_path, failure):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[_subscription_ok(), failure])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    usage = commandcode.fetch(NOW + timedelta(minutes=5))
    assert {w.key: w for w in usage.windows}["30d"].used_percent == pytest.approx(20.0)


def test_expired_period_is_not_reused(monkeypatch, tmp_path):
    """請求期間が終わっていたら前回値を使わない (過去の reset を未来に見せない)。"""
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[
        _subscription_ok(period_start="2026-10-17T04:45:43.000Z",
                         period_end="2026-11-17T04:45:43.000Z"),
        urllib.error.URLError("temporary")])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW - timedelta(days=2))  # 期間内: キャッシュに載る
    usage = commandcode.fetch(NOW)              # 期間の終了後: 使わない
    assert [w.key for w in usage.windows] == ["5h", "weekly"]
    assert usage.name == "Command Code"


def test_period_with_unreadable_end_is_not_reused(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[
        {"success": True, "data": {"status": "active", "planId": "individual-goat",
                                   "currentPeriodEnd": "not-a-date"}},
        urllib.error.URLError("temporary")])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    usage = commandcode.fetch(NOW)
    assert [w.key for w in usage.windows] == ["5h", "weekly"]


def test_auth_failure_drops_the_remembered_subscription(monkeypatch, tmp_path):
    """401/403 では前回値を使わず、その後の一時的な失敗でも復活させない。"""
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[
        _subscription_ok(),
        _http_error(401),
        urllib.error.URLError("temporary"),
    ])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)  # 正常: キャッシュに載る
    with pytest.raises(CredentialError):
        commandcode.fetch(NOW + timedelta(minutes=1))  # 認証切れ: キャッシュも捨てる
    usage = commandcode.fetch(NOW + timedelta(minutes=2))
    assert [w.key for w in usage.windows] == ["5h", "weekly"]
    assert usage.name == "Command Code"


def test_subscription_failure_marked_unsuccessful_uses_fallback(monkeypatch, tmp_path):
    """success=false の応答は一時的な失敗として前回の購読で補う。"""
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[
        _subscription_ok(), {"success": False, "data": None}])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    usage = commandcode.fetch(NOW + timedelta(minutes=1))
    assert {w.key: w for w in usage.windows}["30d"].used_percent == pytest.approx(20.0)


def test_subscription_without_plan_clears_the_cache(monkeypatch, tmp_path):
    """「購読なし」という正常な応答が来たら、古い月間枠を出し続けない。"""
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(subscriptions=[
        _subscription_ok(),
        {"success": True, "data": None},
        urllib.error.URLError("temporary"),
    ])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    commandcode.fetch(NOW + timedelta(minutes=1))   # 解約 (data なし)
    usage = commandcode.fetch(NOW + timedelta(minutes=2))
    assert [w.key for w in usage.windows] == ["5h", "weekly"]


def test_cached_subscription_is_not_shared_with_another_key(monkeypatch, tmp_path):
    """API キー (アカウント) が変わったら前回の購読を使わない。"""
    api = _SequenceApi(subscriptions=[_subscription_ok(), urllib.error.URLError("temporary")])
    monkeypatch.setattr(commandcode, "http_get_json", api)

    _auth_file(monkeypatch, tmp_path, {"apiKey": "first"})
    commandcode.fetch(NOW)
    _auth_file(monkeypatch, tmp_path, {"apiKey": "second"})
    usage = commandcode.fetch(NOW)
    assert [w.key for w in usage.windows] == ["5h", "weekly"]


def test_cached_subscription_is_not_shared_with_another_org(monkeypatch, tmp_path):
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    api = _SequenceApi(
        whoami=[{"org": {"id": "org-1"}}, {"org": {"id": "org-2"}}],
        subscriptions=[_subscription_ok(), urllib.error.URLError("temporary")])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    usage = commandcode.fetch(NOW)
    assert [w.key for w in usage.windows] == ["5h", "weekly"]


def test_fallback_subscription_still_needs_monthly_credits(monkeypatch, tmp_path):
    """前回の購読があっても、今回の月間残りが読めなければ月間枠は出さない。"""
    _auth_file(monkeypatch, tmp_path, {"apiKey": "k"})
    broken_credits = {"credits": {}, "windowLimits": CREDITS["windowLimits"]}
    api = _SequenceApi(credits=[CREDITS, broken_credits],
                       subscriptions=[_subscription_ok(), urllib.error.URLError("temporary")])
    monkeypatch.setattr(commandcode, "http_get_json", api)
    commandcode.fetch(NOW)
    usage = commandcode.fetch(NOW + timedelta(minutes=1))
    assert [w.key for w in usage.windows] == ["5h", "weekly"]
