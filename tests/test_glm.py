"""GLM (Z.ai) の quota/limit 応答の解析: TOKENS_LIMIT 以外 (CREDIT_LIMIT /
TIME_LIMIT)、使用率の算出、取得の成否、既存の窓キーが変わらないこと。

API には触れない (http_get_json を差し替える)。
"""

from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas.providers import glm

NOW = datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc)


def _payload(*limits, level="pro"):
    return {"code": 200, "success": True,
            "data": {"level": level, "limits": list(limits)}}


def _limit(kind, unit, number, **extra):
    entry = {"type": kind, "unit": unit, "number": number}
    entry.update(extra)
    return entry


@pytest.fixture(autouse=True)
def fresh_reset_cache(monkeypatch):
    monkeypatch.setattr(glm, "_RESET_CACHE", {"at": None, "credits": [], "key_id": None})


def _patch_http(monkeypatch, quota, credits=None, calls=None):
    def fake_http(url, headers, timeout=None):
        if calls is not None:
            calls.append(url)
        if url == glm.GLM_USAGE_URL:
            return quota
        assert url == glm.GLM_RESET_CREDITS_URL
        return credits if credits is not None else {"code": 200, "success": True, "data": {}}

    monkeypatch.setattr(glm, "http_get_json", fake_http)
    monkeypatch.setattr(glm, "read_glm_api_key", lambda: "k")


# ------------------------------------------------ TOKENS_LIMIT は従来どおり

def test_tokens_limits_keep_existing_keys_and_labels():
    data = _payload(
        _limit("TOKENS_LIMIT", 3, 5, percentage=21.0, nextResetTime=1792872000000),
        _limit("TOKENS_LIMIT", 1, 7, percentage=8.0),
        _limit("TOKENS_LIMIT", 5, 1, percentage=0.0),
    )
    name, windows = glm.parse_glm(data, NOW)
    assert name == "GLM Pro"
    assert [w.key for w in windows] == ["5h", "weekly", "30d"]
    assert [w.label for w in windows] == ["5時間", "週間", "30日"]
    assert windows[0].used_percent == pytest.approx(21.0)


def test_week_unit_is_recognized():
    """zai.js の unit 6 (週) も 7 日枠として読む。"""
    _, windows = glm.parse_glm(_payload(_limit("TOKENS_LIMIT", 6, 1, percentage=12.0)), NOW)
    assert [(w.key, w.length) for w in windows] == [("weekly", timedelta(days=7))]


# ------------------------------------------------------------ CREDIT_LIMIT

def test_credit_limit_is_a_coding_plan_window():
    """CodexBar の zai.js の実フィクスチャ (usage/currentValue/remaining)。"""
    data = _payload(
        _limit("CREDIT_LIMIT", 3, 5, usage=2000, currentValue=100, remaining=1900,
               percentage=5, nextResetTime=1786073946574),
        _limit("CREDIT_LIMIT", 6, 1, usage=10000, currentValue=1000, remaining=9000,
               percentage=10),
    )
    _, windows = glm.parse_glm(data, NOW)
    by_key = {w.key: w for w in windows}
    assert set(by_key) == {"5h", "weekly"}
    # 数から出す: (2000 - 1900) と currentValue の大きいほう = 100 / 2000 = 5%
    assert by_key["5h"].used_percent == pytest.approx(5.0)
    assert by_key["weekly"].used_percent == pytest.approx(10.0)
    assert by_key["5h"].resets_at == datetime(2026, 8, 7, 3, 39, 6, 574000, tzinfo=timezone.utc)


def test_credit_limit_without_percentage_uses_counts():
    data = _payload(_limit("CREDIT_LIMIT", 3, 5, usage=1000, remaining=250))
    _, windows = glm.parse_glm(data, NOW)
    assert [w.used_percent for w in windows] == [pytest.approx(75.0)]


def test_credit_limit_counts_clamp_to_0_100():
    data = _payload(
        _limit("CREDIT_LIMIT", 3, 5, usage=1000, remaining=1500),   # 残りが上限超え
        _limit("CREDIT_LIMIT", 1, 1, usage=1000, currentValue=1200),  # 上限超え
    )
    _, windows = glm.parse_glm(data, NOW)
    assert [w.used_percent for w in windows] == [0.0, 100.0]


