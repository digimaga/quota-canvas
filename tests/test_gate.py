"""gate.py のテスト: 旧 ~/.claude/bin/quota-gate の主要な挙動の移植。

- 各ペース status → verdict の対応、floor、最悪窓、内訳 (part_of) 除外
- stale / missing / error は unknown (fail-open)
- burn の昇格と期限切れ、リセット権表示、line / check / stale の文字列 (ja)
- [routing] 設定の読み込み・検証・保存
- status.json の "windows" / "routing" の書き出し
"""

from __future__ import annotations

import json
import re
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import gate, i18n
from quotacanvas.config import ConfigError, config_from_dict, config_to_dict, format_toml, load_config
from quotacanvas.gate import (
    RoutingResult,
    WorkerResult,
    evaluate,
    format_line,
    format_stale_line,
    parse_dt,
    pct_str,
)

NOW = datetime(2026, 10, 26, 8, 39, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _restore_language():
    """set_language したテストが言語を globals に残さないように戻す。"""
    prev = i18n.current_language()
    yield
    i18n.set_language(prev)


def cfg(**kw):
    from quotacanvas.config import Routing

    return Routing(**kw)


def win(wid, provider, status, remaining, *, resets=NOW + timedelta(days=3),
        exhausts=None, fetched=NOW, stale_error=None, part_of=None, key=None):
    entry = {
        "id": wid,
        "provider": provider,
        "key": key or wid.split(":", 1)[1],
        "part_of": part_of,
        "used": round(100.0 - remaining, 1),
        "remaining": remaining,
        "status": status,
        "resets_at": resets.isoformat(timespec="seconds") if resets else None,
    }
    if exhausts is not None:
        entry["exhausts_at"] = exhausts.isoformat(timespec="seconds")
    if fetched is not None:
        entry["fetched_at"] = fetched.isoformat(timespec="seconds")
    if stale_error is not None:
        entry["stale_error"] = stale_error
    return entry


def status(*windows, errors=None, credits=None, balances=None, updated=NOW):
    data = {"updated_at": updated.isoformat(timespec="seconds"), "windows": list(windows)}
    if errors is not None:
        data["errors"] = errors
    if credits is not None:
        data["reset_credits"] = credits
    if balances is not None:
        data["balances"] = balances
    return data


def balance(provider="codex", amount=59115, currency="credits", stale_error=None):
    return [{"provider": provider, "name": provider, "currency": currency,
             "amount": amount, "stale_error": stale_error}]


# --- 各 status → verdict (quota-gate の判定表) --------------------------------


def test_pace_status_to_verdict():
    cases = {
        "exhausted": "stop", "over": "reserve", "tight": "go", "on_track": "go",
        "unknown": "go", "spare": "boost", "fresh": "boost",
    }
    for pace, verdict in cases.items():
        result = evaluate(status(win("glm:5h", "glm", pace, 50.0)), cfg(), {}, NOW)
        assert result.workers[0].verdict == verdict, pace


def test_reason_matches_pace_status():
    result = evaluate(status(win("glm:5h", "glm", "over", 50.0)), cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("reserve", "over")
    result = evaluate(status(win("glm:5h", "glm", "spare", 50.0)), cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("boost", "spare")
    # 壊れた status は unknown 扱いで go
    result = evaluate(status(win("glm:5h", "glm", "weird", 50.0)), cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("go", "unknown")


# --- floor (残り floor_percent 未満は stop) -------------------------------------


def test_below_floor_stops_when_reset_is_far_away():
    # ペースは余裕ありでも残り 4.9% なら stop
    result = evaluate(status(win("glm:5h", "glm", "spare", 4.9)), cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "below_floor")


@pytest.mark.parametrize("hours,pace,expected", [
    (72, "spare", ("stop", "below_floor")),
    (10, "spare", ("boost", "spare")),
    (10, "on_track", ("go", "on_track")),
    (10, "over", ("reserve", "over")),
    (24, "spare", ("stop", "below_floor")),
    (24 - 1 / 3600, "spare", ("boost", "spare")),
])
def test_floor_depends_on_time_until_reset(hours, pace, expected):
    entry = win("glm:weekly", "glm", pace, 4, resets=NOW + timedelta(hours=hours))
    entry["length"] = 7 * 24 * 3600
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == expected


def test_daily_window_used_100_is_stop():
    # 1 日窓 (length=86400) を使い切ったら stop (短窓の余裕扱いにしない)
    entry = win("devin:1d", "devin", "spare", 0, resets=NOW + timedelta(days=3))
    entry["length"] = 86400
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("stop", "below_floor")


@pytest.mark.parametrize("reset", [None, "broken"])
def test_floor_applies_when_reset_missing_or_invalid(reset):
    entry = win("glm:weekly", "glm", "spare", 4)
    entry["resets_at"] = reset
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("stop", "below_floor")


@pytest.mark.parametrize("hours", [4, 1 / 60])
def test_zero_floor_hours_always_applies_floor(hours):
    entry = win("glm:5h", "glm", "spare", 4, resets=NOW + timedelta(hours=hours))
    entry["length"] = 5 * 3600
    worker = evaluate(status(entry), cfg(floor_hours=0), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("stop", "below_floor")


def test_custom_floor_hours_changes_boundary():
    entry = win("glm:weekly", "glm", "spare", 4, resets=NOW + timedelta(hours=4))
    entry["length"] = 7 * 24 * 3600
    assert evaluate(status(entry), cfg(floor_hours=4), {}, NOW).workers[0].verdict == "stop"
    assert evaluate(status(entry), cfg(floor_hours=4.5), {}, NOW).workers[0].verdict == "boost"


def test_short_window_below_floor_still_uses_hysteresis():
    reset = NOW + timedelta(minutes=20)
    entry = short_window(30, reset=reset)
    entry["remaining"] = 4
    first = evaluate(status(entry), cfg(), {}, NOW)
    assert (first.workers[0].verdict, first.workers[0].reason) == ("reserve", "over")
    entry = short_window(25, reset=reset)
    entry["remaining"] = 4
    retained = evaluate(status(entry), cfg(), {}, NOW, previous=first.to_dict())
    assert retained.workers[0].verdict == "reserve"
    entry = short_window(7, reset=reset)
    entry["remaining"] = 4
    near = evaluate(status(entry), cfg(), {}, NOW, previous=retained.to_dict())
    assert (near.workers[0].verdict, near.workers[0].reason) == ("go", "over_near_reset")
    entry["status"] = "exhausted"
    entry["remaining"] = 0
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "stop"


@pytest.mark.parametrize("minutes,length,margin,expected", [
    (120, 5, None, ("stop", "below_floor")),
    (30, 5, None, ("stop", "below_floor")),
    (20, 5, None, ("boost", "spare")),
    (6, 1, None, ("stop", "below_floor")),
    (5, 1, None, ("boost", "spare")),
    (10, 5, 10, ("stop", "below_floor")),
    (9, 5, 10, ("boost", "spare")),
    (20, 5, 45, ("boost", "spare")),
])
def test_short_window_floor_uses_margin(minutes, length, margin, expected):
    entry = win("glm:5h", "glm", "spare", 4, resets=NOW + timedelta(minutes=minutes))
    entry["length"] = length * 3600
    worker = evaluate(status(entry), cfg(short_over_margin_minutes=margin), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == expected


def test_floor_missing_length_uses_floor_hours():
    entry = win("glm:5h", "glm", "spare", 4, resets=NOW + timedelta(hours=2))
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "boost"
    assert evaluate(status(entry), cfg(floor_hours=2), {}, NOW).workers[0].verdict == "stop"


@pytest.mark.parametrize("length,expected", [(24 * 3600 - 1, "stop"), (24 * 3600, "boost")])
def test_floor_selects_margin_by_window_length(length, expected):
    entry = win("glm:window", "glm", "spare", 4, resets=NOW + timedelta(hours=3))
    entry["length"] = length
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == expected


@pytest.mark.parametrize("reset", [None, "broken"])
def test_short_window_floor_applies_if_reset_unknown(reset):
    entry = short_window(7)
    entry["remaining"] = 4
    entry["resets_at"] = reset
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("stop", "below_floor")


def test_floor_boundary_is_not_below():
    # ちょうど 5% は stop ではない (未満のみ)
    result = evaluate(status(win("glm:5h", "glm", "spare", 5.0)), cfg(), {}, NOW)
    assert result.workers[0].verdict == "boost"
    result = evaluate(status(win("glm:5h", "glm", "spare", 4.0)), cfg(floor_percent=4.0), {}, NOW)
    assert result.workers[0].verdict == "boost"


def test_exhausted_reason_is_exhausted():
    result = evaluate(status(win("glm:5h", "glm", "exhausted", 0.0)), cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


# --- 複数窓: 一番悪い窓で判定・表示 ----------------------------------------------


def test_worst_window_wins():
    data = status(
        win("glm:5h", "glm", "spare", 60.0, resets=NOW + timedelta(hours=2)),
        win("glm:weekly", "glm", "over", 85.0, exhausts=NOW + timedelta(days=2)),
    )
    result = evaluate(data, cfg(workers={"glm": ["glm:5h", "glm:weekly"]}), {}, NOW)
    w = result.workers[0]
    assert w.verdict == "reserve"
    assert w.remaining == 85.0
    assert w.windows == ["glm:5h", "glm:weekly"]


def test_worst_window_tiebreaks_on_remaining():
    # 同じ verdict なら残量が少ない方 (残 30% < 残 50%)
    data = status(
        win("glm:5h", "glm", "spare", 50.0),
        win("glm:weekly", "glm", "spare", 30.0),
    )
    result = evaluate(data, cfg(workers={"glm": ["glm:5h", "glm:weekly"]}), {}, NOW)
    assert result.workers[0].remaining == 30.0


def test_stop_outranks_reserve_in_worst_pick():
    data = status(
        win("glm:5h", "glm", "over", 80.0),
        win("glm:weekly", "glm", "exhausted", 95.0),
    )
    result = evaluate(data, cfg(workers={"glm": ["glm:5h", "glm:weekly"]}), {}, NOW)
    assert result.workers[0].verdict == "stop"


# --- OpenCode Go は 30 日枠を base quota にする -----------------------------------


def opencode_win(wid, pace, remaining, *, resets_h, length_h, exhausts=None, provider="opencode"):
    entry = win(wid, provider, pace, remaining, resets=NOW + timedelta(hours=resets_h),
                exhausts=exhausts)
    entry["length"] = int(length_h * 3600)
    return entry


OPENCODE_30D = dict(resets_h=6 * 24, length_h=30 * 24)


@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_weekly_over_does_not_reserve_when_30d_is_spare(provider):
    # 週間枠が pace over でも、30 日枠 (base quota) に余裕があれば reserve にしない
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}:5h", "spare", 70.0, resets_h=2, length_h=5),
        window(f"{provider}:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
               exhausts=NOW + timedelta(days=1)),
        window(f"{provider}:30d", "spare", 62.0, **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={provider: [f"{provider}:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")  # 30 日枠の既存 _judge の結果
    assert w.remaining == 62.0
    assert w.windows == [f"{provider}:5h", f"{provider}:weekly", f"{provider}:30d"]
    # 余りも 30 日枠基準 (週間の負の余りに引っ張られない)
    assert (w.slack, w.slack_window) == (42, 30 * 24 * 3600)
    # 状態保持は全窓で続ける (代表でない週間の reserve hold も作る)
    assert f"{provider}:weekly" in result.holds
    assert f"{provider}:30d" in result.spare_holds


def test_opencode_burst_on_weekly_alone_does_not_reserve():
    # burst (直近の勢いで尽きる) だけでは 30 日枠を上書きしない
    data = status(
        opencode_win("opencode:weekly", "spare", 50.0, resets_h=3 * 24, length_h=7 * 24,
                     exhausts=None),
        opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D),
    )
    data["windows"][0]["burst_exhausts_at"] = \
        (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    result = evaluate(data, cfg(workers={"opencode": ["opencode:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert w.remaining == 62.0


@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_exhausted_short_window_stops(provider):
    # 短期窓が使い切ったら stop (30 日枠に余裕があっても)
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}:5h", "exhausted", 0.0, resets_h=2, length_h=5),
        window(f"{provider}:weekly", "spare", 40.0, resets_h=2 * 24, length_h=7 * 24),
        window(f"{provider}:30d", "spare", 62.0, **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={provider: [f"{provider}:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("stop", "exhausted")
    assert w.remaining == 0.0
    # 代表が短期窓になったので余りもその窓のもの
    assert (w.slack, w.slack_window) == (-40, 5 * 3600)

@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_short_below_floor_overrides_30d(provider):
    # 短期窓の下限割れ (リセットが floor_hours 以上先) も stop で上書きする
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}:weekly", "spare", 4.0, resets_h=2 * 24, length_h=7 * 24),
        window(f"{provider}:30d", "spare", 62.0, **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={provider: [f"{provider}:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("stop", "below_floor")
    assert w.remaining == 4.0
    assert w.slack_window == 7 * 24 * 3600

@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_without_30d_keeps_worst_of(provider):
    # 30 日枠が無ければ従来どおり worst-of (weekly の over が reserve になる)
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}:5h", "spare", 70.0, resets_h=2, length_h=5),
        window(f"{provider}:weekly", "over", 85.0, resets_h=2 * 24, length_h=7 * 24,
               exhausts=NOW + timedelta(days=1)),
    )
    result = evaluate(data, cfg(workers={provider: [f"{provider}:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("reserve", "over")
    assert w.remaining == 85.0


def test_opencode_30d_only_keeps_worst_of():
    # 30 日枠だけの明示指定は従来どおり (短期窓が無いので base 判定は出ない)
    data = status(
        opencode_win("opencode:weekly", "over", 85.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1)),
        opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={"opencode": ["opencode:30d"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert w.remaining == 62.0 and w.windows == ["opencode:30d"]


def test_opencode_base_does_not_hide_other_provider_stop():
    # 混合ワーカーでは、OpenCode の base 判定が他 provider の stop を隠さない
    claude = win("claude:5h", "claude", "exhausted", 0.0)
    claude["length"] = 5 * 3600
    data = status(
        opencode_win("opencode:5h", "spare", 70.0, resets_h=2, length_h=5),
        opencode_win("opencode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1)),
        opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D),
        claude,
    )
    result = evaluate(data, cfg(workers={"mixed": ["opencode:*", "claude:5h"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("stop", "exhausted")
    assert w.remaining == 0.0


def test_opencode_base_does_not_hide_named_free_window_stop():
    # 名指しした判定専用窓 opencode:free は従来どおり stop を効かせる
    free = opencode_win("opencode:free", "exhausted", 0.0, resets_h=2, length_h=5)
    data = status(
        opencode_win("opencode:5h", "spare", 70.0, resets_h=2, length_h=5),
        opencode_win("opencode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1)),
        opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D),
        free,
    )
    result = evaluate(data, cfg(workers={"opencode": ["opencode:*", "opencode:free"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("stop", "exhausted")
    assert w.remaining == 0.0
    # 判定専用窓が代表でも、その合成された長さは使わず、比較に残った 30 日枠の余りを出す
    assert (w.slack, w.slack_window) == (42, 30 * 24 * 3600)


@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_extra_account_uses_its_own_30d_base(provider):
    # 追加アカウントでも、同じアカウントの 30 日枠を base にする
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}@work:5h", "spare", 70.0, resets_h=2, length_h=5,
               provider=f"{provider}@work"),
        window(f"{provider}@work:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
               exhausts=NOW + timedelta(days=1), provider=f"{provider}@work"),
        window(f"{provider}@work:30d", "spare", 62.0, provider=f"{provider}@work", **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={f"{provider}-work": [f"{provider}@work:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert w.remaining == 62.0
    assert (w.slack, w.slack_window) == (42, 30 * 24 * 3600)


def test_opencode_base_applies_to_monitor_only_worker_display():
    # 監視のみでも表示する代表窓・余りは通常の routing 判定とそろえる
    data = status(
        opencode_win("opencode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1)),
        opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={"opencode": ["opencode:*"]}), {}, NOW,
                      off={"opencode"})
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("stop", "disabled")
    assert w.remaining == 62.0
    assert w.status == "spare"
    assert (w.slack, w.slack_window) == (42, 30 * 24 * 3600)


@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_base_applies_to_default_worker(provider):
    # [routing.workers] を書かない既定ワーカーでも同じ例外を適用する
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
               exhausts=NOW + timedelta(days=1)),
        window(f"{provider}:30d", "spare", 62.0, **OPENCODE_30D),
    )
    result = evaluate(data, cfg(), {}, NOW)
    w = next(worker for worker in result.workers if worker.name == provider)
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert w.remaining == 62.0


@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_base_does_not_hide_other_provider_reserve(provider):
    # 混合ワーカーでは、base 判定が他 provider の reserve も隠さない
    window = partial(opencode_win, provider=provider)
    claude = win("claude:weekly", "claude", "over", 85.0,
                 resets=NOW + timedelta(days=2), exhausts=NOW + timedelta(days=1))
    claude["length"] = 7 * 24 * 3600
    data = status(
        window(f"{provider}:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
               exhausts=NOW + timedelta(days=1)),
        window(f"{provider}:30d", "spare", 62.0, **OPENCODE_30D),
        claude,
    )
    result = evaluate(data, cfg(workers={"mixed": [f"{provider}:*", "claude:weekly"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("reserve", "over")
    assert w.remaining == 85.0


@pytest.mark.parametrize("provider", ["opencode", "commandcode"])
def test_monthly_accounts_are_not_combined_for_base_exception(provider):
    # 既定アカウントの 30 日枠を、追加アカウントの短期窓の base に使わない
    window = partial(opencode_win, provider=provider)
    data = status(
        window(f"{provider}:5h", "spare", 70.0, resets_h=2, length_h=5),
        window(f"{provider}:30d", "spare", 62.0, **OPENCODE_30D),
        window(f"{provider}@work:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
               exhausts=NOW + timedelta(days=1), provider=f"{provider}@work"),
    )
    result = evaluate(data, cfg(workers={provider: [f"{provider}:*", f"{provider}@work:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("reserve", "over")
    assert w.remaining == 10.0


def test_opencode_base_slack_missing_is_not_filled_from_short_window():
    # 代表の 30 日枠で余りを計算できないときは、短期窓の余りを代わりに出さない
    base = opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D)
    del base["remaining"]
    data = status(
        opencode_win("opencode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1)),
        base,
    )
    result = evaluate(data, cfg(workers={"opencode": ["opencode:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert (w.slack, w.slack_window) == (None, None)
    assert "余り" not in format_line(result, NOW, "ja")


# --- Command Code Go も同じ base quota の例外に従う ------------------------------
# 5 時間・週間はドル建てクレジットの消費速度上限、30 日はプランの月間クレジットの
# プール (base quota)。アカウントごとに判定する点も OpenCode と同じ。


COMMANDCODE_30D = OPENCODE_30D


def commandcode_win(wid, pace, remaining, *, resets_h, length_h, exhausts=None,
                    provider="commandcode"):
    return opencode_win(wid, pace, remaining, resets_h=resets_h, length_h=length_h,
                        exhausts=exhausts, provider=provider)


def test_any_provider_with_30d_window_uses_it_as_base_quota():
    """固定リストに無い provider でも、30 日リセットの窓があれば base quota にする。"""
    data = status(
        opencode_win("newsvc:5h", "spare", 70.0, resets_h=2, length_h=5, provider="newsvc"),
        opencode_win("newsvc:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1), provider="newsvc"),
        opencode_win("newsvc:30d", "spare", 62.0, provider="newsvc", **OPENCODE_30D),
    )
    result = evaluate(data, cfg(workers={"newsvc": ["newsvc:5h", "newsvc:weekly", "newsvc:30d"]}),
                      {}, NOW)
    assert result.workers[0].verdict != "reserve"
    assert result.workers[0].remaining == 62.0


def test_monthly_base_map_rule():
    from quotacanvas.models import monthly_base_map

    day = 86400
    rows = [("a:5h", "a", None, 5 * 3600), ("a:weekly", "a", None, 7 * day),
            ("a:30d", "a", None, 30 * day), ("opencode:free", "opencode", None, 5 * 3600),
            ("opencode:30d", "opencode", None, 30 * day), ("glm:5h", "glm", None, 5 * 3600),
            ("glm:mcp_30d", "glm", "5h", 30 * day), ("b:weekly", "b", None, None)]
    assert monthly_base_map(rows) == {"a:5h": "a:30d", "a:weekly": "a:30d"}
    # 追加アカウントの判定専用窓も別枠として外す
    assert monthly_base_map([("opencode@work:free", "opencode@work", None, 5 * 3600),
                             ("opencode@work:30d", "opencode@work", None, 30 * day)]) == {}


def test_commandcode_base_does_not_hide_other_provider_stop():
    # 混合ワーカーでは、Command Code の base 判定が他 provider の stop を隠さない
    claude = win("claude:5h", "claude", "exhausted", 0.0)
    claude["length"] = 5 * 3600
    data = status(
        commandcode_win("commandcode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                        exhausts=NOW + timedelta(days=1)),
        commandcode_win("commandcode:30d", "spare", 62.0, **COMMANDCODE_30D),
        claude,
    )
    result = evaluate(data, cfg(workers={"mixed": ["commandcode:*", "claude:5h"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("stop", "exhausted")
    assert w.remaining == 0.0


def test_base_quota_applies_independently_to_mixed_opencode_commandcode_worker():
    # OpenCode と Command Code を同じワーカーに混ぜても、provider ごとに base を見る
    data = status(
        opencode_win("opencode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                     exhausts=NOW + timedelta(days=1)),
        opencode_win("opencode:30d", "spare", 62.0, **OPENCODE_30D),
        commandcode_win("commandcode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                        exhausts=NOW + timedelta(days=1)),
        commandcode_win("commandcode:30d", "spare", 62.0, **COMMANDCODE_30D),
    )
    result = evaluate(data, cfg(workers={"mixed": ["opencode:*", "commandcode:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert w.remaining == 62.0


def test_base_quota_ignores_malformed_window_key():
    # 壊れた status.json の key が文字列でなくても、base quota 判定で落とさない
    broken = commandcode_win("commandcode:broken", "spare", 80.0, resets_h=2, length_h=5)
    broken["key"] = ["weekly"]
    data = status(
        commandcode_win("commandcode:weekly", "over", 10.0, resets_h=2 * 24, length_h=7 * 24,
                        exhausts=NOW + timedelta(days=1)),
        commandcode_win("commandcode:30d", "spare", 62.0, **COMMANDCODE_30D),
        broken,
    )
    result = evaluate(data, cfg(workers={"commandcode": ["commandcode:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("boost", "spare")
    assert w.remaining == 62.0


# --- 内訳窓 (part_of) はどの指定でも判定に入れない -------------------------------


def test_breakdown_windows_never_judged():
    data = status(
        win("grok:weekly", "grok", "spare", 70.0),
        win("grok:weekly_build", "grok", "over", 99.0, part_of="weekly"),
    )
    # ワイルドカードでも内訳は入らない
    result = evaluate(data, cfg(workers={"grok": ["grok:*"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.windows) == ("boost", ["grok:weekly"])
    # id を直接書いても内訳は入らない (だけなら missing)
    result = evaluate(data, cfg(workers={"grok": ["grok:weekly_build"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "missing")


def test_breakdown_still_triggers_worker_stale():
    # 内訳窓自体は判定に入れないが、同じ provider のデータが古ければ stale
    data = status(
        win("grok:weekly", "grok", "spare", 70.0),
        win("grok:weekly_build", "grok", "spare", 71.0, part_of="weekly",
            fetched=NOW - timedelta(hours=2)),
    )
    result = evaluate(data, cfg(workers={"grok": ["grok:weekly"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "stale")


# --- ワイルドカード --------------------------------------------------------------


def test_wildcard_prefix():
    data = status(
        win("grok:weekly", "grok", "over", 80.0),
        win("grok:5h", "grok", "spare", 70.0),
    )
    result = evaluate(data, cfg(workers={"grok": ["grok:*"]}), {}, NOW)
    assert result.workers[0].verdict == "reserve"  # over の grok:weekly も入る
    result = evaluate(data, cfg(workers={"grok": ["grok:5*"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].windows) \
        == ("boost", ["grok:5h"])  # grok:5h だけ (grok:weekly は接頭不一致)


def test_cards_used_when_windows_missing():
    # windows を書く前のエンジンの status.json (別の Mac からのコピー) は cards で代用
    data = status(win("glm:5h", "glm", "over", 60.0))
    data["cards"] = data.pop("windows")
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"]}), {}, NOW)
    assert result.workers[0].verdict == "reserve"


# --- stale / missing / error → unknown ------------------------------------------


def test_stale_error_marks_unknown():
    data = status(win("glm:5h", "glm", "spare", 50.0, stale_error="HTTP 429"))
    result = evaluate(data, cfg(), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason, w.stale) == ("unknown", "stale", True)


def test_old_fetched_at_marks_unknown():
    data = status(win("glm:5h", "glm", "spare", 50.0,
                      fetched=NOW - timedelta(minutes=25)))
    result = evaluate(data, cfg(), {}, NOW)  # 既定 stale_minutes=20
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "stale")
    # stale_minutes を広げれば新しい扱い
    result = evaluate(data, cfg(stale_minutes=30), {}, NOW)
    assert result.workers[0].verdict == "boost"


def test_fetched_at_exactly_stale_minutes_is_still_fresh():
    # gate.py の (now - fetched) > stale_minutes: ちょうど stale_minutes 前は
    # まだ新しい扱い (境界を超えたときだけ stale)
    data = status(win("glm:5h", "glm", "spare", 50.0,
                      fetched=NOW - timedelta(minutes=20)))
    result = evaluate(data, cfg(), {}, NOW)  # 既定 stale_minutes=20
    w = result.workers[0]
    assert (w.verdict, w.reason, w.stale) == ("boost", "spare", False)


def test_broken_fetched_at_marks_unknown():
    data = status(win("glm:5h", "glm", "spare", 50.0, fetched=NOW))
    data["windows"][0]["fetched_at"] = "not-a-date"
    result = evaluate(data, cfg(), {}, NOW)
    assert result.workers[0].reason == "stale"


def test_future_fetched_at_beyond_tolerance_is_stale():
    # 時計ずれ・壊れた値: 許容誤差 (2 分) を超える未来は「新しい」と信用しない
    data = status(win("glm:5h", "glm", "spare", 50.0,
                      fetched=NOW + timedelta(minutes=3)))
    result = evaluate(data, cfg(stale_minutes=60), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason, w.stale) == ("unknown", "stale", True)


def test_future_fetched_at_within_tolerance_is_fresh():
    # 1 分程度のずれは許容する
    data = status(win("glm:5h", "glm", "spare", 50.0,
                      fetched=NOW + timedelta(minutes=1)))
    result = evaluate(data, cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("boost", "spare")


def test_huge_stale_minutes_does_not_overflow():
    # timedelta(minutes=巨大値) ではなく秒数の数値比較で判定する
    data = status(win("glm:5h", "glm", "spare", 50.0,
                      fetched=NOW - timedelta(minutes=25)))
    result = evaluate(data, cfg(stale_minutes=10 ** 18), {}, NOW)
    assert result.workers[0].verdict == "boost"


def test_missing_fetched_at_is_trusted_when_file_fresh():
    data = status(win("glm:5h", "glm", "spare", 50.0, fetched=None))
    result = evaluate(data, cfg(), {}, NOW)
    assert result.workers[0].verdict == "boost"


def test_missing_windows_give_unknown_missing():
    result = evaluate(status(), cfg(workers={"glm": ["glm:5h"]}), {}, NOW)
    w = result.workers[0]
    assert (w.verdict, w.reason) == ("unknown", "missing")
    assert w.windows == []


def test_error_provider_gives_unknown_error():
    data = status(win("glm:5h", "glm", "spare", 50.0),
                  errors=[{"provider": "glm", "name": "GLM", "error": "HTTP 401"}])
    result = evaluate(data, cfg(), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "error")


def test_error_provider_propagates_to_windows_of_same_provider():
    # argon は gemini provider のデータ: provider の取得失敗で一緒に unknown
    # (quota-gate と同じ。gemini 単独ワーカーは常に stop になるので grok で確認)
    data = status(win("grok:argon", "grok", "spare", 50.0),
                  errors=[{"provider": "grok", "error": "agy 見つからず"}])
    result = evaluate(data, cfg(workers={"argon": ["grok:argon"]}), {}, NOW)
    assert result.workers[0].reason == "error"


def test_stale_wins_over_error():
    data = status(win("glm:5h", "glm", "spare", 50.0, stale_error="HTTP 429"),
                  errors=[{"provider": "glm", "error": "HTTP 500"}])
    result = evaluate(data, cfg(), {}, NOW)
    assert result.workers[0].reason == "stale"


def test_unknown_status_json_is_fail_open():
    # windows キーが無い古い status.json でも例外を出さない
    result = evaluate({"updated_at": NOW.isoformat()}, cfg(workers={"glm": ["glm:5h"]}), {}, NOW)
    assert result.workers[0].verdict == "unknown"
    result = evaluate(None, cfg(), {}, NOW)
    # status が読めなくても fail-open で返すが、データの無いワーカーは補完しない
    assert result.workers == []


# --- 既定のワーカー (workers 未指定) ---------------------------------------------


def test_default_workers_are_present_providers_with_independent_windows():
    data = status(
        win("claude:weekly", "claude", "spare", 60.0),
        win("claude:5h", "claude", "over", 95.0),
        win("grok:weekly", "grok", "spare", 70.0),
        win("grok:weekly_build", "grok", "spare", 71.0, part_of="weekly"),
        errors=[{"provider": "codex", "error": "HTTP 401"}],
    )
    result = evaluate(data, cfg(), {}, NOW)
    # canonical 順。status に無い provider は既定ワーカーに足さない
    assert [w.name for w in result.workers] == ["claude", "codex", "grok"]
    claude = result.workers[0]
    assert claude.windows == ["claude:weekly", "claude:5h"]  # 内訳を除く独立窓すべて
    assert claude.verdict == "reserve"  # claude:5h が over なので一番悪い方
    assert result.workers[1].reason == "error"  # 窓が無くても errors に出ている provider は出す


def test_default_workers_exclude_routing_only_windows():
    # devin:free / opencode:free は "<provider>:*" が拾わないのと同じ理由で、
    # 既定ワーカーの id 列挙にも入れない (名指ししたときだけ使う)。
    data = status(
        win("devin:1d", "devin", "spare", 60.0),
        win("devin:free", "devin", "over", 0.0),
        win("opencode:5h", "opencode", "spare", 70.0),
        win("opencode:free", "opencode", "over", 0.0),
    )
    workers = gate.default_workers(data)
    assert workers["devin"] == ["devin:1d"]
    assert workers["opencode"] == ["opencode:5h"]
    # 制限中 (free が 100%) でも provider 全体が stop にならない
    result = evaluate(data, cfg(), {}, NOW)
    assert result.worker("devin").windows == ["devin:1d"]
    assert result.worker("opencode").windows == ["opencode:5h"]
    assert result.worker("devin").verdict != "stop"
    assert result.worker("opencode").verdict != "stop"


def test_claude_routines_window_is_display_only():
    # Routines の週枠はカードに出すが、既定ワーカー・"claude:*" には入れない
    # (使い切っても Claude Code は止まらないので stop / reserve の材料にしない)
    data = status(
        win("claude:5h", "claude", "spare", 60.0),
        win("claude:weekly", "claude", "spare", 70.0),
        win("claude:weekly_routines", "claude", "exhausted", 0.0),
    )
    assert gate.default_workers(data)["claude"] == ["claude:5h", "claude:weekly"]
    for routing in (cfg(), cfg(workers={"claude": ["claude:*"]})):
        claude = evaluate(data, routing, {}, NOW).worker("claude")
        assert claude.windows == ["claude:5h", "claude:weekly"]
        assert claude.verdict not in ("stop", "reserve")
    # 名指ししたときだけ、ほかの窓と同じく判定に使う
    named = evaluate(data, cfg(workers={"claude": ["claude:weekly", "claude:weekly_routines"]}),
                     {}, NOW).worker("claude")
    assert named.windows == ["claude:weekly", "claude:weekly_routines"]
    assert named.verdict == "stop"


@pytest.mark.parametrize("model_status, remaining, verdict", [
    ("exhausted", 0.0, "stop"), ("over", 95.0, "reserve"),
])
def test_claude_model_weekly_windows_still_route(model_status, remaining, verdict):
    # Opus / Sonnet / scoped weekly は使い切ると止まるので、既定でも "claude:*" でも判定に残す
    data = status(
        win("claude:weekly", "claude", "spare", 70.0),
        win("claude:weekly_opus", "claude", model_status, remaining),
        win("claude:weekly_routines", "claude", "spare", 90.0),
    )
    assert gate.default_workers(data)["claude"] == ["claude:weekly", "claude:weekly_opus"]
    for routing in (cfg(), cfg(workers={"claude": ["claude:*"]})):
        claude = evaluate(data, routing, {}, NOW).worker("claude")
        assert claude.windows == ["claude:weekly", "claude:weekly_opus"]
        assert claude.verdict == verdict


def test_vanished_window_ignores_unnamed_display_only_sibling():
    # 5h が消えても、名指ししていない表示専用の Routines が残っているだけなら missing にしない
    data = status(win("claude:weekly", "claude", "spare", 70.0),
                  win("claude:weekly_routines", "claude", "spare", 90.0))
    claude = evaluate(data, cfg(workers={"claude": ["claude:5h", "claude:weekly"]}),
                      {}, NOW).worker("claude")
    assert claude.reason != "missing" and claude.windows == ["claude:weekly"]


def test_default_workers_tolerate_unhashable_window_id():
    # 壊れた status.json で id が list になっていても、既定ワーカーに入れず
    # evaluate まで落ちない
    data = status(win("devin:1d", "devin", "spare", 60.0))
    data["windows"].append({"provider": "devin", "id": ["x"]})
    assert gate.default_workers(data)["devin"] == ["devin:1d"]
    result = evaluate(data, cfg(), {}, NOW)
    assert result.worker("devin").windows == ["devin:1d"]


def test_default_worker_order_follows_known_providers():
    data = status(win("glm:5h", "glm", "spare", 50.0),
                  win("claude:weekly", "claude", "spare", 50.0))
    result = evaluate(data, cfg(), {}, NOW)
    assert [w.name for w in result.workers] == ["claude", "glm"]
    # 辞書順 (gemini < grok) と KNOWN_PROVIDERS 順 (grok → gemini) が分かれる
    # 既知2種 + 未知 provider (acme) は末尾。入力順・辞書順のどちらの退行も検出する
    # (gemini は窓があるので canonical 順の位置。窓が無ければ結果に入らない)
    data = status(win("acme:daily", "acme", "spare", 50.0),
                  win("gemini:5h", "gemini", "spare", 50.0),
                  win("grok:weekly", "grok", "spare", 50.0))
    result = evaluate(data, cfg(), {}, NOW)
    assert [w.name for w in result.workers] == ["grok", "gemini", "acme"]


# --- burn (使い切りモード) -------------------------------------------------------


def test_burn_promotes_go_and_reserve_to_boost():
    data = status(win("glm:5h", "glm", "on_track", 50.0),
                  win("grok:weekly", "grok", "over", 80.0))
    burn = {"glm": NOW + timedelta(hours=1), "grok": NOW + timedelta(hours=1)}
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"], "grok": ["grok:weekly"]}),
                      burn, NOW)
    glm, grok = result.workers
    assert (glm.verdict, glm.reason) == ("boost", "burn")
    assert (grok.verdict, grok.reason) == ("boost", "burn")
    assert glm.burn_until is not None


def test_burn_keeps_boost_and_does_not_lift_stop_or_unknown():
    data = status(win("glm:5h", "glm", "spare", 50.0),
                  win("grok:weekly", "grok", "exhausted", 100.0))
    burn = {"glm": NOW + timedelta(hours=1), "grok": NOW + timedelta(hours=1),
            "codex": NOW + timedelta(hours=1)}
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"], "grok": ["grok:weekly"],
                                         "codex": ["codex:weekly"]}), burn, NOW)
    glm, grok, codex = result.workers
    assert (glm.verdict, glm.reason) == ("boost", "spare")  # もと boost: 理由は変わらない
    assert (grok.verdict, grok.reason) == ("stop", "exhausted")  # stop は上げない
    assert grok.burn_until is not None  # line では stop にも使い切りを添える (quota-gate と同じ)
    assert (codex.verdict, codex.reason) == ("unknown", "missing")
    assert codex.burn_until is None


def test_expired_burn_is_ignored():
    data = status(win("glm:5h", "glm", "on_track", 50.0))
    burn = {"glm": NOW - timedelta(minutes=1)}
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"]}), burn, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("go", "on_track")
    assert result.workers[0].burn_until is None


# --- リセット権 (表示だけ) --------------------------------------------------------


def test_reset_credits_counted_for_display_only():
    data = status(
        win("codex:weekly", "codex", "on_track", 50.0),
        credits={"codex": [
            {"title": "Full reset", "expires_at": (NOW + timedelta(days=5)).isoformat()},
            {"title": "Full reset", "expires_at": (NOW - timedelta(days=1)).isoformat()},  # 期限切れ
            {"title": "Full reset", "expires_at": None},  # 期限不明は有効扱い
        ]},
    )
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]}), {}, NOW)
    assert result.reset_credits == {"codex": 2}
    # 判定は変わらない
    assert result.workers[0].verdict == "go"


# --- クレジット残高での継続 ([routing] use_credits) -------------------------------


def test_use_credits_makes_exhausted_codex_go():
    data = status(win("codex:weekly", "codex", "exhausted", 0.0), balances=balance())
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("go", "credits")


def test_use_credits_empty_keeps_exhausted_stop():
    data = status(win("codex:weekly", "codex", "exhausted", 0.0), balances=balance())
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_zero_balance_keeps_stop():
    data = status(win("codex:weekly", "codex", "exhausted", 0.0), balances=balance(amount=0))
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_ignores_labeled_limit_balance():
    # 利用枠の残り分 (individual limit) は label 付きの credits。クレジット残高ではない
    limit = balance(amount=70)[0] | {"label": "残り枠"}
    data = status(win("codex:weekly", "codex", "exhausted", 0.0),
                  balances=balance(amount=0) + [limit])
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_ignores_stale_balance():
    data = status(win("codex:weekly", "codex", "exhausted", 0.0),
                  balances=balance(stale_error="HTTP 429"))
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_accepts_devin_usd_overage_balance():
    # Devin の overageBalanceMicros は追加利用残高 (USD) のみを返す。
    # label 付きでもクレジット残高として exhausted の窓を go に持ち上げる。
    devin = balance("devin", 5.0, "USD")[0] | {"label": "Additional usage"}
    data = status(win("devin:1d", "devin", "exhausted", 0.0),
                  win("devin:weekly", "devin", "exhausted", 0.0), balances=[devin])
    result = evaluate(data, cfg(workers={"devin": ["devin:1d", "devin:weekly"]},
                                use_credits=["devin"]), {}, NOW)
    for worker in result.workers:
        assert (worker.verdict, worker.reason) == ("go", "credits")


def test_use_credits_without_devin_keeps_usd_balance_inert():
    data = status(win("devin:1d", "devin", "exhausted", 0.0),
                  balances=balance("devin", 5.0, "USD"))
    result = evaluate(data, cfg(workers={"devin": ["devin:1d"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_devin_zero_usd_balance_keeps_stop():
    data = status(win("devin:1d", "devin", "exhausted", 0.0),
                  balances=balance("devin", 0, "USD"))
    result = evaluate(data, cfg(workers={"devin": ["devin:1d"]},
                                use_credits=["devin"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_other_providers_usd_is_not_a_credit_balance():
    # devin 限定の例外。claude の USD 残高 (使用量表示) はクレジット扱いしない。
    data = status(win("claude:5h", "claude", "exhausted", 0.0),
                  balances=balance("claude", 5.0, "USD"))
    result = evaluate(data, cfg(workers={"claude": ["claude:5h"]},
                                use_credits=["claude"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


def test_use_credits_does_not_lift_below_floor_with_quota_left():
    # 残り 3% は下限未満の stop。クレジットがあっても今までどおり stop。
    data = status(win("codex:weekly", "codex", "spare", 3.0), balances=balance())
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "below_floor")


def test_active_burn_uses_credits_below_floor_and_shows_paid_credits():
    data = status(win("codex:weekly", "codex", "over", 1.0),
                  win("codex:5h", "codex", "over", 54.0), balances=balance())
    result = evaluate(data, cfg(workers={"codex": ["codex:*"]}, use_credits=["codex"]),
                      {"codex": NOW + timedelta(hours=1)}, NOW)
    worker = result.worker("codex")
    assert (worker.verdict, worker.reason) == ("go", "credits")
    assert worker.burn_until is not None
    line = format_line(result, NOW, "ja")
    assert "codex=go(1%" in line
    assert "クレジット使用" in line and "使い切り" in line


@pytest.mark.parametrize("use_credits, balances, until", [
    ([], balance(), NOW + timedelta(hours=1)),
    (["codex"], [], NOW + timedelta(hours=1)),
    (["codex"], balance(amount=0), NOW + timedelta(hours=1)),
    (["codex"], balance(amount=-1), NOW + timedelta(hours=1)),
    (["codex"], balance(stale_error="offline"), NOW + timedelta(hours=1)),
    (["codex"], [balance()[0] | {"label": "プラン利用枠"}], NOW + timedelta(hours=1)),
    (["codex"], balance(), NOW - timedelta(minutes=1)),
    (["codex"], balance(), gate.BurnTarget(NOW + timedelta(hours=1), "codex:weekly")),
])
def test_below_floor_credit_rescue_requires_active_burn_and_valid_balance(use_credits, balances, until):
    # 長い窓のリセットが先に移動した BurnTarget は、期限内でも使い切りを終了する。
    data = status(win("codex:weekly", "codex", "over", 1.0), balances=balances)
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]}, use_credits=use_credits),
                      {"codex": until}, NOW)
    worker = result.worker("codex")
    assert (worker.verdict, worker.reason) == ("stop", "below_floor")


def test_below_floor_credit_rescue_keeps_another_provider_stopped():
    data = status(win("codex:weekly", "codex", "over", 1.0),
                  win("glm:weekly", "glm", "exhausted", 0), balances=balance())
    result = evaluate(data, cfg(workers={"mix": ["codex:weekly", "glm:weekly"]},
                                use_credits=["codex", "glm"]),
                      {"mix": gate.BURN_UNTIL_RESET}, NOW)
    assert (result.worker("mix").verdict, result.worker("mix").reason) == ("stop", "exhausted")


def test_use_credits_line_shows_paid_credits():
    data = status(win("codex:weekly", "codex", "exhausted", 0.0), balances=balance())
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]), {}, NOW)
    assert "クレジット使用" in format_line(result, NOW, "ja")


def test_use_credits_with_burn_becomes_boost():
    data = status(win("codex:weekly", "codex", "exhausted", 0.0), balances=balance())
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]},
                                use_credits=["codex"]),
                      {"codex": NOW + timedelta(hours=1)}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("boost", "burn")


def test_use_credits_requires_all_providers_in_worker():
    # 複数 provider のワーカーは、全 provider が use_credits に無ければ格上げしない
    data = status(win("codex:weekly", "codex", "exhausted", 0.0),
                  win("glm:5h", "glm", "on_track", 50.0), balances=balance())
    result = evaluate(data, cfg(workers={"mix": ["codex:weekly", "glm:5h"]},
                                use_credits=["codex"]), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("stop", "exhausted")


# --- 表示用 credit_providers (カードのバッジ判定) --------------------------------

def _bal(provider="codex", amount=100, currency="credits", label=None,
         stale_error=None):
    item = {"provider": provider, "name": provider, "currency": currency,
            "amount": amount}
    if label is not None:
        item["label"] = label
    if stale_error is not None:
        item["stale_error"] = stale_error
    return item


def test_credit_providers_returns_providers_with_credit_balance():
    balances = [_bal("codex", 500), _bal("glm", 10)]
    assert gate.credit_providers(["codex", "glm"], balances) == frozenset({"codex", "glm"})


def test_credit_providers_requires_provider_in_use_credits():
    assert gate.credit_providers(["glm"], [_bal("codex", 500)]) == frozenset()


@pytest.mark.parametrize("balance", [
    _bal("codex", 0),
    _bal("codex", 500, label="残り枠"),
    _bal("codex", 500, currency="USD"),
    _bal("codex", float("nan")),
])
def test_credit_providers_rejects_unusable_balances(balance):
    assert gate.credit_providers(["codex"], [balance]) == frozenset()


def test_credit_providers_accepts_devin_usd_with_label():
    # devin の追加利用残高 (USD) は label 付きでもカードのクレジット表示に使う。
    # devin 以外の provider の USD 残高は対象外。
    assert gate.credit_providers(
        ["devin"], [_bal("devin", 5.0, "USD", label="Additional usage")]
    ) == frozenset({"devin"})
    assert gate.credit_providers(["claude"], [_bal("claude", 5.0, "USD")]) == frozenset()


def test_credit_providers_keeps_stale_last_good_balance():
    # 表示用 credit_providers は last-good (stale_error 付き) でも前回取得時の
    # 購入クレジット残高を保つ (0 や label 付きは依然除外する)。
    assert gate.credit_providers(
        ["codex"], [_bal("codex", 500, stale_error="network error")]
    ) == frozenset({"codex"})
    assert gate.credit_providers(
        ["codex"], [_bal("codex", 0, stale_error="network error")]
    ) == frozenset()
    assert gate.credit_providers(
        ["codex"], [_bal("codex", 500, label="残り枠", stale_error="network error")]
    ) == frozenset()


def test_credit_providers_tolerates_broken_input():
    assert gate.credit_providers(None, None) == frozenset()
    assert gate.credit_providers(["codex"], [None, "x", {}]) == frozenset()
    assert gate.credit_providers(["codex"], "broken") == frozenset()


# --- line の文字列 (ja は quota-gate と同じ形) ------------------------------------


def test_line_matches_quota_gate_format():
    now = datetime.now().astimezone()
    today_reset = (now + timedelta(hours=2)).replace(second=0, microsecond=0)
    later_reset = (now + timedelta(days=3, hours=2)).replace(second=0, microsecond=0)
    exhaust = (now + timedelta(days=2, hours=1)).replace(second=0, microsecond=0)
    data = status(
        win("glm:5h", "glm", "spare", 49.0, resets=today_reset, fetched=now),
        win("grok:weekly", "grok", "over", 85.0, resets=later_reset, exhausts=exhaust,
            fetched=now),
        win("codex:weekly", "codex", "over", 87.0, resets=later_reset, exhausts=exhaust,
            fetched=now),
        win("acme:daily", "acme", "spare", 89.9, resets=None, fetched=now),
        updated=now,
    )
    i18n.set_language("ja")
    result = evaluate(data, cfg(workers={
        "glm": ["glm:5h"], "grok": ["grok:weekly"], "codex": ["codex:weekly"],
        "acme": ["acme:daily"]}), {}, now)
    line = format_line(result, now, "ja")
    assert line == (
        f"quota: glm=boost(49%,~{gate.fmt_reset(today_reset, now)}) "
        f"grok=reserve(85%,ペース超過·~{gate.fmt_reset(exhaust, now)}枯渇見込み,"
        f"~{gate.fmt_reset(later_reset, now)}) "
        f"codex=reserve(87%,ペース超過·~{gate.fmt_reset(exhaust, now)}枯渇見込み,"
        f"~{gate.fmt_reset(later_reset, now)}) acme=boost(90%,spare) "
        f"({gate.fmt_hhmm(now)}時点)"
    )


def test_line_shows_credits_burn_and_no_reset_time():
    now = datetime.now().astimezone()
    burn_until = now.replace(hour=23, minute=59, second=0, microsecond=0)
    data = status(
        win("codex:weekly", "codex", "on_track", 87.0,
            resets=(now + timedelta(days=3)).replace(second=0, microsecond=0),
            fetched=now),
        win("grok:weekly", "grok", "spare", 89.9, resets=None, fetched=now),
        credits={"codex": [{"title": "Full reset",
                            "expires_at": (now + timedelta(days=5)).isoformat()}]},
        updated=now,
    )
    i18n.set_language("ja")
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"],
                                         "grok": ["grok:weekly"]}),
                      {"codex": burn_until}, now)
    line = format_line(result, now, "ja")
    assert line == (
        f"quota: codex=boost(87%,リセット権1·期限間近~{gate.fmt_reset(now + timedelta(days=5), now)},使い切り~23:59,"
        f"~{gate.fmt_reset(data['windows'][0]['resets_at'], now)}) "
        f"grok=boost(90%,spare) ({gate.fmt_hhmm(now)}時点)"
    )


def test_line_unknown_and_stale_markers():
    now = datetime.now().astimezone()
    data = status(
        win("glm:5h", "glm", "spare", 50.0, stale_error="HTTP 429"),
        updated=now,
    )
    i18n.set_language("ja")
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"], "grok": ["grok:weekly"]}), {}, now)
    assert format_line(result, now, "ja") == f"quota: glm=stale grok=? ({gate.fmt_hhmm(now)}時点)"


def test_line_rounds_remaining_like_quota_gate():
    now = datetime.now().astimezone()
    data = status(win("glm:5h", "glm", "spare", 49.4, resets=now + timedelta(hours=2),
                      fetched=now),
                  updated=now)
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"]}), {}, now)
    assert "glm=boost(49%," in format_line(result, now, "ja")
    assert pct_str(None) == "?%"
    assert pct_str(float("inf")) == "?%"
    assert pct_str(float("nan")) == "?%"


def test_norm_remaining_drops_non_finite_values():
    assert gate.norm_remaining(float("inf")) is None
    assert gate.norm_remaining(float("-inf")) is None
    assert gate.norm_remaining(float("nan")) is None
    assert gate.norm_remaining(10 ** 400) is None  # float() の OverflowError
    assert gate.norm_remaining(42) == 42.0
    assert gate.norm_remaining(True) is None
    assert gate.norm_remaining("50") is None


def test_line_without_remaining_shows_question_mark():
    now = datetime.now().astimezone()
    data = status(win("glm:5h", "glm", "on_track", 50.0, fetched=now,
                      resets=now + timedelta(days=3)))
    del data["windows"][0]["remaining"]
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"]}), {}, now)
    assert "=go(?%" in format_line(result, now, "ja")


def test_line_english_wording():
    now = datetime.now().astimezone()
    data = status(win("glm:5h", "glm", "over", 85.0,
                      resets=(now + timedelta(days=3)).replace(second=0, microsecond=0),
                      exhausts=(now + timedelta(days=2)).replace(second=0, microsecond=0),
                      fetched=now),
                  updated=now)
    result = evaluate(data, cfg(workers={"glm": ["glm:5h"]}), {}, now)
    line = format_line(result, now, "en")
    expected = ("glm=reserve(85%,pace over"
                f" · ~{gate.fmt_reset(data['windows'][0]['exhausts_at'], now)} projected to exhaust,"
                f"~{gate.fmt_reset(data['windows'][0]['resets_at'], now)}) "
                f"(as of {gate.fmt_hhmm(now)})")
    assert expected in line


# --- 余り (slack) の表示 ---------------------------------------------------------


def slack_win(wid, provider, remaining, *, length_h, resets_h, pace="spare"):
    entry = win(wid, provider, pace, remaining, resets=NOW + timedelta(hours=resets_h))
    entry["length"] = int(length_h * 3600)
    return entry


def test_line_shows_smallest_slack_across_windows():
    # 5h は余裕 (+60)、週間だけ危ない (+15) → 長い窓の余りを出す (短い窓で隠さない)
    # (30 日リセットの枠があると短期窓は 30 日枠基準になるので、長い窓は 20 日にする)
    data = status(
        slack_win("oc:5h", "oc", 80.0, length_h=5, resets_h=1),
        slack_win("oc:weekly", "oc", 30.0, length_h=7 * 24, resets_h=1.05 * 24),
        slack_win("oc:monthly", "oc", 62.0, length_h=20 * 24, resets_h=6 * 24),
        updated=NOW,
    )
    result = evaluate(data, cfg(workers={"oc": ["oc:5h", "oc:weekly", "oc:monthly"]}), {}, NOW)
    worker = result.workers[0]
    assert (worker.slack, worker.slack_window) == (15, 7 * 24 * 3600)
    line = format_line(result, NOW, "ja")
    assert ",余り週+15," in line
    assert "余り5h+60" not in line and "+32" not in line


def test_line_skips_slack_for_incomplete_windows():
    # 長さ・リセット時刻・残り % のどれかが無い窓は計算に入れない
    no_length = win("glm:5h", "glm", "spare", 40.0, resets=NOW + timedelta(hours=1))
    no_reset = win("glm:weekly", "glm", "spare", 40.0)
    no_reset["resets_at"] = None
    no_reset["length"] = 7 * 24 * 3600
    no_remaining = win("glm:monthly", "glm", "spare", 40.0, resets=NOW + timedelta(days=1))
    no_remaining["length"] = 30 * 24 * 3600
    del no_remaining["remaining"]
    data = status(no_length, no_reset, no_remaining, updated=NOW)
    result = evaluate(data, cfg(workers={"glm": ["glm:5h", "glm:weekly", "glm:monthly"]}),
                      {}, NOW)
    assert result.workers[0].slack is None
    assert "余り" not in format_line(result, NOW, "ja")
    # 1 枚でも計算できる窓があれば、その窓だけで余りを出す
    entry = slack_win("glm:monthly", "glm", 62.0, length_h=30 * 24, resets_h=6 * 24)
    result = evaluate(status(no_length, no_reset, entry),
                      cfg(workers={"glm": ["glm:5h", "glm:weekly", "glm:monthly"]}), {}, NOW)
    assert (result.workers[0].slack, result.workers[0].slack_window) == (42, 30 * 24 * 3600)


@pytest.mark.parametrize("resets_hours,expected", [(-2, 40), (10, -60)])
def test_slack_clamps_reset_time(resets_hours, expected):
    # リセットが過去なら残り時間 0、窓の長さより先なら時間 % は 100 で頭打ち
    entry = slack_win("glm:5h", "glm", 40.0, length_h=5, resets_h=resets_hours)
    assert gate.window_slack(entry, NOW) == (expected, 5 * 3600)


def test_line_keeps_quota_gate_prefix_with_slack():
    # 既存の正規表現 (devin-run / worker-split) が名前=判定(の直後の残り % を読めること
    entry = slack_win("opencode:weekly", "opencode", 48.0, length_h=7 * 24,
                      resets_h=3 * 24, pace="spare")
    result = evaluate(status(entry), cfg(workers={"opencode": ["opencode:weekly"]}), {}, NOW)
    body = gate.format_worker_segments(result, NOW, "ja")
    assert re.match(r"^(\S+?)=(\w+)\((\d{1,3})%", body)
    assert "opencode=boost(48%,余り週+5,~" in format_line(result, NOW, "ja")


def test_slack_window_labels_and_english_wording():
    i18n.set_language("ja")
    cases = [(5 * 3600, "5h"), (12 * 3600, "12h"), (7 * 24 * 3600, "週"),
             (2 * 24 * 3600, "2日"), (30 * 24 * 3600, "30日")]
    for length, label in cases:
        assert gate.window_label(length) == label, length
    i18n.set_language("en")
    assert gate.window_label(7 * 24 * 3600) == "wk"
    assert gate.window_label(2 * 24 * 3600) == "2d"
    assert gate.window_label(30 * 24 * 3600) == "30d"
    entry = slack_win("glm:weekly", "glm", 48.0, length_h=7 * 24, resets_h=3 * 24,
                      pace="spare")
    line = format_line(evaluate(status(entry), cfg(workers={"glm": ["glm:weekly"]}), {},
                                NOW), NOW, "en")
    assert "glm=boost(48%,slackwk+5,~" in line


def test_line_slack_separates_window_from_number():
    # 窓名が符号つき数字の前にあること (余り5h+60 / 余り週+5 / 余り30日+42 /
    # 余り5h-30)。数字を先に置くと「+605h」のようにつながって読めない。
    cases = [
        ("glm:5h", 5, 1, 80.0, "5h", "+60"),
        ("glm:weekly", 7 * 24, 3 * 24, 48.0, "週", "+5"),
        ("glm:monthly", 30 * 24, 6 * 24, 62.0, "30日", "+42"),
        ("glm:5h", 5, 2, 10.0, "5h", "-30"),
    ]
    for wid, length_h, resets_h, rem, label, value in cases:
        entry = slack_win(wid, "glm", rem, length_h=length_h, resets_h=resets_h)
        line = format_line(evaluate(status(entry), cfg(workers={"glm": [wid]}), {}, NOW),
                           NOW, "ja")
        assert ",余り%s%s," % (label, value) in line, line
        # 旧形式 (余り+545h) のように数字と窓名がつながっていないこと
        assert not re.search(r"余り[+-]\d", line), line


def test_slack_window_label_distinguishes_short_windows():
    # 5h は「4 時間超〜6 時間以下」だけ。それ以外の 1 日未満は Nh。
    i18n.set_language("ja")
    cases = [(1 * 3600, "1h"), (3 * 3600, "3h"), (4 * 3600, "4h"),
             (4.5 * 3600, "5h"), (5 * 3600, "5h"), (6 * 3600, "5h"),
             (7 * 3600, "7h"), (12 * 3600, "12h"), (24 * 3600, "1日"),
             (7 * 24 * 3600, "週")]
    for length, label in cases:
        assert gate.window_label(length) == label, length
    # 表示まで通しで確認 (1h 窓が「余り5h」にならない)
    entry = slack_win("glm:short", "glm", 80.0, length_h=1, resets_h=0.25)
    line = format_line(evaluate(status(entry), cfg(workers={"glm": ["glm:short"]}), {}, NOW),
                       NOW, "ja")
    assert ",余り1h+55," in line, line


def test_slack_skips_routing_only_windows():
    # 制限中の判定専用窓 (devin:free / opencode:free) は length が「戻るまでの
    # 残り秒」の合成値なので、余りを計算すると 0 になる。計算から外す。
    free = slack_win("devin:free", "devin", 100.0, length_h=1.5, resets_h=1.5)
    only = evaluate(status(free, updated=NOW), cfg(workers={"swe2": ["devin:free"]}), {}, NOW)
    assert only.workers[0].slack is None
    assert "余り" not in format_line(only, NOW, "ja")
    # API の窓と混在するときも、判定専用窓は候補にしない
    api = slack_win("devin:5h", "devin", 60.0, length_h=5, resets_h=1)
    mixed = evaluate(status(free, api, updated=NOW),
                     cfg(workers={"swe2": ["devin:free", "devin:5h"]}), {}, NOW)
    assert (mixed.workers[0].slack, mixed.workers[0].slack_window) == (40, 5 * 3600)


# --- stale 行 --------------------------------------------------------------------


def test_stale_lines_match_quota_gate(tmp_path):
    now = datetime.now().astimezone()
    i18n.set_language("ja")
    assert format_stale_line("missing", tmp_path / "s.json", None, now, "ja") \
        == "quota: stale（status.json なし）"
    old_at = now - timedelta(hours=2)
    old = {"updated_at": old_at.isoformat(timespec="seconds")}
    assert format_stale_line("old", tmp_path / "s.json", old, now, "ja") \
        == f"quota: stale（{gate.fmt_hhmm(old_at)}時点・古いので残量は判断に使わない）"
    assert format_stale_line("broken", tmp_path / "s.json", old, now, "ja") \
        == f"quota: stale（{gate.fmt_hhmm(old_at)}時点・読めないので残量は判断に使わない）"
    # unreadable (ディレクトリ等) も broken と同じ「読めない」ラベル
    assert format_stale_line("unreadable", tmp_path / "s.json", old, now, "ja") \
        == f"quota: stale（{gate.fmt_hhmm(old_at)}時点・読めないので残量は判断に使わない）"
    # updated_at も無ければファイルの mtime に落ちる
    (tmp_path / "s.json").write_text("{}", encoding="utf-8")
    line = format_stale_line("broken", tmp_path / "s.json", None, now, "ja")
    assert "時点・読めないので残量は判断に使わない）" in line


# --- check メッセージ --------------------------------------------------------------


def test_check_messages():
    now = datetime.now().astimezone()
    reset = (now + timedelta(hours=3)).replace(second=0, microsecond=0)
    i18n.set_language("ja")
    stop = WorkerResult("glm", "stop", "below_floor", remaining=3.0)
    assert gate.check_message(stop, now, "ja") \
        == "quota-canvas: glm=stop（残り3%）。QUOTA_GATE_FORCE=1 で無視"
    reserve = WorkerResult("glm", "reserve", "over", remaining=85.0,
                           resets_at=reset.isoformat(timespec="seconds"))
    assert gate.check_message(reserve, now, "ja") \
        == (f"quota-canvas: glm=reserve（残り85%、~{gate.fmt_reset(reset, now)}）。"
            "可能なら他のワーカーを優先")
    unknown = WorkerResult("glm", "unknown", "stale", stale=True)
    assert gate.check_message(unknown, now, "ja") \
        == "quota-canvas: glm=unknown（stale）。判定できないためそのまま続行"
    assert gate.check_message(WorkerResult("glm", "go", "on_track"), now, "ja") is None
    assert gate.check_message(WorkerResult("glm", "boost", "spare"), now, "ja") is None


def test_check_message_without_remaining_uses_status():
    now = datetime.now().astimezone()
    i18n.set_language("ja")
    stop = WorkerResult("glm", "stop", "exhausted", remaining=None, status="exhausted")
    assert "上限" not in gate.check_message(stop, now, "ja")
    assert "exhausted" in gate.check_message(stop, now, "ja")


# --- load_status / burn ファイル ---------------------------------------------------


def test_load_status_states(tmp_path):
    path = tmp_path / "status.json"
    st, data, detail = gate.load_status(path, 20, NOW)
    assert (st, data, detail) == ("stale", None, "missing")
    path.write_text("{ broken", encoding="utf-8")
    assert gate.load_status(path, 20, NOW)[2] == "broken"
    path.write_text('"array"', encoding="utf-8")
    assert gate.load_status(path, 20, NOW)[2] == "broken"
    fresh = status(win("glm:5h", "glm", "spare", 50.0))
    path.write_text(json.dumps(fresh), encoding="utf-8")
    st, data, detail = gate.load_status(path, 20, NOW)
    assert (st, detail) == ("ok", "")
    # updated_at が古い → old (paused は stale 扱いにしない)
    old = status(win("glm:5h", "glm", "spare", 50.0), updated=NOW - timedelta(minutes=25))
    path.write_text(json.dumps({**old, "paused": True}), encoding="utf-8")
    assert gate.load_status(path, 20, NOW)[2] == "old"
    # updated_at が無い → 検証できないので stale
    path.write_text(json.dumps({"cards": []}), encoding="utf-8")
    assert gate.load_status(path, 20, NOW)[2] == "broken"
    # パスがディレクトリ → open が OSError (IsADirectoryError) → unreadable
    assert gate.load_status(tmp_path, 20, NOW) == ("stale", None, "unreadable")


def test_load_status_future_updated_at_is_stale(tmp_path):
    path = tmp_path / "status.json"
    fresh = status(win("glm:5h", "glm", "spare", 50.0),
                   updated=NOW + timedelta(minutes=1))
    path.write_text(json.dumps(fresh), encoding="utf-8")
    assert gate.load_status(path, 20, NOW)[0] == "ok"  # 1 分のずれは許容

    future = status(win("glm:5h", "glm", "spare", 50.0),
                    updated=NOW + timedelta(minutes=3))
    path.write_text(json.dumps(future), encoding="utf-8")
    assert gate.load_status(path, 20, NOW)[0:1] == ("stale",)
    assert gate.load_status(path, 20, NOW)[2] == "broken"


def test_load_status_huge_stale_minutes_does_not_overflow(tmp_path):
    path = tmp_path / "status.json"
    path.write_text(json.dumps(status(win("glm:5h", "glm", "spare", 50.0))),
                    encoding="utf-8")
    fresh = status(win("glm:5h", "glm", "spare", 50.0),
                   updated=NOW - timedelta(minutes=25))
    path.write_text(json.dumps(fresh), encoding="utf-8")
    assert gate.load_status(path, 10 ** 18, NOW)[0] == "ok"


def test_burn_store_clear_and_purge(tmp_path):
    path = tmp_path / "routing-burn.json"
    gate.store_burn(path, "glm", NOW + timedelta(hours=1), NOW)
    gate.store_burn(path, "grok", NOW - timedelta(hours=1), NOW)  # 期限切れは掃除される
    active = gate.load_burn(path, NOW)
    assert set(active) == {"glm"}
    gate.store_burn(path, "codex", NOW + timedelta(days=1), NOW)
    assert set(gate.load_burn(path, NOW)) == {"glm", "codex"}
    # 書き込み時に期限切れを物理掃除: grok はファイルからも消えている
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"glm", "codex"}
    # 原子的な書き込み: 実一時名 .<name>.<random>.tmp (atomic.py) の残留なし
    assert not list(path.parent.glob(f".{path.name}.*.tmp"))
    gate.clear_burn(path, "glm", NOW)
    assert set(gate.load_burn(path, NOW)) == {"codex"}
    gate.clear_burn(path, "glm", NOW)  # 無い名前でもエラーにならない
    # 壊れたファイルは無視
    path.write_text("{ broken", encoding="utf-8")
    assert gate.load_burn(path, NOW) == {}


def test_parse_until(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    base = datetime(2026, 10, 26, 10, 0, tzinfo=timezone.utc)
    until = gate.parse_until("23:00", base)
    assert until is not None and (until.hour, until.minute) == (23, 0)
    until = gate.parse_until("09:00", base)  # 過ぎているので翌日
    assert until is not None and until > base + timedelta(hours=12)
    # HH:MM でちょうど今 (until <= now) も翌日
    assert gate.parse_until("10:00", base) == base + timedelta(days=1)
    assert gate.parse_until("2026-10-27T09:00:00+00:00", base) \
        == datetime(2026, 10, 27, 9, 0, tzinfo=timezone.utc)
    # ISO は厳密に未来だけ: ちょうど今・過去は拒否 (dt > now)
    assert gate.parse_until(base.isoformat(), base) is None
    assert gate.parse_until((base - timedelta(seconds=1)).isoformat(), base) is None
    assert gate.parse_until("25:00", base) is None
    assert gate.parse_until("nope", base) is None
    assert gate.parse_until("", base) is None


# --- [routing] 設定 ---------------------------------------------------------------


def test_routing_config_defaults(tmp_path):
    cfg_ = load_config(tmp_path / "none.toml")
    assert cfg_.routing.enabled is False
    assert cfg_.routing.floor_percent == pytest.approx(5.0)
    assert cfg_.routing.floor_hours == 24
    assert cfg_.routing.stale_minutes == 20
    assert cfg_.routing.short_over_margin_minutes is None
    assert cfg_.routing.workers == {}


def test_routing_config_load_and_roundtrip(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[routing]\nenabled = true\nfloor_percent = 8.5\nfloor_hours = 12.5\nstale_minutes = 15\nshort_over_margin_minutes = 12.5\n'
        '[routing.workers]\nglm = ["glm:5h", "glm:weekly"]\n'
        'argon = ["gemini:argon"]\ngrok = ["grok:*"]\n',
        encoding="utf-8")
    cfg_ = load_config(p)
    assert cfg_.routing.enabled is True
    assert cfg_.routing.floor_percent == pytest.approx(8.5)
    assert cfg_.routing.floor_hours == 12.5
    assert cfg_.routing.stale_minutes == 15
    assert cfg_.routing.short_over_margin_minutes == 12.5
    assert cfg_.routing.workers == {"glm": ["glm:5h", "glm:weekly"],
                                    "argon": ["gemini:argon"], "grok": ["grok:*"]}
    parsed = format_toml(cfg_)
    assert "[routing.workers]" in parsed
    assert '"glm" = ' in parsed
    assert config_to_dict(load_config_from_text(parsed))["routing"] == config_to_dict(cfg_)["routing"]
    d = config_to_dict(cfg_)
    assert config_to_dict(config_from_dict(d)) == d
    assert d["routing"] == {"enabled": True, "floor_percent": 8.5, "floor_hours": 12.5, "stale_minutes": 15,
                            "short_over_margin_minutes": 12.5, "long_over_margin_minutes": 120.0,
                            "use_credits": [],
                            "workers": {"glm": ["glm:5h", "glm:weekly"],
                                        "argon": ["gemini:argon"], "grok": ["grok:*"]},
                            # config --json は表示順も worker_order で返す (アプリ用)
                            "worker_order": ["glm", "argon", "grok"]}


def test_floor_hours_zero_roundtrip():
    settings = config_from_dict({"routing": {"floor_hours": 0}})
    assert config_to_dict(settings)["routing"]["floor_hours"] == 0
    assert load_config_from_text(format_toml(settings)).routing.floor_hours == 0


def load_config_from_text(text):
    import os
    import tempfile

    fd, name = tempfile.mkstemp(suffix=".toml")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        return load_config(Path(name))
    finally:
        os.unlink(name)


@pytest.mark.parametrize(
    "text",
    [
        '[routing]\nenabled = "yes"',
        "[routing]\nfloor_percent = -1",
        "[routing]\nfloor_percent = 101",
        '[routing]\nfloor_hours = -1',
        '[routing]\nfloor_hours = "24"',
        '[routing]\nfloor_hours = true',
        '[routing]\nfloor_hours = nan',
        '[routing]\nfloor_hours = inf',
        '[routing]\nstale_minutes = 0',
        '[routing]\nstale_minutes = "soon"',
        '[routing]\nshort_over_margin_minutes = 0',
        '[routing]\nshort_over_margin_minutes = -1',
        '[routing]\nshort_over_margin_minutes = "30"',
        '[routing]\nshort_over_margin_minutes = true',
        '[routing]\nshort_over_margin_minutes = nan',
        '[routing]\nshort_over_margin_minutes = inf',
        "[routing]\nworkers = 3",                             # テーブルでない
        '[routing.workers]\nglm = "glm:5h"',                  # 配列でない
        '[routing.workers]\nglm = []',                        # 空: どの窓も使わない
        '[routing.workers]\nglm = [5]',
        '[routing.workers]\n"" = ["glm:5h"]',                 # 名前が空
    ],
)
def test_routing_config_invalid_raises(tmp_path, text):
    p = tmp_path / "c.toml"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)


def test_routing_config_unknown_subkey_ignored(tmp_path, caplog):
    import logging

    p = tmp_path / "c.toml"
    p.write_text('[routing]\nmode = "aggressive"\n', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="quotacanvas"):
        cfg_ = load_config(p)
    assert cfg_.routing.enabled is False
    assert any("routing.mode" in r.getMessage() for r in caplog.records)


# --- status.json の windows / routing 書き出し -------------------------------------


def _engine_cfg(tmp_path, text=""):
    from quotacanvas.config import load_config as lc

    p = tmp_path / "engine.toml"
    p.write_text(text, encoding="utf-8")
    return lc(p)


def _engine_cards():
    from quotacanvas.models import ProviderUsage, Window
    from quotacanvas.pacing import compute_pace

    w1 = Window("glm", "5h", "5時間", 51.0, NOW + timedelta(hours=2), timedelta(hours=5))
    w2 = Window("grok", "weekly", "週間", 30.0, NOW + timedelta(days=3), timedelta(days=7))
    w3 = Window("grok", "weekly_build", "週間 Build", 20.0, NOW + timedelta(days=3),
                timedelta(days=7), part_of="weekly")
    u1 = ProviderUsage("glm", "GLM", [w1], None, NOW)
    u2 = ProviderUsage("grok", "Grok", [w2, w3], None, NOW)
    return ([(u1, compute_pace(w1, [], NOW)), (u2, compute_pace(w2, [], NOW)),
             (u2, compute_pace(w3, [], NOW))], [u1, u2])


def test_build_status_writes_windows_unfiltered_and_always(tmp_path):
    from quotacanvas.status import build_status

    cards, usages = _engine_cards()
    cfg_ = _engine_cfg(tmp_path)  # routing.enabled は false
    payload = build_status(cfg_, cards, usages, NOW)
    ids = [w["id"] for w in payload["windows"]]
    assert ids == ["glm:5h", "grok:weekly", "grok:weekly_build"]  # 内訳も含む全窓
    item = payload["windows"][0]
    assert item["provider"] == "glm" and item["key"] == "5h" and item["part_of"] is None
    assert item["remaining"] == 49.0 and item["status"] == "spare"
    assert item["projected_leftover"] == pytest.approx(15)
    assert item["leftover_tolerance"] == pytest.approx(5.2)
    assert item["length"] == 5 * 3600
    assert item["fetched_at"] == NOW.astimezone().isoformat(timespec="seconds")
    assert "T" in item["resets_at"]  # ISO 8601
    breakdown = payload["windows"][2]
    assert breakdown["part_of"] == "weekly"
    # enabled=false でも windows は書く。routing は書かない
    assert "routing" not in payload


def test_build_status_writes_routing_when_enabled(tmp_path):
    from quotacanvas.status import build_status

    cards, usages = _engine_cards()
    cfg_ = _engine_cfg(tmp_path, '[routing]\nenabled = true\n[routing.workers]\nglm = ["glm:5h"]\n')
    payload = build_status(cfg_, cards, usages, NOW, burn={"glm": NOW + timedelta(hours=1)})
    routing = payload["routing"]
    assert [w["name"] for w in routing["workers"]] == ["glm"]
    worker = routing["workers"][0]
    assert worker["verdict"] == "boost" and worker["reason"] == "spare"
    assert worker["burn_until"] is not None
    assert routing["at"] == payload["updated_at"]
    assert routing["line"].startswith("quota: glm=boost(")  # routing line と同じ 1 行


def test_build_status_model_lines_show_gemini_unknown_without_windows(tmp_path):
    """workers 未指定・status に gemini の窓もエラーも無い・モデルが gemini を
    使う: Gemini は禁止対象ではないのでワーカーを補完せず、モデル行は未知 (?)
    のまま。メインの quota 行にも gemini を足さない。"""
    from quotacanvas.status import build_status

    cards, usages = _engine_cards()  # gemini の窓は無い (glm / grok のみ)
    cfg_ = _engine_cfg(tmp_path, '[routing]\nenabled = true\n'
                                '[routing.models.hydrogen]\nworkers = ["gemini"]\n'
                                'roles = ["impl"]\n')
    payload = build_status(cfg_, cards, usages, NOW)
    routing = payload["routing"]
    assert "gemini=" not in routing["line"]
    line = next(l for l in routing["model_lines"] if l.startswith("- hydrogen"))
    assert "- hydrogen: ?[gemini=?]" in line


def test_build_status_windows_honors_all_windows_over_cards(tmp_path):
    # all_windows を渡すと表示フィルタ後の cards に無い窓も windows に入る
    from quotacanvas.status import build_status

    cards, usages = _engine_cards()
    shown = cards[:1]  # glm:5h だけ表示した体
    cfg_ = _engine_cfg(tmp_path)
    payload = build_status(cfg_, shown, usages, NOW, all_windows=cards)
    assert [w["id"] for w in payload["windows"]] == ["glm:5h", "grok:weekly", "grok:weekly_build"]
    assert [c["id"] for c in payload["cards"]] == ["glm:5h"]  # cards は従来どおり


def test_routing_result_dict_shape():
    result = RoutingResult(workers=[WorkerResult("glm", "go", "on_track", windows=["glm:5h"],
                                     remaining=50.0, status="on_track")],
                           at=NOW.isoformat(timespec="seconds"), reset_credits={"codex": 2})
    d = result.to_dict()
    assert d["reset_credits"] == {"codex": 2}
    assert d["workers"][0]["name"] == "glm"
    assert d["workers"][0]["verdict"] == "go"
    assert set(d["workers"][0]) == {"name", "verdict", "reason", "windows", "window", "remaining",
                                    "status", "resets_at", "exhausts_at", "burn_until",
                                    "stale", "provider"}


def test_format_line_empty_workers_returns_empty_string():
    result = gate.RoutingResult(workers=[], at=NOW.isoformat(timespec="seconds"))
    assert gate.format_line(result, NOW, "ja") == ""


def short_window(gap_minutes, *, length_hours=5, pace="over", wid="glm:5h", provider="glm", reset=None):
    reset = reset or NOW + timedelta(hours=4)
    entry = win(wid, provider, pace, 50, resets=reset,
                exhausts=reset - timedelta(minutes=gap_minutes))
    entry["length"] = length_hours * 3600
    return entry


@pytest.mark.parametrize("gap,expected", [(7, ("go", "over_near_reset")),
                                           (30, ("reserve", "over"))])
def test_short_over_boundaries(gap, expected):
    worker = evaluate(status(short_window(gap)), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == expected
    if gap == 7:
        line = format_line(evaluate(status(short_window(gap)), cfg(), {}, NOW), NOW, "ja")
        assert "glm=go(" in line and "ペース超過" in line and "枯渇見込み" in line


@pytest.mark.parametrize("length,gap,margin,expected", [
    (1, 5.9, None, "go"), (1, 6, None, "reserve"),
    (5, 9, 10, "go"), (5, 10, 10, "reserve"),
])
def test_short_margin(length, gap, margin, expected):
    data = status(short_window(gap, length_hours=length))
    assert evaluate(data, cfg(short_over_margin_minutes=margin), {}, NOW).workers[0].verdict == expected


@pytest.mark.parametrize("broken", ["length", "exhausts_at", "bad_exhausts", "bad_reset"])
def test_short_over_missing_data_is_reserve(broken):
    entry = short_window(7)
    if broken == "bad_exhausts":
        entry["exhausts_at"] = "broken"
    elif broken == "bad_reset":
        entry["resets_at"] = "broken"
    else:
        del entry[broken]
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "reserve"


def test_long_window_preserves_rules():
    entry = short_window(2 * 24 * 60, length_hours=7 * 24)
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "reserve"
    entry["status"] = "on_track"
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "go"
    entry["length"] = 24 * 3600
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "go"
    entry["length"] -= 1
    assert evaluate(status(entry), cfg(), {}, NOW).workers[0].verdict == "boost"


def test_short_over_hysteresis_and_idempotence():
    first = evaluate(status(short_window(30)), cfg(), {}, NOW)
    assert first.holds == {"glm:5h": short_window(30)["resets_at"]}
    for gap, expected in [(25, "reserve"), (20, "reserve"), (19, "go")]:
        data = status(short_window(gap))
        result = evaluate(data, cfg(), {}, NOW, previous=first.to_dict())
        assert result.workers[0].verdict == expected
        assert evaluate(data, cfg(), {}, NOW, previous=result.to_dict()).to_dict() == result.to_dict()
    data = status(short_window(25))
    assert evaluate(data, cfg(), {}, NOW).workers[0].verdict == "go"
    different = {"holds": {"glm:5h": (NOW + timedelta(days=1)).isoformat()}}
    assert evaluate(data, cfg(), {}, NOW, previous=different).workers[0].verdict == "go"
    entry = short_window(25, pace="tight")
    assert evaluate(status(entry), cfg(), {}, NOW, previous=first.to_dict()).holds == {}
    entry["status"] = "over"
    entry["remaining"] = 1
    assert evaluate(status(entry), cfg(floor_hours=0), {}, NOW, previous=first.to_dict()).holds == {}


@pytest.mark.parametrize("weekly,short,expected", [("over", "over", "reserve"),
    ("on_track", "exhausted", "stop"), ("spare", "on_track", "boost")])
def test_mixed_windows(weekly, short, expected):
    week = short_window(2 * 24 * 60, length_hours=168, pace=weekly,
                        wid="grok:weekly", provider="grok")
    five = short_window(7, pace=short, wid="grok:5h", provider="grok")
    result = evaluate(status(week, five), cfg(), {}, NOW)
    assert result.workers[0].verdict == expected


def test_holds_track_each_window_even_when_not_representative_or_burned():
    five = short_window(30, wid="grok:5h", provider="grok")
    week = short_window(0, length_hours=168, pace="exhausted", wid="grok:week", provider="grok")
    result = evaluate(status(five, week), cfg(), {"grok": NOW + timedelta(hours=1)}, NOW)
    assert result.workers[0].verdict == "stop"
    assert result.holds == {"grok:5h": five["resets_at"]}
    five = short_window(25, wid="grok:5h", provider="grok")
    result = evaluate(status(five), cfg(), {"grok": NOW + timedelta(hours=1)}, NOW,
                      previous=result.to_dict())
    assert result.workers[0].verdict == "boost"
    assert result.holds == {"grok:5h": five["resets_at"]}


def test_engine_writes_and_reuses_previous_routing(tmp_path, monkeypatch):
    from dataclasses import replace
    from quotacanvas import cli
    from quotacanvas.models import PaceStatus
    from quotacanvas.status import write_status

    path = tmp_path / "status.json"
    monkeypatch.setattr(cli, "STATUS_PATH", path)
    monkeypatch.setattr(cli, "write_status", lambda payload: write_status(payload, path))
    monkeypatch.setattr(gate, "BURN_PATH", tmp_path / "burn.json")
    monkeypatch.setattr(gate, "OFF_PATH", tmp_path / "off.json")
    cards, usages = _engine_cards()
    pu, pace = cards[0]
    reset = pace.window.resets_at
    pace = replace(pace, status=PaceStatus.OVER, exhausts_at=reset - timedelta(minutes=30))
    settings = _engine_cfg(tmp_path, '[routing]\nenabled = true\n')
    cli._write_app_files(settings, [(pu, pace)], usages, NOW, None)
    first = json.loads(path.read_text())
    assert first["routing"]["holds"] == {"glm:5h": first["windows"][0]["resets_at"]}
    stale_pu = replace(pu, stale_error="temporary failure")
    cli._write_app_files(settings, [(stale_pu, pace)], [stale_pu], NOW, None)
    interrupted = json.loads(path.read_text())
    assert interrupted["routing"]["workers"][0]["verdict"] == "unknown"
    assert interrupted["routing"]["holds"] == first["routing"]["holds"]
    pace = replace(pace, exhausts_at=reset - timedelta(minutes=25))
    cli._write_app_files(settings, [(pu, pace)], usages, NOW, None)
    second = json.loads(path.read_text())
    assert second["routing"]["workers"][0]["verdict"] == "reserve"
    assert second["routing"]["holds"] == first["routing"]["holds"]


@pytest.mark.parametrize("interruption", ["stale", "other_stale", "error", "missing"])
def test_hysteresis_survives_unjudged_windows(interruption):
    settings = cfg(workers={"glm": ["glm:5h"]})
    first = evaluate(status(short_window(30)), settings, {}, NOW)
    entry = short_window(25)
    if interruption == "stale":
        entry["stale_error"] = "temporary failure"
        data = status(entry)
    elif interruption == "other_stale":
        other = win("glm:other", "glm", "spare", 50, stale_error="temporary failure")
        data = status(entry, other)
    elif interruption == "error":
        data = status(entry, errors=[{"provider": "glm"}])
    else:
        data = status()
    interrupted = evaluate(data, settings, {}, NOW, previous=first.to_dict())
    assert interrupted.workers[0].verdict == "unknown"
    assert interrupted.holds == first.holds
    assert evaluate(data, settings, {}, NOW, previous=interrupted.to_dict()).to_dict() == interrupted.to_dict()
    recovered = evaluate(status(short_window(25)), settings, {}, NOW, previous=interrupted.to_dict())
    assert (recovered.workers[0].verdict, recovered.workers[0].reason) == ("reserve", "over")
    assert recovered.holds == first.holds


def test_unjudged_expired_holds_are_discarded():
    previous = {"holds": {
        "glm:past": (NOW - timedelta(seconds=1)).isoformat(),
        "glm:now": NOW.isoformat(),
        "glm:future": (NOW + timedelta(seconds=1)).isoformat(),
        "glm:broken": "bad timestamp",
    }}
    result = evaluate(status(), cfg(workers={"glm": ["glm:*"]}), {}, NOW, previous=previous)
    assert result.holds == {"glm:future": previous["holds"]["glm:future"]}


def test_expired_hold_does_not_affect_judgment_or_idempotence():
    entry = short_window(25)
    reset = NOW - timedelta(seconds=1)
    entry["resets_at"] = reset.isoformat()
    entry["exhausts_at"] = (reset - timedelta(minutes=25)).isoformat()
    data = status(entry)
    previous = {"holds": {"glm:5h": entry["resets_at"]}}
    result = evaluate(data, cfg(), {}, NOW, previous=previous)
    # リセット時刻を過ぎた窓はリセット済み (boost/fresh) とみなし、保持も消す
    assert (result.workers[0].verdict, result.workers[0].reason) == ("boost", "fresh")
    assert result.holds == {}
    assert evaluate(data, cfg(), {}, NOW, previous=result.to_dict()).to_dict() == result.to_dict()


def test_judged_window_clears_hold_after_interruption():
    settings = cfg(workers={"glm": ["glm:5h"]})
    first = evaluate(status(short_window(30)), settings, {}, NOW)
    interrupted = evaluate(status(errors=[{"provider": "glm"}]), settings, {}, NOW, previous=first.to_dict())
    result = evaluate(status(short_window(25, pace="tight")), settings, {}, NOW,
                      previous=interrupted.to_dict())
    assert result.workers[0].verdict == "go"
    assert result.holds == {}
    recovered = evaluate(status(short_window(25)), settings, {}, NOW, previous=result.to_dict())
    assert recovered.workers[0].reason == "over_near_reset"


def test_hold_is_replaced_for_judged_window_while_another_remains_unjudged():
    first_glm = short_window(30)
    first_grok = short_window(30, wid="grok:5h", provider="grok")
    settings = cfg(workers={"glm": ["glm:5h"], "grok": ["grok:5h"]})
    first = evaluate(status(first_glm, first_grok), settings, {}, NOW)
    second = evaluate(status(short_window(25, pace="tight"), first_grok,
                             errors=[{"provider": "grok"}]), settings, {}, NOW,
                      previous=first.to_dict())
    assert second.holds == {"grok:5h": first_grok["resets_at"]}
    assert second.worker("glm").verdict == "go"
    assert second.worker("grok").verdict == "unknown"


def test_reserve_without_reset_has_no_dangling_separator():
    worker = WorkerResult("glm", "reserve", "over", remaining=85.0)
    assert "残り85%）" in gate.check_message(worker, NOW, "ja")
    assert "remaining 85%)" in gate.check_message(worker, NOW, "en")


def test_english_credit_singular_and_plural():
    worker = WorkerResult("codex", "boost", "spare", remaining=50, provider="codex")
    result = RoutingResult(workers=[worker], reset_credits={"codex": 1})
    assert "1 reset credit)" in format_line(result, NOW, "en")
    result.reset_credits["codex"] = 2
    assert "2 reset credits)" in format_line(result, NOW, "en")


@pytest.mark.parametrize("case", ["boost", "burn", "stale", "error", "missing"])
def test_monitor_only_overrides_verdict_and_keeps_display_data(case):
    window = win("grok:weekly", "grok", "spare" if case == "boost" else "over", 63,
                 fetched=NOW - timedelta(hours=2) if case == "stale" else NOW)
    data = status(*([] if case == "missing" else [window]),
                  errors=[{"provider": "grok"}] if case == "error" else None)
    result = evaluate(data, cfg(workers={"grok": ["grok:weekly"]}),
                      {"grok": NOW + timedelta(hours=1)}, NOW, off={"grok"})
    worker = result.worker("grok")
    assert (worker.verdict, worker.reason, worker.burn_until) == ("stop", "disabled", None)
    if case != "missing":
        assert worker.remaining == 63 and worker.resets_at == window["resets_at"]
    assert "grok=stop(" in format_line(result, NOW, "ja")
    assert "監視のみ" in format_line(result, NOW, "ja")
    assert "monitor only" in format_line(result, NOW, "en")
    assert "監視のみ" in gate.check_message(worker, NOW, "ja")
    assert "monitor only" in gate.check_message(worker, NOW, "en")


def test_off_store_clear(tmp_path):
    path = tmp_path / "off.json"
    gate.store_off(path, "grok")
    gate.store_off(path, "codex")
    assert json.loads(path.read_text()) == ["codex", "grok"]
    gate.clear_off(path, "grok")
    assert gate.load_off(path) == {"codex"}


def test_engine_reads_monitor_only_and_records_it(tmp_path, monkeypatch):
    from quotacanvas import cli
    from quotacanvas.status import write_status
    path = tmp_path / "status.json"
    monkeypatch.setattr(cli, "STATUS_PATH", path)
    monkeypatch.setattr(cli, "write_status", lambda payload: write_status(payload, path))
    monkeypatch.setattr(gate, "BURN_PATH", tmp_path / "burn.json")
    monkeypatch.setattr(gate, "OFF_PATH", tmp_path / "off.json")
    gate.store_off(gate.OFF_PATH, "grok")
    cards, usages = _engine_cards()
    settings = _engine_cfg(tmp_path, '[routing]\nenabled = true\n')
    cli._write_app_files(settings, cards, usages, NOW, None)
    result = json.loads(path.read_text())
    worker = next(w for w in result["routing"]["workers"] if w["name"] == "grok")
    assert (worker["verdict"], worker["reason"], worker["remaining"]) == ("stop", "disabled", 70.0)
    assert any(w["id"] == "grok:weekly" for w in result["windows"])


@pytest.mark.parametrize("name", ["openrouter", "deepseek", "kimi"])
def test_off_does_not_include_balance_only_workers(name):
    data = status(win(name + ":daily", name, "spare", 63))
    result = evaluate(data, cfg(workers={name: [name + ":daily"],
                                         "balance_alias": [name + ":daily"]}),
                      {}, NOW, off={name, "balance_alias"})
    assert not result.workers


def test_burn_concurrent_updates_preserve_each_worker(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    import time

    path = tmp_path / "burn.json"
    original_load = gate.load_burn
    start = Barrier(8)

    def slow_load(*args, **kwargs):
        result = original_load(*args, **kwargs)
        time.sleep(0.01)
        return result

    monkeypatch.setattr(gate, "load_burn", slow_load)

    def update(i):
        start.wait(timeout=5)
        gate.store_burn(path, f"worker{i}", NOW + timedelta(hours=1), NOW)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(update, range(8)))
    assert set(original_load(path, NOW)) == {f"worker{i}" for i in range(8)}


@pytest.mark.parametrize("patterns", [
    ["codex:weekly", "codex:5h"],
    ["codex:weekly", "codex:short*"],
])
def test_partial_window_match_judges_remaining_windows(patterns):
    # 取得に成功した provider で名指しの窓だけ無いのは、プランにその窓が無い
    # （例: 上位プランで 5h 制限が無くなった）とみなし、残った窓で判定する。
    # 取得失敗・前回値は手前で unknown（error / stale）になる。
    routing = cfg(workers={"codex": patterns})
    data = status(win("codex:weekly", "codex", "spare", 80))
    result = evaluate(data, routing, {"codex": NOW + timedelta(hours=1)}, NOW)
    w = result.workers[0]
    assert w.verdict == "boost" and w.windows == ["codex:weekly"]


def test_partial_window_match_with_fetch_error_stays_unknown():
    data = status(win("codex:weekly", "codex", "spare", 80))
    data["errors"] = [{"provider": "codex", "error": "HTTP 500"}]
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly", "codex:5h"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "error")


def test_spare_hysteresis_and_reset():
    entry = win("glm:weekly", "glm", "spare", 50)
    entry.update(length=7 * 86400, projected_leftover=10.1, leftover_tolerance=10)
    first = evaluate(status(entry), cfg(), {}, NOW)
    assert first.workers[0].verdict == "boost"
    assert first.spare_holds == {entry["id"]: entry["resets_at"]}
    entry.update(status="on_track", projected_leftover=8)
    held = evaluate(status(entry), cfg(), {}, NOW, previous=first.to_dict())
    assert (held.workers[0].verdict, held.workers[0].reason) == ("boost", "spare")
    entry["projected_leftover"] = 7.5
    released = evaluate(status(entry), cfg(), {}, NOW, previous=held.to_dict())
    assert released.workers[0].verdict == "go" and released.spare_holds == {}
    entry["projected_leftover"] = 8
    entry["resets_at"] = (NOW + timedelta(days=4)).isoformat()
    reset = evaluate(status(entry), cfg(), {}, NOW, previous=held.to_dict())
    assert reset.workers[0].verdict == "go" and reset.spare_holds == {}
    entry["status"] = "over"
    assert evaluate(status(entry), cfg(), {}, NOW, previous=held.to_dict()).workers[0].verdict == "reserve"
    entry.update(status="tight", remaining=1)
    entry["resets_at"] = (NOW + timedelta(days=3)).isoformat()
    assert evaluate(status(entry), cfg(), {}, NOW, previous=held.to_dict()).workers[0].verdict == "stop"


def test_early_long_on_track_without_leftover_is_not_boosted_by_spare_hold(tmp_path):
    """週間序盤の compute_pace → build_status では status=on_track になり、
    projected_leftover / leftover_tolerance が省略される。同じ resets_at の
    spare_holds が残っていても boost に戻さず go にして hold を解除する。"""
    from quotacanvas.models import ProviderUsage, Window
    from quotacanvas.pacing import compute_pace
    from quotacanvas.status import build_status

    reset = NOW + timedelta(days=7) - timedelta(hours=6)  # 経過 6h (< 1/7)
    w = Window("claude", "weekly", "週間", 2.0, reset, timedelta(days=7))
    usage = ProviderUsage("claude", "Claude", [w], None, NOW)
    pace = compute_pace(w, [], NOW)
    payload = build_status(_engine_cfg(tmp_path), [(usage, pace)], [usage], NOW)
    item = payload["windows"][0]
    assert item["status"] == "on_track"
    assert "projected_leftover" not in item
    assert "leftover_tolerance" not in item

    previous = {"spare_holds": {item["id"]: item["resets_at"]}}
    held = evaluate(payload, cfg(), {}, NOW, previous=previous)
    assert (held.workers[0].verdict, held.workers[0].reason) == ("go", "on_track")
    assert held.spare_holds == {}


@pytest.mark.parametrize("minutes, verdict", [(119, "go"), (120, "go"), (121, "reserve")])
def test_long_over_near_reset(minutes, verdict):
    reset = NOW + timedelta(days=3)
    entry = win("glm:weekly", "glm", "over", 50, resets=reset,
                exhausts=reset - timedelta(minutes=minutes))
    entry["length"] = 7 * 86400
    result = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert result.verdict == verdict
    assert result.reason == ("over_near_reset" if verdict == "go" else "over")


def test_long_over_margin_config():
    settings = config_from_dict({"routing": {"long_over_margin_minutes": 45}})
    assert config_to_dict(settings)["routing"]["long_over_margin_minutes"] == 45
    assert load_config_from_text(format_toml(settings)).routing.long_over_margin_minutes == 45
    for value in (-1, True, float("inf"), "120"):
        with pytest.raises(ConfigError):
            config_from_dict({"routing": {"long_over_margin_minutes": value}})


def test_status_roundtrip_preserves_spare_hysteresis(tmp_path):
    from dataclasses import replace
    from quotacanvas.models import PaceStatus
    from quotacanvas.status import build_status

    cards, usages = _engine_cards()
    usage, pace = cards[1]
    cfg_ = _engine_cfg(tmp_path, '[routing]\nenabled = true\n[routing.workers]\ngrok = ["grok:weekly"]\n')
    spare = replace(pace, status=PaceStatus.SPARE, projected_leftover=11, leftover_tolerance=10)
    first = build_status(cfg_, [(usage, spare)], [usage], NOW)
    assert first["routing"]["spare_holds"][pace.window.id] == first["windows"][0]["resets_at"]
    track = replace(spare, status=PaceStatus.ON_TRACK, projected_leftover=8)
    second = build_status(cfg_, [(usage, track)], [usage], NOW, previous=first["routing"])
    assert second["routing"]["workers"][0]["reason"] == "spare"
    assert second["routing"]["spare_holds"] == first["routing"]["spare_holds"]


def test_spare_hold_survives_unjudged_data_and_floor_precedes_long_margin():
    reset = NOW + timedelta(days=3)
    entry = win("glm:weekly", "glm", "spare", 50, resets=reset)
    entry.update(length=7 * 86400, projected_leftover=11, leftover_tolerance=10)
    first = evaluate(status(entry), cfg(), {}, NOW)
    entry["stale_error"] = "temporary failure"
    interrupted = evaluate(status(entry), cfg(), {}, NOW, previous=first.to_dict())
    assert interrupted.workers[0].verdict == "unknown"
    assert interrupted.spare_holds == first.spare_holds
    entry.pop("stale_error")
    entry.update(status="on_track", projected_leftover=8)
    recovered = evaluate(status(entry), cfg(), {}, NOW, previous=interrupted.to_dict())
    assert recovered.workers[0].verdict == "boost"
    entry.update(status="over", remaining=1,
                 exhausts_at=(reset - timedelta(minutes=119)).isoformat())
    assert evaluate(status(entry), cfg(), {}, NOW, previous=recovered.to_dict()).workers[0].reason == "below_floor"


@pytest.mark.parametrize("minutes, verdict, reason", [
    (121, "reserve", "over_rounding"), (120, "go", "on_track"), (None, "go", "on_track")])
def test_long_over_rounding(minutes, verdict, reason):
    """端数を見込むと尽きる長い窓は、リセット直前でなければ reserve。"""
    reset = NOW + timedelta(days=3)
    entry = win("claude:weekly", "claude", "on_track", 50, resets=reset)
    entry["length"] = 7 * 86400
    if minutes is not None:
        entry["cautious_exhausts_at"] = (reset - timedelta(minutes=minutes)).isoformat()
    result = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (result.verdict, result.reason) == (verdict, reason)
    if verdict == "reserve":
        assert result.exhausts_at == entry["cautious_exhausts_at"]
        assert "ペース超過の境界" in format_line(evaluate(status(entry), cfg(), {}, NOW), NOW, lang="ja")


def test_fable_follows_overall_weekly_rounding():
    """Fable 専用枠が余っていても、全体の週間枠が端数込みで尽きるなら reserve。"""
    reset = NOW + timedelta(days=3)
    overall = win("claude:weekly", "claude", "on_track", 90, resets=reset)
    overall["length"] = 7 * 86400
    overall["cautious_exhausts_at"] = (reset - timedelta(hours=8)).isoformat()
    fable = win("claude:weekly_fable", "claude", "spare", 94, resets=reset)
    fable["length"] = 7 * 86400
    settings = config_from_dict({"routing": {"enabled": True, "workers": {
        "fable": ["claude:weekly", "claude:weekly_fable"]}}}).routing
    result = evaluate(status(overall, fable), settings, {}, NOW).worker("fable")
    assert (result.verdict, result.reason) == ("reserve", "over_rounding")


def test_over_rounding_when_only_rounded_up_use_exceeds_pace_line():
    """used+1% だけがペース線 + margin を超える週間 (pacing のペース線補正):
    status は spare のままだが cautious_exhausts_at が付くので reserve。"""
    from quotacanvas.models import Sample, Window
    from quotacanvas.pacing import compute_pace

    start = NOW - timedelta(days=2)
    reset = start + timedelta(days=7)
    w = Window("claude", "weekly", "週間", 32.0, reset, timedelta(days=7))
    pace = compute_pace(
        w, [Sample("claude:weekly", NOW - timedelta(days=1), 27.0, reset)], NOW)
    assert pace.cautious_exhausts_at is not None
    entry = win("claude:weekly", "claude", pace.status.value, 68.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["cautious_exhausts_at"] = \
        pace.cautious_exhausts_at.isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("reserve", "over_rounding")
    assert worker.exhausts_at == entry["cautious_exhausts_at"]


# --- burst (直近 2 時間の勢いでリセット前に尽きる) -------------------------------


def test_burst_reserves_long_window_even_when_status_is_spare():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "spare", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    result = evaluate(status(entry), cfg(), {}, NOW)
    worker = result.workers[0]
    assert (worker.verdict, worker.reason) == ("reserve", "burst")
    assert worker.exhausts_at == entry["burst_exhausts_at"]
    line = format_line(result, NOW, "ja")
    assert "直近2時間の勢い" in line
    assert "枯渇見込み" in line


@pytest.mark.parametrize("burst", ["after_reset", "missing", "broken"])
def test_burst_outside_reset_or_unparseable_keeps_pace_verdict(burst):
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "spare", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    if burst == "after_reset":
        entry["burst_exhausts_at"] = (reset + timedelta(hours=1)).isoformat(timespec="seconds")
    elif burst == "broken":
        entry["burst_exhausts_at"] = "not-a-date"
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "spare")


def test_short_window_ignores_burst():
    reset = NOW + timedelta(hours=4)
    entry = win("glm:5h", "glm", "spare", 50.0, resets=reset)
    entry["length"] = 5 * 3600
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=1)).isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "spare")


def test_burst_precedes_over_near_reset():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "over", 50.0, resets=reset,
                exhausts=reset - timedelta(minutes=30))
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("reserve", "burst")
    assert worker.exhausts_at == entry["burst_exhausts_at"]


@pytest.mark.parametrize("pace,expected", [
    ("over", ("go", "over_near_reset")), ("spare", ("boost", "spare"))])
def test_burst_near_reset_is_not_burst(pace, expected):
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", pace, 50.0, resets=reset,
                exhausts=reset - timedelta(minutes=30) if pace == "over" else None)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (reset - timedelta(minutes=30)).isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == expected


def test_burst_ignores_fresh_window():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "fresh", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "fresh")


def test_burst_ignores_window_without_length():
    entry = win("grok:weekly", "grok", "spare", 50.0)
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "spare")


def test_burst_in_the_past_is_ignored():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "spare", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW - timedelta(hours=1)).isoformat(timespec="seconds")
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "spare")


def test_burst_hold_lasts_thirty_minutes_then_expires():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "spare", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    first = evaluate(status(entry), cfg(stale_minutes=60), {}, NOW)
    assert (first.workers[0].verdict, first.workers[0].reason) == ("reserve", "burst")
    assert first.burst_holds == {"grok:weekly": (NOW + timedelta(minutes=30)).isoformat()}
    assert first.burst_resets == {"grok:weekly": entry["resets_at"]}
    entry.pop("burst_exhausts_at")
    held = evaluate(status(entry), cfg(stale_minutes=60), {}, NOW + timedelta(minutes=29),
                    previous=first.to_dict())
    assert (held.workers[0].verdict, held.workers[0].reason) == ("reserve", "burst")
    assert held.burst_holds == first.burst_holds  # 保持由来の周回では期限を延ばさない
    expired = evaluate(status(entry), cfg(stale_minutes=60), {}, NOW + timedelta(minutes=31),
                       previous=held.to_dict())
    assert (expired.workers[0].verdict, expired.workers[0].reason) == ("boost", "spare")
    assert expired.burst_holds == {}


def test_burst_hold_is_dropped_when_reset_changes():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "spare", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    first = evaluate(status(entry), cfg(), {}, NOW)
    assert first.burst_holds
    entry.pop("burst_exhausts_at")
    entry["resets_at"] = (NOW + timedelta(days=5)).isoformat(timespec="seconds")
    changed = evaluate(status(entry), cfg(), {}, NOW, previous=first.to_dict())
    assert (changed.workers[0].verdict, changed.workers[0].reason) == ("boost", "spare")
    assert changed.burst_holds == {}


def test_burn_promotes_burst_to_boost():
    reset = NOW + timedelta(days=3)
    entry = win("grok:weekly", "grok", "spare", 50.0, resets=reset)
    entry["length"] = 7 * 86400
    entry["burst_exhausts_at"] = (NOW + timedelta(hours=2)).isoformat(timespec="seconds")
    result = evaluate(status(entry), cfg(), {"grok": NOW + timedelta(hours=1)}, NOW)
    worker = result.workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "burn")
    assert worker.burn_until is not None


def test_review_line_sorted_by_verdict_and_model_lines_unchanged():
    from quotacanvas.config import RoutingModel

    result = RoutingResult(workers=[
        WorkerResult("glm", "reserve", "over"),
        WorkerResult("grok", "boost", "spare"),
        WorkerResult("codex", "go", "on_track"),
        WorkerResult("gemini", "unknown", "missing"),
    ])
    models = {
        "r1": RoutingModel(["glm"], ["review"]),
        "r2": RoutingModel(["grok"], ["review"]),
        "r3": RoutingModel(["codex"], ["review"]),
        "r4": RoutingModel(["gemini"], ["review"]),
    }
    lines = gate.format_model_lines(models, result, "ja")
    # モデルの各行は台帳の順のまま
    assert [line.split(":", 1)[0] for line in lines[1:5]] == ["- r1", "- r2", "- r3", "- r4"]
    review = next(line for line in lines if line.startswith("review:"))
    # boost (r2) > go (r3) と unknown (r4) > reserve (r1)。同順位は台帳の順
    assert review.index("r2") < review.index("r3") < review.index("r4") < review.index("r1")


# --- リセット時刻を過ぎた窓はリセット済み ----------------------------------------


@pytest.mark.parametrize("pace,remaining", [("exhausted", 0.0), ("over", 30.0), ("spare", 2.0)])
def test_reset_passed_window_is_treated_as_reset(pace, remaining):
    # status.json がリセット前の値 (使い切り・超過・下限割れ) でも、リセット時刻を過ぎたら使える
    entry = win("codex:weekly", "codex", pace, remaining, resets=NOW - timedelta(minutes=1))
    entry["length"] = 7 * 24 * 3600
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "fresh")


def test_reset_exactly_now_is_treated_as_reset():
    entry = win("codex:weekly", "codex", "exhausted", 0.0, resets=NOW)
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.reason) == ("boost", "fresh")


def test_reset_passed_window_reports_reset_values():
    entry = win("codex:weekly", "codex", "exhausted", 0.0, resets=NOW - timedelta(minutes=14),
                exhausts=NOW - timedelta(days=1))
    entry["length"] = 7 * 24 * 3600
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.remaining, worker.status) == (100.0, "fresh")
    assert worker.exhausts_at is None
    assert parse_dt(worker.resets_at) == NOW - timedelta(minutes=14) + timedelta(days=7)


def test_reset_passed_window_without_length_has_unknown_next_reset():
    entry = win("codex:weekly", "codex", "exhausted", 0.0, resets=NOW - timedelta(minutes=1))
    worker = evaluate(status(entry), cfg(), {}, NOW).workers[0]
    assert (worker.verdict, worker.remaining, worker.resets_at) == ("boost", 100.0, None)


# --- ペース線より上なら boost にしない (2026-11-12) -----------------------------


def test_spare_above_pace_line_is_go_not_boost():
    """直近が落ち着いていて spare でも、使用率がペース線より上なら boost にしない。
    実例: Devin 週間枠 65% 使用・ペース線 59%・残り約 2.9 日で spare → boost だった。"""
    e = win("devin:weekly", "devin", "spare", 35.0)
    e["ideal_used"] = 59.0
    result = evaluate(status(e), cfg(workers={"swe2l": ["devin:*"]}), {}, NOW)
    w = result.worker("swe2l")
    assert (w.verdict, w.reason) == ("go", "ahead_of_pace")
    assert "ペース線より上" in format_line(result, NOW)
    # spare の保持 (次の周回でも boost を続ける) も作らない
    assert result.spare_holds == {}


def test_spare_below_pace_line_stays_boost():
    e = win("devin:weekly", "devin", "spare", 50.0)
    e["ideal_used"] = 59.0
    w = evaluate(status(e), cfg(workers={"swe2l": ["devin:*"]}), {}, NOW).worker("swe2l")
    assert (w.verdict, w.reason) == ("boost", "spare")


def test_spare_without_pace_line_is_unchanged():
    """ideal_used を書く前のエンジン (別の Mac のコピー) は従来どおり。"""
    w = evaluate(status(win("glm:5h", "glm", "spare", 30.0)), cfg(), {}, NOW).worker("glm")
    assert w.verdict == "boost"


def test_short_on_track_above_pace_line_is_go():
    e = win("glm:5h", "glm", "on_track", 40.0, resets=NOW + timedelta(hours=2))
    e["length"] = 5 * 3600
    e["ideal_used"] = 55.0
    w = evaluate(status(e), cfg(), {}, NOW).worker("glm")
    assert (w.verdict, w.reason) == ("go", "ahead_of_pace")


def test_window_item_carries_ideal_used():
    from quotacanvas.models import Pace, PaceStatus, ProviderUsage, Window
    from quotacanvas.status import _window_item

    w = Window("devin", "weekly", "週間", 65.0, NOW + timedelta(days=2.86), timedelta(days=7))
    pace = Pace(window=w, status=PaceStatus.SPARE, elapsed_fraction=0.59, ideal_used_percent=59.14,
                rate_per_day=7.8, projected_end_percent=87.0, exhausts_at=None,
                sustainable_per_day=12.0, adjust_percent=50.0)
    item = _window_item(ProviderUsage("devin", "Devin", [w], None, NOW), pace)
    assert item["ideal_used"] == 59.1


def test_off_providers_only_when_every_user_is_off():
    # grok を使うワーカーが全員監視のみなら grok は監視のみ。
    routing = cfg(workers={"grok": ["grok:*"], "hydrogen": ["gemini:*"]})
    assert gate.off_providers(routing, {"grok"}) == {"grok", "muse"}
    assert gate.off_providers(routing, set()) == {"muse"}
    assert gate.off_providers(routing, None) == {"muse"}


def test_off_providers_keeps_provider_with_a_live_worker():
    # 同じ provider を使うワーカーが 1 つでも生きていれば監視のみにしない。
    routing = cfg(workers={"grok": ["grok:*"], "grokfast": ["grok:*"]})
    assert gate.off_providers(routing, {"grok"}) == {"muse"}
    assert gate.off_providers(routing, {"grok", "grokfast"}) == {"grok", "muse"}


def test_off_providers_ignores_non_routing_providers():
    # ワーカー名が無い (既定ワーカー = provider 名) 場合も、設定に無い名前は
    # 既定ワーカーとして扱う。local 枠などの非 routing は入れない。
    routing = cfg(workers={})
    assert gate.off_providers(routing, {"grok"}) == {"grok", "muse"}
    assert gate.off_providers(routing, {"openrouter", "deepseek", "kimi"}) == {"muse"}
    # local 枠 (local:<名前>) は status.json のカードに出ないので対象外
    local = cfg(workers={"box": ["local:myserver"]})
    assert gate.off_providers(local, {"box"}) == {"muse"}


def test_auto_monitor_providers_match_non_recommendable_registry():
    # 振り分け対象のうち「今使う先」に出ない provider は自動で監視のみにする。
    from quotacanvas.providers import REGISTRY

    expected = {name for name, p in REGISTRY.items()
                if not p.recommendable and name not in gate.NON_ROUTING_PROVIDERS}
    assert gate.AUTO_MONITOR_PROVIDERS == expected


def test_off_providers_always_includes_muse_even_with_custom_workers():
    # [routing.workers] に muse が無くても、混在ワーカーがあっても、Muse は常に監視のみ
    routing = cfg(workers={"claude": ["claude:*"]})
    assert gate.off_providers(routing, None) == {"muse"}
    mixed = cfg(workers={"mix": ["muse:*", "claude:*"]})
    assert gate.off_providers(mixed, None) == {"muse"}
    assert gate.off_providers(mixed, {"mix"}) == {"muse", "claude"}


def test_auto_monitor_workers_only_muse_only_workers():
    specs = {"muse": [], "mix": ["muse:*", "claude:*"], "claude": ["claude:*"],
             "musefast": ["muse:daily"]}
    assert gate.auto_monitor_workers(specs) == {"muse", "musefast"}
    # 残高専用 provider の窓指定は evaluate と同じく無視して数える
    assert gate.auto_monitor_workers({"mix": ["muse:*", "openrouter:daily"]}) == {"mix"}
    assert gate.auto_monitor_workers({"only": ["openrouter:daily"]}) == set()
    # 前方一致指定 ("muse*") も Muse の窓に一致するので自動監視のみ
    assert gate.auto_monitor_workers({"pre": ["muse*"]}) == {"pre"}
    assert gate.auto_monitor_workers({"pre": ["muse*", "claude:*"]}) == set()
    assert gate.auto_monitor_workers({"pre": ["mus*"]}) == {"pre"}
    assert gate.auto_monitor_workers({"pre": ["c*"]}) == set()  # claude/codex に一致
    assert gate.auto_monitor_workers({"pre": ["*"]}) == set()


def test_effective_off_adds_auto_workers_and_keeps_stored_ones():
    data = status(win("muse:daily", "muse", "spare", 80.0), win("claude:weekly", "claude", "spare", 80.0))
    assert gate.effective_off(cfg(workers=None), {"grok"}, data) == {"grok", "muse"}
    # status が無ければ既定ワーカーが決まらないので、自動対象は出ない
    assert gate.effective_off(cfg(workers=None), None, None) == set()
    # [routing.workers] に Muse が無いなら足さない (ワーカーが存在しない)
    assert gate.effective_off(cfg(workers={"claude": ["claude:*"]}), None, data) == set()


def test_evaluate_muse_is_disabled_without_user_setting():
    data = status(win("muse:daily", "muse", "spare", 80.0))
    result = gate.evaluate(data, cfg(workers=None), {}, NOW, off=set())
    muse = [w for w in result.workers if w.name == "muse"]
    assert muse and muse[0].verdict == "stop" and muse[0].reason == "disabled"


# --- no_agent 制限と Gemini の通常判定 --------------------------------------


def test_no_agent_providers_is_empty():
    # Gemini のサブエージェント利用解禁後は、強制 stop の対象 provider は無い
    assert gate.NO_AGENT_PROVIDERS == frozenset()


def test_no_agent_workers_only_target_provider_workers(monkeypatch):
    # 仕組み自体は将来の制限用に残す。gemini を仮の対象にして判定内容を確認する。
    monkeypatch.setattr(gate, "NO_AGENT_PROVIDERS", frozenset(("gemini",)))
    specs = {"gemini": ["gemini:weekly", "gemini:5h"], "argon": ["gemini:argon"],
             "agclaude": ["gemini:claude", "gemini:claude_5h"],
             "mix": ["gemini:weekly", "claude:weekly"], "claude": ["claude:*"]}
    assert gate.no_agent_workers(specs) == {"gemini", "argon", "agclaude"}
    # 残高専用 provider の窓指定は evaluate と同じく無視して数える
    assert gate.no_agent_workers({"mix": ["gemini:*", "openrouter:daily"]}) == {"mix"}
    assert gate.no_agent_workers({"only": ["openrouter:daily"]}) == set()
    # 前方一致指定 ("gem*" / "gemini*") も gemini に解決される
    assert gate.no_agent_workers({"pre": ["gem*"]}) == {"pre"}
    assert gate.no_agent_workers({"pre": ["gemini*"]}) == {"pre"}
    assert gate.no_agent_workers({"pre": ["gemini*", "claude:*"]}) == set()
    assert gate.no_agent_workers({"pre": ["g*"]}) == set()  # glm / grok にも一致
    assert gate.no_agent_workers({"pre": ["*"]}) == set()
    # Muse だけのワーカーは no_agent ではなく auto_monitor の対象
    assert gate.no_agent_workers({"m": ["muse:*"]}) == set()


def test_no_agent_mechanism_forces_stop_with_display_data_kept(monkeypatch):
    monkeypatch.setattr(gate, "NO_AGENT_PROVIDERS", frozenset(("gemini",)))
    data = status(win("gemini:weekly", "gemini", "spare", 60.0),
                  win("claude:weekly", "claude", "spare", 60.0))
    result = evaluate(data, cfg(), {}, NOW)
    gemini = result.worker("gemini")
    assert (gemini.verdict, gemini.reason) == ("stop", "no_agent")
    assert gemini.remaining == 60.0 and gemini.status == "spare"
    assert gemini.windows == ["gemini:weekly"]
    assert (result.worker("claude").verdict, result.worker("claude").reason) == ("boost", "spare")


@pytest.mark.parametrize("case", ["stale", "error", "missing"])
def test_no_agent_mechanism_stops_even_when_unjudgeable(monkeypatch, case):
    monkeypatch.setattr(gate, "NO_AGENT_PROVIDERS", frozenset(("gemini",)))
    window = win("gemini:weekly", "gemini", "spare", 60.0,
                 fetched=NOW - timedelta(hours=2) if case == "stale" else NOW)
    data = status(*([] if case == "missing" else [window]),
                  errors=[{"provider": "gemini"}] if case == "error" else None)
    worker = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}), {}, NOW).worker("gemini")
    assert (worker.verdict, worker.reason) == ("stop", "no_agent")


def test_no_agent_worker_off_keeps_disabled_display(monkeypatch):
    monkeypatch.setattr(gate, "NO_AGENT_PROVIDERS", frozenset(("gemini",)))
    data = status(win("gemini:weekly", "gemini", "spare", 60.0))
    result = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}), {}, NOW,
                      off={"gemini"})
    worker = result.worker("gemini")
    assert (worker.verdict, worker.reason) == ("stop", "disabled")
    assert "監視のみ" in format_line(result, NOW, "ja")


def test_evaluate_stale_status_skips_default_no_agent_unless_model_names_it(monkeypatch):
    monkeypatch.setattr(gate, "NO_AGENT_PROVIDERS", frozenset(("gemini",)))
    data = status(win("claude:weekly", "claude", "spare", 60.0))
    result = evaluate(data, cfg(), {}, NOW, stale_status=True)
    assert result.worker("gemini") is None
    models = {"hydrogen": SimpleNamespace(workers=["gemini"])}
    result = evaluate(data, cfg(models=models), {}, NOW, stale_status=True)
    assert (result.worker("gemini").verdict, result.worker("gemini").reason) == ("stop", "no_agent")


@pytest.mark.parametrize("pace,remaining,expected", [
    ("spare", 60.0, ("boost", "spare")),
    ("on_track", 60.0, ("go", "on_track")),
    ("over", 60.0, ("reserve", "over")),
    ("exhausted", 0.0, ("stop", "exhausted")),
])
def test_gemini_uses_normal_quota_verdicts(pace, remaining, expected):
    worker = evaluate(status(win("gemini:weekly", "gemini", pace, remaining)),
                      cfg(), {}, NOW).worker("gemini")
    assert (worker.verdict, worker.reason) == expected


@pytest.mark.parametrize("case,expected_reason", [
    ("stale", "stale"), ("error", "error"), ("missing", "missing"),
])
def test_gemini_unjudgeable_is_fail_open(case, expected_reason):
    # 判定できないときは no_agent の stop にせず、通常どおり unknown (fail-open)
    window = win("gemini:weekly", "gemini", "spare", 60.0,
                 fetched=NOW - timedelta(hours=2) if case == "stale" else NOW)
    data = status(*([] if case == "missing" else [window]),
                  errors=[{"provider": "gemini"}] if case == "error" else None)
    worker = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}), {}, NOW).worker("gemini")
    assert (worker.verdict, worker.reason) == ("unknown", expected_reason)


def test_gemini_worker_off_keeps_disabled_display():
    # 利用解禁後も、利用者が off にしたワーカーは監視のみのまま
    data = status(win("gemini:weekly", "gemini", "spare", 60.0))
    result = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}), {}, NOW,
                      off={"gemini"})
    worker = result.worker("gemini")
    assert (worker.verdict, worker.reason) == ("stop", "disabled")
    assert "監視のみ" in format_line(result, NOW, "ja")


def test_gemini_burn_promotes_go_to_boost():
    data = status(win("gemini:weekly", "gemini", "on_track", 50.0))
    result = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}),
                      {"gemini": NOW + timedelta(hours=1)}, NOW)
    worker = result.worker("gemini")
    assert (worker.verdict, worker.reason) == ("boost", "burn")
    assert worker.burn_until is not None
    line = format_line(result, NOW, "ja")
    assert line.startswith("quota: gemini=boost(50%,使い切り~")


def test_line_treats_gemini_normally_in_both_languages():
    data = status(win("gemini:weekly", "gemini", "spare", 60.0))
    result = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}), {}, NOW)
    for lang in ("ja", "en"):
        line = format_line(result, NOW, lang)
        assert "gemini=boost(60%" in line
        assert "AI利用不可" not in line and "not for AI agents" not in line


def test_model_lines_use_gemini_normal_verdict():
    from quotacanvas.config import RoutingModel

    data = status(win("gemini:weekly", "gemini", "spare", 60.0),
                  win("claude:weekly", "claude", "spare", 60.0))
    result = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"],
                                         "claude": ["claude:weekly"]}), {}, NOW)
    models = {"hydrogen": RoutingModel(["gemini"], ["impl"]),
              "other": RoutingModel(["claude"], ["review"])}
    lines = gate.format_model_lines(models, result, "ja")
    hydrogen = next(line for line in lines if line.startswith("- hydrogen"))
    assert "hydrogen: boost" in hydrogen and "gemini=boost" in hydrogen
    other = next(line for line in lines if line.startswith("- other"))
    assert "other: boost" in other and "claude=boost" in other


def test_evaluate_default_gemini_absent_without_windows_or_status():
    """workers 未指定で status に gemini の窓もエラーも無ければ (status が無くても)
    gemini は結果に入らない。モデル行は unknown (?[gemini=?]) のまま。"""
    for data in (status(win("claude:weekly", "claude", "spare", 60.0)), None):
        assert evaluate(data, cfg(), {}, NOW).worker("gemini") is None
    from quotacanvas.config import RoutingModel

    result = evaluate(status(win("claude:weekly", "claude", "spare", 60.0)), cfg(), {}, NOW)
    models = {"hydrogen": RoutingModel(["gemini"], ["impl"])}
    line = next(l for l in gate.format_model_lines(models, result) if l.startswith("- hydrogen"))
    assert "- hydrogen: ?[gemini=?]" in line
    # 窓があるときは通常の残量判定に入る
    worker = evaluate(status(win("gemini:weekly", "gemini", "spare", 63.0)), cfg(), {}, NOW) \
        .worker("gemini")
    assert (worker.verdict, worker.reason, worker.remaining) == ("boost", "spare", 63.0)


def test_evaluate_explicit_workers_do_not_add_default_gemini():
    """[routing.workers] の明示設定があるときは、設定に無い gemini は足さない。
    argon のような gemini だけの明示ワーカーも、窓が無ければ通常どおり unknown。"""
    data = status(win("claude:weekly", "claude", "spare", 60.0))
    result = evaluate(data, cfg(workers={"claude": ["claude:weekly"]}), {}, NOW)
    assert [w.name for w in result.workers] == ["claude"]
    result = evaluate(data, cfg(workers={"argon": ["gemini:argon"]}), {}, NOW)
    argon = result.worker("argon")
    assert (argon.verdict, argon.reason) == ("unknown", "missing")
    assert result.worker("gemini") is None


def test_explicit_gemini_config_content_uses_data_sources_normally():
    """同名の明示設定 (gemini = ["claude:*"]) は中身の窓で通常判定する。
    gemini の窓だけを束ねても no_agent にはしない。"""
    data = status(win("claude:weekly", "claude", "spare", 60.0),
                  win("gemini:weekly", "gemini", "spare", 60.0))
    worker = evaluate(data, cfg(workers={"gemini": ["claude:weekly"]}), {}, NOW).worker("gemini")
    assert (worker.verdict, worker.reason) == ("boost", "spare")
    worker = evaluate(data, cfg(workers={"gemini": ["gemini:weekly"]}), {}, NOW).worker("gemini")
    assert (worker.verdict, worker.reason) == ("boost", "spare")
    worker = evaluate(data, cfg(workers={"gemini": ["gemini:weekly", "claude:weekly"]}),
                      {}, NOW).worker("gemini")
    assert worker.verdict == "boost" and worker.reason != "no_agent"


def test_check_message_no_agent_reason_both_languages():
    worker = WorkerResult("blocked", "stop", "no_agent", stale=True)
    assert gate.check_message(worker, NOW, "ja") == \
        "quota-canvas: blocked=stop（AI利用不可・他の AI エージェントには使わせない）。QUOTA_GATE_FORCE=1 で無視"
    assert gate.check_message(worker, NOW, "en") == \
        "quota-canvas: blocked=stop (not for AI agents; never assign work to it). Set QUOTA_GATE_FORCE=1 to ignore"


def test_vanished_window_of_live_provider_is_ignored():
    # プラン変更で opencode:5h が無くなっても、同じ provider の残った窓で判定する
    data = status(win("opencode:weekly", "opencode", "spare", 40.0),
                  win("opencode:30d", "opencode", "spare", 30.0))
    result = evaluate(data, cfg(workers={"opencode": ["opencode:5h", "opencode:weekly",
                                                      "opencode:30d"]}), {}, NOW)
    w = result.workers[0]
    assert w.verdict == "boost" and w.reason != "missing"
    assert w.windows == ["opencode:weekly", "opencode:30d"]


def test_missing_window_of_other_provider_still_missing():
    # 別 provider の名指しの窓が無いときは、残りが取れていても missing のまま
    data = status(win("claude:weekly", "claude", "spare", 40.0))
    result = evaluate(data, cfg(workers={"fable": ["claude:weekly", "fable:weekly"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "missing")


def test_vanished_window_with_unlisted_sibling_stays_missing():
    # 5h が消え、指定外の 6h が出てきたら付け替えかもしれないので missing のまま
    data = status(win("codex:weekly", "codex", "spare", 80),
                  win("codex:6h", "codex", "exhausted", 100))
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly", "codex:5h"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "missing")


def test_mixed_file_and_api_patterns_check_api_staleness():
    # 判定専用の窓と API 窓の混在指定で API の窓が欠けても、前回値なら stale
    old = NOW - timedelta(hours=2)
    data = status(win("devin:free", "devin", "spare", 100.0),
                  win("devin:weekly", "devin", "spare", 80.0, fetched=old))
    result = evaluate(data, cfg(workers={"swe2": ["devin:free", "devin:1d", "devin:weekly"]}),
                      {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "stale")


def test_named_routing_only_window_missing_stays_missing():
    # 判定専用の窓を名指ししたのに無ければ、API の窓が取れていても missing
    data = status(win("devin:weekly", "devin", "spare", 80.0))
    result = evaluate(data, cfg(workers={"swe2": ["devin:free", "devin:weekly"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "missing")


def test_legacy_cards_status_does_not_tolerate_vanished_window():
    # windows の無い旧形式は表示用 cards で代用するので、隠した窓と区別できない
    data = status(win("codex:weekly", "codex", "spare", 80))
    data["cards"] = data.pop("windows")
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly", "codex:5h"]}), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ("unknown", "missing")


@pytest.mark.parametrize("days,lang,label", [
    (1, "ja", "·期限間近~"), (7, "ja", "·期限間近~"),
    (8, "ja", "·期限~"), (1, "en", " · expiring ~"),
    (7, "en", " · expiring ~"), (8, "en", " · exp ~"),
])
def test_reset_credit_expiry_display(days, lang, label):
    expiry = NOW + timedelta(days=days)
    worker = WorkerResult("codex", "boost", "on_track", remaining=50, provider="codex",
                          burn_until=(NOW.replace(hour=23, minute=59)).isoformat())
    result = RoutingResult(workers=[worker], reset_credits={"codex": 2},
                           reset_credit_expires={"codex": expiry.isoformat()})
    line = gate.format_worker_segments(result, NOW, lang)
    assert label + gate.fmt_reset(expiry, NOW) in line
    assert line.count(")") == 1
    assert ("使い切り~" if lang == "ja" else "burn ~") in line.split(")")[0]


def test_reset_credit_earliest_valid_and_unknown_expiry():
    early = NOW + timedelta(days=3)
    data = status(win("codex:weekly", "codex", "on_track", 50), credits={
        "codex": [{"expires_at": (NOW + timedelta(days=8)).isoformat()},
                  {"expires_at": early.isoformat()}, {"expires_at": NOW.isoformat()},
                  {"expires_at": None}, {"expires_at": "invalid"}],
        "glm": [{"expires_at": None}],
        "grok": [{"expires_at": NOW.isoformat()}],
    })
    result = evaluate(data, cfg(), {}, NOW)
    assert result.reset_credits == {"codex": 4, "glm": 1}
    assert result.reset_credit_expires == {"codex": early.isoformat()}
    assert result.to_dict()["reset_credit_expires"] == result.reset_credit_expires
    unknown = RoutingResult(workers=[WorkerResult("glm", "go", "on_track", provider="glm")],
                            reset_credits={"glm": 1})
    assert "リセット権1)" in gate.format_worker_segments(unknown, NOW, "ja")


def test_burn_providers_defaults_and_explicit_workers():
    assert gate.burn_providers(cfg(), None) == set()
    assert gate.burn_providers(cfg(), {"codex": NOW + timedelta(days=1), "muse": NOW + timedelta(days=1),
                                      "openrouter": NOW + timedelta(days=1), "bad:name": NOW + timedelta(days=1)}, NOW) == {"codex"}
    routing = cfg(workers={"first": ["grok:*"], "second": ["grok:weekly"],
                           "box": ["local:server"], "mixed": ["local:server", "claude:*"],
                           "balance": ["deepseek:*"], "monitor": ["muse:*"]})
    assert gate.burn_providers(routing, {"first", "box", "balance", "monitor"}) == {"grok"}
    assert gate.burn_providers(routing, {"second", "mixed"}) == {"grok", "claude"}
    assert gate.burn_providers(routing, {"unconfigured"}) == set()


def test_burn_providers_filters_mapping_expiry():
    future = NOW + timedelta(hours=1)
    burn = {"codex": future, "claude": future.isoformat(), "grok": NOW,
            "glm": NOW - timedelta(seconds=1), "gemini": None,
            "devin": "invalid", "opencode": 42}
    assert gate.burn_providers(cfg(), burn, NOW) == {"codex", "claude"}
    assert gate.burn_providers(cfg(), "codex", NOW) == set()
    assert gate.burn_providers(cfg(), {"codex": future.replace(tzinfo=None)},
                               gate.to_local(future.replace(tzinfo=None)) - timedelta(seconds=1)) == {"codex"}


def test_burn_providers_accounts_and_globs():
    routing = cfg(workers={"accounts": ["opencode@work:*", "deepseek@work:*", "muse@work:*"],
                           "glob": ["grok*", "unknown*"]})
    assert gate.burn_providers(routing, {"accounts", "glob"}, NOW) == {"opencode@work", "grok"}


def test_reset_credit_expiry_just_after_seven_days():
    expiry = NOW + timedelta(days=7, seconds=1)
    result = RoutingResult(workers=[WorkerResult("codex", "go", "on_track", provider="codex")],
                           reset_credits={"codex": 1},
                           reset_credit_expires={"codex": expiry.isoformat()})
    line = gate.format_worker_segments(result, NOW, "ja")
    assert "·期限~" in line
    assert "·期限間近~" not in line


def test_reset_credit_earliest_mixed_timezones():
    data = status(credits={"codex": [{"expires_at": "2026-10-27T10:00:00Z"},
                                     {"expires_at": "2026-10-27T12:00:00+09:00"}]})
    result = evaluate(data, cfg(), {}, NOW)
    assert result.reset_credit_expires["codex"] == "2026-10-27T12:00:00+09:00"


def test_representative_window_is_serialized():
    w = win("glm:weekly", "glm", "over", 20)
    result = evaluate(status(w), cfg(workers={"glm": ["glm:*"]}), {}, NOW)
    worker = result.worker("glm")
    assert worker.window == "glm:weekly"
    assert worker.to_dict()["window"] == "glm:weekly"
    assert evaluate(status(), cfg(workers={"glm": ["glm:*"]}), {}, NOW).worker("glm").window is None
    assert evaluate(status(w), cfg(workers={"glm": ["glm:*"]}), {}, NOW, off={"glm"}).worker("glm").window == "glm:weekly"


@pytest.mark.parametrize("disabled", [False, True])
def test_representative_non_string_window_id_is_not_serialized(monkeypatch, disabled):
    original = gate._pick_worker

    def pick(*args, **kwargs):
        picked, slack = original(*args, **kwargs)
        entry, verdict, reason = picked
        return (dict(entry, id=123), verdict, reason), slack

    monkeypatch.setattr(gate, "_pick_worker", pick)
    w = win("glm:weekly", "glm", "spare", 60)
    worker = evaluate(status(w), cfg(workers={"glm": ["glm:*"]}), {}, NOW,
                      off={"glm"} if disabled else set()).worker("glm")
    assert worker.window is None
    assert worker.to_dict()["window"] is None


def test_burn_until_reset_storage_and_display(tmp_path):
    path = tmp_path / "burn.json"
    gate.store_burn(path, "glm", gate.BURN_UNTIL_RESET, NOW)
    gate.store_burn(path, "codex", NOW + timedelta(days=3), NOW)
    burn = gate.load_burn(path, NOW)
    assert burn["glm"] == gate.BURN_UNTIL_RESET
    config = cfg(workers={"glm": ["glm:5h"]})
    assert gate.burn_providers(config, {"glm": None}, NOW) == set()
    assert gate.burn_providers(config, {"glm": gate.BURN_UNTIL_RESET}, NOW) == {"glm"}
    result = evaluate(status(win("glm:5h", "glm", "on_track", 50)), config, burn, NOW)
    assert result.workers[0].burn_until == gate.BURN_UNTIL_RESET
    assert "使い切り" in format_line(result, NOW, "ja")


@pytest.mark.parametrize("minutes,stale,estimated,expected", [
    (31, False, False, True), (5, False, False, False),
    (31, True, False, False), (31, False, True, False),
])
def test_burn_reset_shift_requires_fresh_measured_window(minutes, stale, estimated, expected):
    until = NOW + timedelta(days=2)
    entry = win("glm:5h", "glm", "on_track", 50, resets=until + timedelta(minutes=minutes))
    if stale:
        entry["stale_error"] = "unavailable"
    if estimated:
        entry["reset_estimated"] = True
    data = status(entry)
    config = cfg(workers={"glm": ["glm:5h"]})
    burn = {"glm": gate.BurnTarget(until, "glm:5h")}
    assert ("glm" in gate.reset_expired_burns(data, config, burn, NOW)) is expected
    worker = evaluate(data, config, burn, NOW).worker("glm")
    if not stale:
        assert (worker.burn_until is None) is expected


def test_explicit_deadline_survives_later_weekly_reset():
    config = cfg(workers={"codex": ["codex:weekly"]})
    data = status(win("codex:weekly", "codex", "on_track", 50, resets=NOW + timedelta(days=3)))
    deadline = NOW + timedelta(hours=6)
    burn = {"codex": deadline}
    assert not gate.reset_expired_burns(data, config, burn, NOW)
    assert evaluate(data, config, burn, NOW).worker("codex").burn_until == gate.burn_value(deadline)
    assert gate.burn_value(gate.BurnTarget(deadline)) == gate.burn_value(deadline)


def test_burn_tracks_original_window_even_when_representative_changes():
    config = cfg(workers={"glm": ["glm:5h", "glm:weekly"]})
    reset = NOW + timedelta(hours=5)
    five = win("glm:5h", "glm", "over", 20, resets=reset)
    week = win("glm:weekly", "glm", "on_track", 80, resets=NOW + timedelta(days=3))
    target = gate.default_burn_until(status(five, week), config, "glm", NOW)
    assert target == gate.BurnTarget(gate.to_local(reset), "glm:5h")
    five["status"], five["remaining"] = "on_track", 80
    week["status"], week["remaining"] = "over", 20
    data = status(five, week)
    assert evaluate(data, config, {"glm": target}, NOW).worker("glm").window == "glm:weekly"
    assert not gate.reset_expired_burns(data, config, {"glm": target}, NOW)
    assert evaluate(data, config, {"glm": target}, NOW).worker("glm").burn_until
    five["resets_at"] = (reset + timedelta(minutes=31)).isoformat()
    assert gate.reset_expired_burns(data, config, {"glm": target}, NOW) == {"glm"}
    assert evaluate(data, config, {"glm": target}, NOW).worker("glm").burn_until is None


def test_reconcile_preserves_concurrent_changes(tmp_path, monkeypatch):
    path = tmp_path / "burn.json"
    monkeypatch.setattr(gate, "BURN_PATH", path)
    old = gate.BurnTarget(NOW + timedelta(hours=2), "glm:5h")
    new = NOW + timedelta(hours=3)
    gate.store_burn(path, "glm", old, NOW)
    gate.store_burn(path, "glm", new, NOW)
    assert gate.reconcile_burn(path, {"glm": old}, {"glm": old}, NOW)["glm"] == gate.to_local(new)
    gate.clear_burn(path, "glm", NOW)
    assert gate.reconcile_burn(path, {"glm": old}, {"glm": old}, NOW) == {}
    gate.store_burn(path, "glm", gate.BURN_UNTIL_RESET, NOW)
    assert gate.reconcile_burn(path, {}, {"glm": old}, NOW)["glm"] == gate.BurnTarget(gate.to_local(old.until), old.window)


def test_burn_value_converts_utc_to_local(monkeypatch):
    monkeypatch.setattr(gate, "to_local", lambda dt: dt.astimezone(timezone(timedelta(hours=9))))
    assert gate.burn_value(NOW).endswith("+09:00")
    data = status(win("codex:weekly", "codex", "on_track", 50))
    result = evaluate(data, cfg(workers={"codex": ["codex:weekly"]}), {"codex": NOW + timedelta(hours=1)}, NOW)
    assert result.worker("codex").burn_until.endswith("+09:00")


@pytest.mark.parametrize("value", [None, 42, "invalid", {}, {"until": "invalid", "window": "glm:5h"}])
def test_store_burn_rejects_invalid_targets(tmp_path, value):
    with pytest.raises(ValueError):
        gate.store_burn(tmp_path / "burn.json", "glm", value, NOW)


def test_credits_do_not_hide_another_stopped_window():
    weekly = win('codex:weekly', 'codex', 'exhausted', 0)
    short = win('codex:5h', 'codex', 'spare', 4, resets=NOW + timedelta(hours=1))
    short['length'] = 5 * 3600
    result = evaluate(status(weekly, short, balances=balance()),
                      cfg(workers={'codex': ['codex:weekly', 'codex:5h']}, use_credits=['codex']), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == ('stop', 'below_floor')


def test_invalid_window_does_not_hide_other_worker_stop():
    good = win('codex:weekly', 'codex', 'exhausted', 0)
    bad = win('glm:5h', 'glm', 'spare', 50)
    bad['length'] = 1e300
    bad['resets_at'] = (NOW - timedelta(hours=1)).isoformat()
    result = evaluate(status(good, bad), cfg(workers={'codex': ['codex:weekly'], 'glm': ['glm:5h']}), {}, NOW)
    assert [(w.name, w.verdict) for w in result.workers] == [('codex', 'stop'), ('glm', 'unknown')]


def test_load_status_rejects_fifo(tmp_path):
    import os
    path = tmp_path / 'status'
    os.mkfifo(path)
    assert gate.load_status(path, now=NOW) == ('stale', None, 'unreadable')


def test_config_rejects_unrepresentable_float():
    with pytest.raises(ConfigError):
        config_from_dict({'routing': {'floor_hours': 10 ** 400}}, Path('config.toml'))


@pytest.mark.parametrize('balances, expected', [
    (balance('codex'), ('stop', 'exhausted')),
    (balance('codex') + balance('glm'), ('go', 'credits')),
    (balance('codex') + balance('glm', stale_error='offline'), ('stop', 'exhausted')),
])
def test_credit_stops_are_checked_against_each_provider(balances, expected):
    data = status(win('codex:weekly', 'codex', 'exhausted', 0),
                  win('glm:5h', 'glm', 'exhausted', 0), balances=balances)
    result = evaluate(data, cfg(workers={'mix': ['codex:weekly', 'glm:5h']},
                                use_credits=['codex', 'glm']), {}, NOW)
    assert (result.workers[0].verdict, result.workers[0].reason) == expected


@pytest.mark.parametrize('first', [True, False])
def test_bad_provider_only_affects_its_window(first):
    good = win('codex:weekly', 'codex', 'exhausted', 0)
    bad = win('glm:5h', 'glm', 'spare', 50)
    bad['provider'] = []
    data = status(*( [bad, good] if first else [good, bad] ))
    result = evaluate(data, cfg(workers={'codex': ['codex:weekly'], 'glm': ['glm:5h']}), {}, NOW)
    assert [(w.name, w.verdict) for w in result.workers] == [('codex', 'stop'), ('glm', 'unknown')]


def test_load_status_size_limit(tmp_path, monkeypatch):
    path = tmp_path / 'status'
    raw = json.dumps({'updated_at': NOW.isoformat()})
    path.write_text(raw)
    monkeypatch.setattr(gate, 'STATUS_MAX_BYTES', len(raw))
    assert gate.load_status(path, now=NOW)[0] == 'ok'
    path.write_text(raw + ' ')
    assert gate.load_status(path, now=NOW) == ('stale', None, 'unreadable')


def test_saved_synthetic_usage_matches_routing_check(tmp_path, monkeypatch, capsys):
    from quotacanvas import cli
    from quotacanvas.models import ProviderUsage, Window
    from quotacanvas.pacing import compute_pace
    from quotacanvas.status import write_status
    path = tmp_path / 'status.json'
    monkeypatch.setattr(cli, 'STATUS_PATH', path)
    monkeypatch.setattr(cli, 'write_status', lambda payload: write_status(payload, path))
    monkeypatch.setattr(gate, 'BURN_PATH', tmp_path / 'burn.json')
    monkeypatch.setattr(gate, 'OFF_PATH', tmp_path / 'off.json')
    monkeypatch.setattr(gate, 'now_local', lambda: NOW)
    window = Window('codex', 'weekly', 'Weekly', 100.0, NOW + timedelta(days=3), timedelta(days=7))
    usage = ProviderUsage('codex', 'Codex', [window], None, NOW)
    pace = compute_pace(window, [], NOW)
    settings = _engine_cfg(tmp_path, '[routing]\nenabled = true\n')
    cli._write_app_files(settings, [(usage, pace)], [usage], NOW, None)
    state, saved, _ = gate.load_status(path, now=NOW)
    assert state == 'ok'
    saved_worker = next(w for w in saved['routing']['workers'] if w['name'] == 'codex')
    args = SimpleNamespace(name='codex', json=True, status=path, fallback_status=None)
    assert cli._cmd_routing_check(args, settings) == 3
    checked = json.loads(capsys.readouterr().out)
    assert (checked['verdict'], checked['reason'], checked['windows']) == (
        saved_worker['verdict'], saved_worker['reason'], ['codex:weekly'])


def test_fifo_primary_uses_fallback(tmp_path, monkeypatch):
    import os
    from quotacanvas import cli
    primary = tmp_path / 'primary'
    fallback = tmp_path / 'fallback'
    os.mkfifo(primary)
    fallback.write_text(json.dumps(status(win('codex:weekly', 'codex', 'exhausted', 0))))
    monkeypatch.setattr(gate, 'now_local', lambda: NOW)
    settings = _engine_cfg(tmp_path, '[routing]\nenabled = true\n')
    args = SimpleNamespace(status=primary, fallback_status=fallback)
    state, data, _, selected = cli._load_gate_status(args, settings)
    assert state == 'ok' and selected == fallback
    assert data['windows'][0]['id'] == 'codex:weekly'


def _write_status_json(path, payload):
    path.write_text(json.dumps(payload))
    return path


_SPARE_WINDOW = win('codex:weekly', 'codex', 'spare', 50)


def _spare_status(**kw):
    return status(_SPARE_WINDOW, **kw)


@pytest.mark.parametrize('via_env', [False, True])
def test_first_fetch_empty_primary_uses_fresh_fallback_for_pick(
        tmp_path, monkeypatch, capsys, via_env):
    from quotacanvas import cli
    from quotacanvas.status import build_status
    settings = _engine_cfg(
        tmp_path, '[routing]\nenabled = true\n[routing.models.first]\n'
        'workers = ["codex"]\nroles = ["review"]\n'
        '[routing.prefer]\ngroup = ["first"]\n')
    primary = _write_status_json(tmp_path / 'primary', build_status(settings, [], [], NOW))
    fallback = _write_status_json(tmp_path / 'fallback', _spare_status())
    monkeypatch.setattr(gate, 'now_local', lambda: NOW)
    monkeypatch.setattr(gate, 'BURN_PATH', tmp_path / 'burn.json')
    monkeypatch.setattr(gate, 'OFF_PATH', tmp_path / 'off.json')
    if via_env:
        monkeypatch.setenv('QUOTA_STATUS_FALLBACK', str(fallback))
    else:
        monkeypatch.delenv('QUOTA_STATUS_FALLBACK', raising=False)
    args = SimpleNamespace(status=primary, group='group',
                           fallback_status=None if via_env else fallback)
    state, data, _, selected = cli._load_gate_status(args, settings)
    assert state == 'ok' and selected == fallback
    assert [w['id'] for w in data['windows']] == ['codex:weekly']
    assert cli._cmd_routing_pick(args, settings) == 0
    assert capsys.readouterr().out == 'first\n'


@pytest.mark.parametrize(('changes', 'all_off', 'fallback_kind'), [
    ({'windows': [_SPARE_WINDOW]}, False, 'spare'),
    ({'windows': [win('codex:weekly', 'codex', 'exhausted', 0)]}, False, 'spare'),
    ({'windows': None, 'cards': [_SPARE_WINDOW]}, False, 'spare'),
    ({'windows': None}, False, 'spare'),
    ({'paused': True}, False, 'spare'),
    ({'provider_fetches': {'codex': {'fetched_at': None}}}, False, 'spare'),
    ({'provider_fetches': {}}, False, 'spare'),
    ({'errors': [{'provider': 'codex', 'name': 'Codex', 'error': 'offline'}]}, False, 'spare'),
    ({'cards': [_SPARE_WINDOW]}, False, 'spare'),
    ({'balances': balance('codex')}, False, 'spare'),
    ({'reset_credits': {'codex': [{'title': 'x'}]}}, False, 'spare'),
    ({}, True, 'spare'),
    ({}, False, 'none'),
    ({}, False, 'old'),
    ({}, False, 'empty'),
])
def test_non_empty_primary_or_unusable_fallback_keeps_primary(
        tmp_path, monkeypatch, changes, all_off, fallback_kind):
    from quotacanvas import cli
    from quotacanvas.config import PROVIDERS
    settings = _engine_cfg(tmp_path, '[routing]\nenabled = true\n')
    for name in (PROVIDERS if all_off else ()):
        setattr(settings.providers, name, False)
    data = {'updated_at': NOW.isoformat(timespec='seconds'), 'paused': False,
            'cards': [], 'windows': [], 'balances': [], 'errors': []}
    for key, value in changes.items():
        if value is None:
            data.pop(key)
        else:
            data[key] = value
    primary = _write_status_json(tmp_path / 'primary', data)
    args = SimpleNamespace(status=primary)
    if fallback_kind != 'none':
        payload = {
            'spare': _spare_status(),
            'old': _spare_status(updated=NOW - timedelta(
                minutes=settings.routing.stale_minutes + 1)),
            'empty': status(),
        }[fallback_kind]
        args.fallback_status = _write_status_json(tmp_path / 'fallback', payload)
    monkeypatch.setattr(gate, 'now_local', lambda: NOW)
    monkeypatch.delenv('QUOTA_STATUS_FALLBACK', raising=False)
    state, saved, detail, selected = cli._load_gate_status(args, settings)
    assert state == 'ok' and selected == primary and detail == ''
    assert saved == data


@pytest.mark.parametrize('first', [True, False])
def test_check_keeps_unrelated_stop_with_bad_window(tmp_path, monkeypatch, capsys, first):
    from quotacanvas import cli
    good = win('codex:weekly', 'codex', 'exhausted', 0)
    bad = win('glm:5h', 'glm', 'spare', 50)
    bad['provider'] = []
    path = tmp_path / 'status.json'
    path.write_text(json.dumps(status(*([bad, good] if first else [good, bad]))))
    monkeypatch.setattr(gate, 'now_local', lambda: NOW)
    monkeypatch.setattr(gate, 'BURN_PATH', tmp_path / 'burn.json')
    monkeypatch.setattr(gate, 'OFF_PATH', tmp_path / 'off.json')
    settings = _engine_cfg(tmp_path, '[routing]\nenabled = true\n[routing.workers]\ncodex = ["codex:weekly"]\nglm = ["glm:5h"]\n')
    args = SimpleNamespace(name='codex', json=True, status=path, fallback_status=None)
    assert cli._cmd_routing_check(args, settings) == 3
    assert json.loads(capsys.readouterr().out)['verdict'] == 'stop'


def test_off_glob_resolves_available_accounts_and_shared_workers():
    routing = cfg(workers={"first": ["opencode*"], "second": ["opencode@work:*"]})
    available = {"opencode", "opencode@work"}
    assert gate.off_providers(routing, {"first"}, available) == {"muse", "opencode"}
    assert gate.off_providers(routing, {"first", "second"}, available) == {"muse", "opencode", "opencode@work"}


def test_parse_until_resolves_dst_in_regional_zone(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("America/New_York")
    spring = datetime(2026, 3, 8, 6, 0, tzinfo=timezone.utc)
    assert gate.parse_until("02:30", spring) == datetime(2026, 3, 8, 3, 30, tzinfo=zone)
    fall = datetime(2026, 11, 1, 4, 0, tzinfo=timezone.utc)
    result = gate.parse_until("01:30", fall)
    assert result.utcoffset() == timedelta(hours=-4) and result.fold == 0


def test_parse_until_crosses_dst_and_preserves_explicit_offset(monkeypatch):
    monkeypatch.setenv('TZ', 'America/New_York')
    before = datetime(2026, 3, 7, 23, 0, tzinfo=timezone(timedelta(hours=-5)))
    result = gate.parse_until('03:00', before)
    assert result.isoformat() == '2026-03-08T03:00:00-04:00'
    before = datetime(2026, 10, 31, 23, 0, tzinfo=timezone(timedelta(hours=-4)))
    result = gate.parse_until('02:30', before)
    assert result.isoformat() == '2026-11-01T02:30:00-05:00'
    assert gate.parse_until('2026-11-02T02:30:00+02:00', before) == datetime(2026, 11, 2, 2, 30, tzinfo=timezone(timedelta(hours=2)))


def test_burn_glob_resolves_available_account():
    routing = cfg(workers={'main': ['opencode*']})
    assert gate.burn_providers(routing, {'main'}, NOW, {'opencode@work'}) == {'opencode', 'opencode@work'}


@pytest.mark.parametrize('failure', [FileNotFoundError('missing localtime'), ValueError('invalid zone')])
def test_parse_until_falls_back_when_regional_zone_unavailable(monkeypatch, failure):
    from quotacanvas import pacing
    def fail():
        raise failure
    monkeypatch.setattr(pacing, '_local_zone', fail)
    now = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
    result = gate.parse_until('18:00', now)
    assert result is not None and result > now
    assert (result.hour, result.minute) == (18, 0)
    assert result.utcoffset() == now.astimezone().utcoffset()


def test_parse_until_posix_tz_does_not_raise(monkeypatch):
    monkeypatch.setenv('TZ', 'JST-9')
    assert gate.parse_until('18:00', datetime(2026, 6, 1, 12, tzinfo=timezone.utc)) is not None


def test_preferred_models_order_and_filters():
    from quotacanvas.config import RoutingModel

    names = ["tie2", "tie1", "later", "no_reset", "less", "no_slack", "reserve", "boost",
             "stopped", "unknown", "disabled", "missing", "combined"]
    models = {name: RoutingModel([name], ["impl"]) for name in names if name != "missing"}
    models["disabled"].enabled = False
    models["combined"].workers = ["tie1", "less"]
    result = RoutingResult(workers=[
        WorkerResult("tie1", "go", "", slack=10, resets_at="2026-01-01T01:00:00Z"),
        WorkerResult("tie2", "go", "", slack=10, resets_at="2026-01-01T01:00:00Z"),
        WorkerResult("later", "go", "", slack=10, resets_at="2026-01-01T02:00:00Z"),
        WorkerResult("no_reset", "go", "", slack=10),
        WorkerResult("less", "go", "", slack=3),
        WorkerResult("no_slack", "go", ""),
        WorkerResult("reserve", "reserve", "", slack=99),
        WorkerResult("boost", "boost", "", slack=-5),
        WorkerResult("stopped", "stop", ""),
        WorkerResult("unknown", "unknown", ""),
        WorkerResult("disabled", "boost", ""),
    ])
    choices = gate.preferred_models(names, models, result)
    assert [item.name for item in choices] == ["boost", "tie2", "tie1", "later", "no_reset", "combined", "less", "no_slack", "reserve"]
    assert choices[5].slack == 3
    line = gate.format_prefer_line({"group": names, "empty": ["stopped"]}, models, result)
    assert line.startswith("prefer: group=boost(boost,余り-5) > tie2(go,余り+10)")
    assert "no_slack(go)" in line and line.endswith("empty=なし")


def test_prefer_config_roundtrip_and_validation():
    settings = config_from_dict({"routing": {"prefer": {"group": ["one", "two"]}}})
    assert load_config_from_text(format_toml(settings)).routing.prefer == {"group": ["one", "two"]}
    assert config_from_dict(config_to_dict(settings)).routing.prefer == settings.routing.prefer
    assert config_from_dict({}).routing.prefer == {}
    assert "prefer" not in config_to_dict(config_from_dict({}))["routing"]
    for invalid in ([], {"group": "one"}, {"group": ["one", "one"]}, {"bad group": []}):
        with pytest.raises(ConfigError):
            config_from_dict({"routing": {"prefer": invalid}})


def test_prefer_line_and_pick_cli(monkeypatch, capsys):
    from quotacanvas import cli
    settings = config_from_dict({"routing": {"enabled": True,
        "models": {"first": {"workers": ["w"], "roles": ["review"]}},
        "prefer": {"group": ["first"], "empty": ["absent"]}}})
    result = RoutingResult(workers=[WorkerResult("w", "boost", "", slack=15)])
    monkeypatch.setattr(cli, "_load_gate_status", lambda args, cfg: ("ok", {}, "", Path("status")))
    monkeypatch.setattr(gate, "evaluate", lambda *args, **kwargs: result)
    monkeypatch.setattr(gate, "load_burn", lambda *args: {})
    monkeypatch.setattr(gate, "load_off", lambda *args: set())
    args = SimpleNamespace(json=False)
    assert cli._cmd_routing_line(args, settings) == 0
    output = capsys.readouterr().out
    assert "review:" in output and "prefer: group=first(boost,余り+15) empty=なし" in output
    assert output.index("review:") < output.index("prefer:")
    assert cli._cmd_routing_pick(SimpleNamespace(group="group"), settings) == 0
    assert capsys.readouterr().out == "first\n"
    assert cli._cmd_routing_pick(SimpleNamespace(group="empty"), settings) == 3
    assert capsys.readouterr().out == ""
    assert cli._cmd_routing_pick(SimpleNamespace(group="missing"), settings) == 2
    assert capsys.readouterr().err
    with pytest.raises(SystemExit) as exc:
        cli.main(["routing", "pick"])
    assert exc.value.code == 2