def test_present_percentage_used_when_counts_missing():
    data = _payload(_limit("TOKENS_LIMIT", 3, 5, percentage=42))
    _, windows = glm.parse_glm(data, NOW)
    assert windows[0].used_percent == pytest.approx(42.0)


def test_unreadable_percentage_is_dropped_not_zero():
    """percentage も個数も無い limit は 0% と偽らずに捨てる。"""
    data = _payload(
        _limit("TOKENS_LIMIT", 3, 5),                        # 使用率なし
        _limit("TOKENS_LIMIT", 1, 7, percentage="x"),         # 文字列
        _limit("TOKENS_LIMIT", 5, 1, percentage=True),        # bool
        _limit("TOKENS_LIMIT", 2, 1, percentage=10.0),        # 未知 unit
        _limit("TOKENS_LIMIT", 3, 0, percentage=10.0),        # number 0
        _limit("TOKENS_LIMIT", 3, 5, percentage=7.0),         # これだけ読める
    )
    _, windows = glm.parse_glm(data, NOW)
    assert len(windows) == 1
    assert windows[0].used_percent == pytest.approx(7.0)


def test_future_unknown_limit_types_are_skipped():
    data = _payload(
        {"type": "FUTURE_POINTS_POOL", "pointsRemaining": 800},
        {"type": "FUTURE_LIMIT", "unit": 3, "number": 5, "percentage": 40},
        _limit("TOKENS_LIMIT", 3, 5, percentage=25.0),
    )
    _, windows = glm.parse_glm(data, NOW)
    assert [w.used_percent for w in windows] == [pytest.approx(25.0)]


def test_same_length_limits_keep_higher_usage():
    data = _payload(
        _limit("TOKENS_LIMIT", 3, 5, percentage=20.0),
        _limit("CREDIT_LIMIT", 3, 5, percentage=60.0),
        _limit("CREDIT_LIMIT", 3, 5, percentage=10.0),
    )
    _, windows = glm.parse_glm(data, NOW)
    assert len(windows) == 1
    assert windows[0].used_percent == pytest.approx(60.0)


# -------------------------------------------------------------- TIME_LIMIT

def test_time_limit_parses_as_mcp_window():
    win = glm.parse_glm_mcp(_payload(_limit("TIME_LIMIT", 5, 1, percentage=25.0)))
    assert win is not None
    assert win.key == "mcp_30d"
    assert win.label == "MCP 30日"
    assert win.used_percent == pytest.approx(25.0)
    assert win.length == timedelta(days=30)


def test_time_limit_without_number_marker_uses_unit():
    win = glm.parse_glm_mcp(_payload(_limit("TIME_LIMIT", 3, 1, percentage=50.0)))
    assert win is not None and win.key == "mcp_1h"


def test_time_limit_missing():
    assert glm.parse_glm_mcp(_payload(_limit("TOKENS_LIMIT", 3, 5, percentage=1.0))) is None
    assert glm.parse_glm_mcp(_payload(_limit("TIME_LIMIT", 3, 1))) is None


def test_time_limit_is_not_in_parse_glm_windows():
    """MCP は parse_glm の窓に出さない (既存の窓キー・並びを変えない)。"""
    data = _payload(
        _limit("TOKENS_LIMIT", 3, 5, percentage=21.0),
        _limit("TIME_LIMIT", 5, 1, percentage=50.0),
    )
    _, windows = glm.parse_glm(data, NOW)
    assert [w.key for w in windows] == ["5h"]


def test_fetch_attaches_mcp_as_breakdown_of_longest_window(monkeypatch):
    quota = _payload(
        _limit("TOKENS_LIMIT", 3, 5, percentage=21.0),
        _limit("TOKENS_LIMIT", 5, 1, percentage=4.0),
        _limit("TIME_LIMIT", 5, 1, percentage=50.0),
    )
    _patch_http(monkeypatch, quota)
    usage = glm.fetch(NOW)
    by_key = {w.key: w for w in usage.windows}
    assert set(by_key) == {"5h", "30d", "mcp_30d"}
    assert by_key["5h"].part_of is None
    assert by_key["30d"].part_of is None
    assert by_key["mcp_30d"].part_of == "30d"      # いちばん長い窓の内訳


def test_fetch_mcp_alone_is_an_independent_window(monkeypatch):
    """Coding Plan の窓が無く MCP だけ読めるときは、MCP を独立した窓にする。"""
    _patch_http(monkeypatch, _payload(_limit("TIME_LIMIT", 5, 1, percentage=50.0)))
    usage = glm.fetch(NOW)
    assert usage.error is None
    assert [(w.key, w.part_of) for w in usage.windows] == [("mcp_30d", None)]


def test_fetch_mcp_stays_beside_a_shorter_plan_window(monkeypatch):
    quota = _payload(
        _limit("TOKENS_LIMIT", 3, 1, percentage=4.0),   # 1 時間の Coding Plan 窓
        _limit("TIME_LIMIT", 5, 1, percentage=50.0),   # MCP は 30 日
    )
    _patch_http(monkeypatch, quota)
    by_key = {w.key: w for w in glm.fetch(NOW).windows}
    assert set(by_key) == {"1h", "mcp_30d"}
    assert by_key["mcp_30d"].part_of == "1h"


# ----------------------------------------------------------- fetch の成否

def test_fetch_credit_only_is_success(monkeypatch):
    """TOKENS_LIMIT が 0 件でも CREDIT_LIMIT が読めれば成功。"""
    quota = _payload(_limit("CREDIT_LIMIT", 3, 5, usage=2000, remaining=1900))
    _patch_http(monkeypatch, quota)
    usage = glm.fetch(NOW)
    assert usage.error is None
    assert [w.key for w in usage.windows] == ["5h"]


def test_fetch_nothing_readable_is_error(monkeypatch):
    _patch_http(monkeypatch, _payload(_limit("TOKENS_LIMIT", 3, 5)))
    usage = glm.fetch(NOW)
    assert usage.windows == []
    assert usage.error == "利用枠の情報を取得できない"


def test_fetch_balance_only_is_success(monkeypatch):
    """CREDIT_LIMIT で残高だけ読める (unit 未知で窓は作れない) 応答は失敗にしない。"""
    quota = _payload(
        _limit("CREDIT_LIMIT", 2, 1, usage=2000, remaining=1900),  # unit 2 = 未知
    )
    _patch_http(monkeypatch, quota)
    usage = glm.fetch(NOW)
    assert usage.error is None
    assert usage.windows == []
    assert [b.text for b in usage.balances] == ["1900 / 2000"]


def test_fetch_empty_limits_without_balance_or_credits_is_error(monkeypatch):
    """窓も残高も Reset Card も無いときだけ従来どおりエラー。"""
    _patch_http(monkeypatch, _payload())
    usage = glm.fetch(NOW)
    assert usage.error == "利用枠の情報を取得できない"
    assert usage.balances == []
    assert usage.reset_credits == []


def test_fetch_empty_limits_with_reset_credits_is_success(monkeypatch):
    """Reset Card だけ読める応答も成功として残す (エラーカードにしない)。"""
    credits = {"code": 200, "success": True,
               "data": {"fiveHourResets": [{"expireTime": "2026-12-22 23:59:59"}]}}
    _patch_http(monkeypatch, _payload(), credits)
    usage = glm.fetch(NOW)
    assert usage.windows == []
    assert usage.error is None
    assert len(usage.reset_credits) == 1        # リセット権は従来どおり付く


def test_fetch_success_keeps_reset_credits(monkeypatch):
    credits = {"code": 200, "success": True,
               "data": {"weekResets": [{"expireTime": "2026-12-22 23:59:59"}]}}
    _patch_http(monkeypatch, _payload(_limit("TOKENS_LIMIT", 3, 5, percentage=1.0)), credits)
    usage = glm.fetch(NOW)
    assert usage.error is None
    assert [c.title for c in usage.reset_credits] == ["週間枠リセット"]


# ---------------------------------------------------------------- 残高

def test_credit_balance_from_credit_limit():
    data = _payload(
        _limit("CREDIT_LIMIT", 3, 5, usage=2000, currentValue=100, remaining=1900),
        _limit("CREDIT_LIMIT", 6, 1, usage=10000, currentValue=1000, remaining=9000),
    )
    balance = glm.parse_glm_credit_balance(data)
    assert balance is not None
    assert balance.text == "9000 / 10000"      # 最後の CREDIT_LIMIT の残り / 上限
    assert balance.label == "残高"


def test_credit_balance_missing_or_incomplete():
    assert glm.parse_glm_credit_balance(_payload()) is None
    assert glm.parse_glm_credit_balance(
        _payload(_limit("TOKENS_LIMIT", 3, 5, percentage=1.0))) is None
    # usage はあるが remaining が無い → 0 と偽らずに出さない
    assert glm.parse_glm_credit_balance(
        _payload(_limit("CREDIT_LIMIT", 3, 5, usage=2000, percentage=5.0))) is None


def test_fetch_attaches_balance(monkeypatch):
    quota = _payload(_limit("CREDIT_LIMIT", 3, 5, usage=2000, remaining=1900))
    _patch_http(monkeypatch, quota)
    usage = glm.fetch(NOW)
    assert [b.text for b in usage.balances] == ["1900 / 2000"]


def test_fetch_without_credit_limit_has_no_balance(monkeypatch):
    _patch_http(monkeypatch, _payload(_limit("TOKENS_LIMIT", 3, 5, percentage=1.0)))
    assert glm.fetch(NOW).balances == []


# ------------------------------------------------------- 壊れた応答

@pytest.mark.parametrize("data", [
    {},
    {"data": None},
    {"data": {"limits": None}},
    {"data": {"limits": [None, "x", 3]}},
    {"data": {"limits": [{"type": None, "unit": 3, "number": 5, "percentage": 1}]}},
])
def test_junk_responses_do_not_raise(data):
    name, windows = glm.parse_glm(data, NOW)
    assert name == "GLM"
    assert windows == []


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf"), "1e999"])
def test_non_finite_percentage_is_a_broken_response(value):
    """数値として読めるが非有限の percentage は応答の破損として ValueError。"""
    data = _payload(_limit("TOKENS_LIMIT", 3, 5, percentage=value))
    with pytest.raises(ValueError):
        glm.parse_glm(data, NOW)


def test_non_numeric_percentage_string_is_dropped():
    _, windows = glm.parse_glm(_payload(_limit("TOKENS_LIMIT", 3, 5, percentage="abc")), NOW)
    assert windows == []


def test_parse_glm_ignores_explicit_type_only():
    """type が無い limit は読まない (zai.js も unsupported 扱い)。"""
    _, windows = glm.parse_glm(
        _payload({"unit": 3, "number": 5, "percentage": 25}), NOW)
    assert windows == []


@pytest.mark.parametrize("failure", [{"success": False}, {"code": 500}])
def test_fetch_failed_quota_is_error_even_with_reset_credits(monkeypatch, failure):
    quota = _payload(_limit("TOKENS_LIMIT", 3, 5, percentage=30))
    quota.update(failure)
    credits = {"data": {"fiveHourResets": [{"expireTime": "2026-12-22 23:59:59"}]}}
    calls = []
    _patch_http(monkeypatch, quota, credits, calls)
    usage = glm.fetch(NOW)
    assert usage.error is not None
    assert usage.windows == []
    assert calls == [glm.GLM_USAGE_URL]


def test_fetch_legacy_quota_without_status_fields(monkeypatch):
    quota = {"data": {"limits": [_limit("TOKENS_LIMIT", 3, 5, percentage=30)]}}
    _patch_http(monkeypatch, quota)
    assert glm.fetch(NOW).error is None


@pytest.mark.parametrize("raw", [0, -1, True, "bad", 10**400])
def test_invalid_reset_does_not_roll_over_usage(raw):
    _, windows = glm.parse_glm(_payload(
        _limit("TOKENS_LIMIT", 3, 5, percentage=90, nextResetTime=raw)), NOW)
    assert windows[0].resets_at is None
    assert windows[0].rolled_over(NOW).used_percent == 90


@pytest.mark.parametrize("offset,valid", [
    (timedelta(hours=5, minutes=1), True),
    (timedelta(hours=5, minutes=1, milliseconds=1), False),
    (timedelta(minutes=-1), True),
])
def test_five_hour_reset_range_and_rollover(offset, valid):
    reset = NOW + offset
    _, windows = glm.parse_glm(_payload(_limit(
        "TOKENS_LIMIT", 3, 5, percentage=90,
        nextResetTime=int(reset.timestamp() * 1000))), NOW)
    window = windows[0]
    assert window.resets_at == (reset if valid else None)
    assert window.rolled_over(NOW).used_percent == (0 if offset < timedelta() else 90)


def test_longer_window_future_reset_is_preserved():
    reset = NOW + timedelta(days=6)
    _, windows = glm.parse_glm(_payload(_limit(
        "TOKENS_LIMIT", 6, 1, percentage=90,
        nextResetTime=int(reset.timestamp() * 1000))), NOW)
    assert windows[0].resets_at == reset
