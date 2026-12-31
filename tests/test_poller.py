"""Poller の単体テスト: last-good 永続化と HTTP 429 バックオフ。

providers.fetch_all をモックし、実際の通信は行わない。last-good.json と
history は tmp_path に置く。
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import providers, status
from quotacanvas.cli import (RESET_FETCH_DELAY, TRANSIENT_RETRY_DELAYS,
                             Poller, ResetFetches, _mark_retried_resets,
                             _poll_wait)
from quotacanvas.config import Config
from quotacanvas.history import History
from quotacanvas.i18n import t
from quotacanvas.lastgood import LastGood
from quotacanvas.models import LocalSlots, ProviderUsage, ResetCredit, Window
from quotacanvas.notifications import plan

NOW = datetime(2026, 10, 25, 9, 0, 0, tzinfo=timezone.utc)
LAST_GOOD = "last-good.json"


def _win(provider, key, used=10.0):
    return Window(provider, key, key, used, NOW + timedelta(days=1), timedelta(days=7))


def _usage(pid, windows=None, error=None, fetched_at=NOW, retry_after=None, name=None):
    return ProviderUsage(pid, name or pid.title(), list(windows or []), error,
                         fetched_at, [], retry_after)


class FakeFetch:
    """providers.fetch_all を差し替える。behavior(pid, now) -> ProviderUsage。

    呼び出し (pid, now, enabled) を記録する。enabled=None は REGISTRY 全体。
    """

    def __init__(self, monkeypatch, behavior):
        self.calls = []
        self.behavior = behavior

        def fake(now=None, enabled=None):
            pids = list(providers.REGISTRY) if enabled is None \
                else [p for p in providers.REGISTRY if p in enabled]
            passed = None if enabled is None else set(enabled)
            for pid in pids:
                self.calls.append((pid, now, passed))
            return [self.behavior(pid, now) for pid in pids]

        monkeypatch.setattr(providers, "fetch_all", fake)

    def times_called(self, pid):
        return sum(1 for c in self.calls if c[0] == pid)


def _poller(tmp_path, **kwargs):
    kwargs.setdefault("enabled", {"claude", "codex"})
    return Poller(History(tmp_path / "history.jsonl"),
                  last_good_path=tmp_path / LAST_GOOD, **kwargs)


def _other(pid, now):
    return _usage(pid, [_win(pid, "weekly")], fetched_at=now)


# ------------------------------------------------------- (A) last-good 永続化

def test_success_saved_and_used_after_restart(tmp_path, monkeypatch):
    good = {
        "claude": _usage("claude", [_win("claude", "weekly", 30.0)],
                         name="Claude Max"),
        "codex": _usage("codex", [_win("codex", "weekly", 40.0)],
                        name="Codex Pro"),
    }
    state = {"ok": True}

    def behavior(pid, now):
        return good[pid] if state["ok"] \
            else _usage(pid, error="HTTP 500", fetched_at=now)

    fake = FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path)
    result = poller.fetch(NOW)
    assert [u.provider for u in result] == ["claude", "codex"]
    assert all(u.error is None for u in result)
    on_disk = json.loads((tmp_path / LAST_GOOD).read_text(encoding="utf-8"))
    assert on_disk["claude"]["name"] == "Claude Max"
    assert on_disk["codex"]["name"] == "Codex Pro"  # provider ごとに保存

    restarted = _poller(tmp_path)                   # 新しい Poller で読み込み
    for pid in ("claude", "codex"):
        assert restarted.last_good[pid].name == good[pid].name
        assert restarted.last_good[pid].windows == good[pid].windows

    state["ok"] = False
    fake.calls.clear()
    later = NOW + timedelta(minutes=30)
    result = restarted.fetch(later)
    assert fake.times_called("claude") == 1
    assert fake.times_called("codex") == 1
    by_pid = {u.provider: u for u in result}
    for pid in ("claude", "codex"):
        shown = by_pid[pid]
        assert shown.error is None                  # 取得失敗時は last_good を返す
        assert shown.windows == good[pid].windows   # 自分の last_good (取り違えない)
        assert shown.stale_error == "HTTP 500"      # 失敗中であることは stale_error で


@pytest.mark.parametrize("enabled", [{"claude", "codex"}, {"claude"}],
                         ids=["default", "claude-only"])
def test_old_last_good_is_still_used_during_failures(tmp_path, monkeypatch, enabled):
    # 経過時間に関係なく (1 時間以上前でも) 失敗中は last_good を表示し続ける。
    # enabled は既定 (claude+codex) と絞り込み (claude のみ) の両経路で確かめる。
    old = _usage("claude", [_win("claude", "weekly")],
                 fetched_at=NOW - timedelta(hours=5))
    LastGood(tmp_path / LAST_GOOD).set(old)
    on_disk_before = (tmp_path / LAST_GOOD).read_bytes()
    FakeFetch(monkeypatch, lambda pid, now: _usage(pid, error="HTTP 500", fetched_at=now))
    poller = _poller(tmp_path, enabled=enabled)
    result = poller.fetch(NOW)
    assert [u.provider for u in result] == [p for p in providers.REGISTRY
                                            if p in enabled]   # 全件返す (順序も)
    shown = next(u for u in result if u.provider == "claude")
    assert shown.error is None                  # last_good を返す
    assert shown.windows == old.windows
    assert shown.stale_error == "HTTP 500"
    assert shown.fetched_at == old.fetched_at   # 取得時刻は前回成功時のまま
    assert shown is not poller.last_good["claude"]   # 表示用は本体のコピー
    assert poller.last_good["claude"].stale_error is None   # 本体は汚さない
    # 失敗中は last-good.json も history も更新しない (stale_error を書かない)
    assert (tmp_path / LAST_GOOD).read_bytes() == on_disk_before
    on_disk = json.loads(on_disk_before)
    assert "stale_error" not in on_disk["claude"]   # キーとしても存在しない
    assert not (tmp_path / "history.jsonl").exists()
    if "codex" in enabled:
        codex_usage = next(u for u in result if u.provider == "codex")
        assert codex_usage.error == "HTTP 500"  # last_good 無しは従来どおりエラーのまま
        assert codex_usage.stale_error is None


def test_missing_last_good_file_returns_empty(tmp_path):
    assert LastGood(tmp_path / "none.json").load() == {}


def test_broken_last_good_file_still_boots(tmp_path, monkeypatch):
    (tmp_path / LAST_GOOD).write_text("{oops", encoding="utf-8")
    good = _usage("claude", [_win("claude", "weekly")], name="Claude Max")
    FakeFetch(monkeypatch, lambda pid, now: good if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path)                      # 例外を出さず起動できる
    assert poller.last_good == {}
    result = poller.fetch(NOW)
    assert result[0].name == "Claude Max"           # その後普通に保存できる
    on_disk = json.loads((tmp_path / LAST_GOOD).read_text(encoding="utf-8"))
    assert on_disk["claude"]["name"] == "Claude Max"


def test_last_good_roundtrip_windows_and_credits(tmp_path):
    reset = ResetCredit("週リセット", NOW - timedelta(days=1), NOW + timedelta(days=6))
    jst = timezone(timedelta(hours=9))
    usage = ProviderUsage(
        "codex", "Codex Pro",
        [Window("codex", "weekly", "週間", 42.5,
                datetime(2026, 10, 30, 18, 0, tzinfo=jst), timedelta(days=7)),
         Window("codex", "5h", "5時間", 1.0, None, timedelta(hours=5))],
        None, NOW - timedelta(minutes=5), [reset])
    LastGood(tmp_path / LAST_GOOD).set(usage)
    loaded = LastGood(tmp_path / LAST_GOOD).data["codex"]
    assert loaded == usage                          # Window / ResetCredit / datetime 往復

    limited = _usage("claude", error="HTTP 429", retry_after=123.5)
    LastGood(tmp_path / "other.json").set(limited)
    assert LastGood(tmp_path / "other.json").data["claude"].retry_after == 123.5


# -------------------------------------------- (A2) 履歴はメイン窓だけ

def test_fetch_records_only_main_windows(tmp_path, monkeypatch):
    """内訳窓 (part_of 付き) は history.record の対象外 (メイン窓だけ記録)。"""
    main = _win("grok", "weekly", 22.0)
    build = Window("grok", "weekly_build", "週間 Build", 20.0, main.resets_at,
                   main.length, part_of="weekly")
    monkeypatch.setattr(providers, "fetch_all",
                        lambda now=None, enabled=None:
                        [_usage("grok", [main, build], name="Grok")])
    poller = Poller(History(tmp_path / "history.jsonl"), enabled={"grok"},
                    last_good_path=tmp_path / LAST_GOOD)
    poller.fetch(NOW)
    assert [s.window_id for s in poller.history.samples("grok:weekly")] != []
    assert poller.history.samples("grok:weekly_build") == []
    # last-good.json には内訳も残る (失敗中の描画で塗り分けに使う)
    assert [w.key for w in poller.last_good["grok"].windows] == \
        ["weekly", "weekly_build"]


def test_failure_since_is_stable_in_run_and_after_restart(tmp_path, monkeypatch):
    state = {"mode": "fail"}

    def behavior(pid, now):
        if state["mode"] == "fail":
            return _usage(pid, error="HTTP 401", fetched_at=now)
        return _usage(pid, [_win(pid, "weekly")], fetched_at=now)

    FakeFetch(monkeypatch, behavior)
    status_path = tmp_path / "status.json"
    poller = _poller(tmp_path, enabled={"claude"}, status_path=status_path)
    first = poller.fetch(NOW)[0]
    second = poller.fetch(NOW + timedelta(minutes=1))[0]
    assert first.failed_at == NOW
    assert second.failed_at == NOW  # 同じ run 内では retry で失敗開始が進まない
    assert second.last_attempt_at == NOW + timedelta(minutes=1)  # 試行時刻は進む

    status_path.write_text(json.dumps({"provider_fetches": {"claude": {
        "error": "HTTP 401", "stale_error": None,
        "error_kind": "relogin", "failed_at": NOW.isoformat(),
    }}}), encoding="utf-8")
    restarted = _poller(tmp_path, enabled={"claude"}, status_path=status_path)
    third = restarted.fetch(NOW + timedelta(minutes=2))[0]
    assert third.failed_at == NOW  # エンジン再起動でも同じ失敗として引き継ぐ

    state["mode"] = "ok"
    recovered = restarted.fetch(NOW + timedelta(minutes=3))[0]
    assert recovered.error is None
    state["mode"] = "fail"
    refailed = restarted.fetch(NOW + timedelta(minutes=4))[0]
    assert refailed.failed_at == NOW + timedelta(minutes=4)  # 成功後の再発は別の失敗


def test_auto_refresh_waits_for_continuous_refresh_failure_across_restart(tmp_path, monkeypatch):
    refresh_at = NOW + timedelta(minutes=20)
    retry_at = refresh_at + timedelta(minutes=15)

    def behavior(pid, now):
        reason = "HTTP 503" if now < refresh_at else t("providers.token_expired_refreshing")
        return replace(_usage(pid, error=reason, fetched_at=now), error_kind="transient")

    FakeFetch(monkeypatch, behavior)
    status_path = tmp_path / "status.json"
    poller = _poller(tmp_path, enabled={"claude"}, status_path=status_path)
    poller.fetch(NOW)
    refreshing = poller.fetch(refresh_at)
    assert refreshing[0].failed_at == NOW
    assert refreshing[0].auto_refresh_started_at == refresh_at
    before = status.build_status(Config(), [], refreshing, refresh_at)
    status.write_status(before, status_path)
    assert plan(None, before, refresh_at, set()) == []

    restarted = _poller(tmp_path, enabled={"claude"}, status_path=status_path)
    due = status.build_status(Config(), [], restarted.fetch(retry_at), retry_at)
    assert [candidate["kind"] for candidate in plan(before, due, retry_at, set())] == ["relogin"]


def test_failure_since_survives_restart_during_429_backoff(tmp_path, monkeypatch):
    from quotacanvas import cli

    monkeypatch.setattr(cli, "datetime", _FrozenDatetime)
    state = {"mode": "ok"}

    def behavior(pid, now):
        if state["mode"] == "ok":
            return _usage(pid, [_win(pid, "weekly")], fetched_at=now)
        return _usage(pid, error="HTTP 429", fetched_at=now, retry_after=300)

    fake = FakeFetch(monkeypatch, behavior)
    status_path = tmp_path / "status.json"
    poller = _poller(tmp_path, enabled={"claude"}, status_path=status_path)
    poller.fetch(NOW - timedelta(minutes=10))  # last_good を作る
    state["mode"] = "fail"
    first = poller.fetch(NOW)[0]
    deferred = poller.fetch(NOW + timedelta(minutes=1))[0]
    assert first.failed_at == NOW
    assert deferred.failed_at == NOW

    status_path.write_text(json.dumps({"provider_fetches": {"claude": {
        "error": None, "stale_error": "HTTP 429", "error_kind": "transient",
        "failed_at": NOW.isoformat(), "last_attempt_at": NOW.isoformat(),
    }}}), encoding="utf-8")
    restarted = _poller(tmp_path, enabled={"claude"}, status_path=status_path)
    fake.calls.clear()
    after_restart = restarted.fetch(NOW + timedelta(minutes=2))[0]
    assert fake.times_called("claude") == 0
    assert after_restart.stale_error == "HTTP 429"
    assert after_restart.failed_at == NOW  # バックオフ中でも失敗開始を巻き戻さない
    assert after_restart.last_attempt_at == NOW  # 取得をスキップした時刻は試行として記録しない


# ------------------------------------------------------ (B) 429 バックオフ

def test_429_backoff_skips_fetch_then_retries(tmp_path, monkeypatch):
    def behavior(pid, now):
        if pid == "claude":
            return _usage(pid, error="HTTP 429", fetched_at=now)
        return _other(pid, now)

    fake = FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled=None)        # enabled=None (既定の対象) でも動く
    default_order = [pid for pid in providers.REGISTRY if pid != "kimicode"]
    result = poller.fetch(NOW)
    assert [u.provider for u in result] == default_order
    assert result[0].error == "HTTP 429"
    assert fake.times_called("claude") == 1

    fake.calls.clear()
    result = poller.fetch(NOW + timedelta(minutes=1))
    assert fake.times_called("claude") == 0         # バックオフ中は取りに行かない
    assert all("claude" not in passed for _, _, passed in fake.calls)  # enabled から外れる
    assert [u.provider for u in result] == default_order
    assert result[0].error == "HTTP 429"            # last_good 無し -> 直近の 429 エラー

    fake.calls.clear()
    poller.fetch(NOW + timedelta(minutes=6))        # 5 分を過ぎたら再取得
    assert fake.times_called("claude") == 1


def test_retry_after_is_respected(tmp_path, monkeypatch):
    fake = FakeFetch(monkeypatch, lambda pid, now:
                     _usage(pid, error="HTTP 429", fetched_at=now, retry_after=1800.0)
                     if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)
    assert fake.times_called("claude") == 1
    poller.fetch(NOW + timedelta(minutes=10))
    poller.fetch(NOW + timedelta(minutes=29))
    assert fake.times_called("claude") == 1         # 30 分未満なので呼ばれない
    poller.fetch(NOW + timedelta(minutes=31))
    assert fake.times_called("claude") == 2         # 指定時刻を過ぎたら再取得


def test_retry_after_is_clamped_to_2min_min(tmp_path, monkeypatch):
    fake = FakeFetch(monkeypatch, lambda pid, now:
                     _usage(pid, error="HTTP 429", fetched_at=now, retry_after=10.0)
                     if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)
    poller.fetch(NOW + timedelta(minutes=1))
    assert fake.times_called("claude") == 1         # 短くても最低 2 分は待つ
    poller.fetch(NOW + timedelta(minutes=2, seconds=1))
    assert fake.times_called("claude") == 2


def test_retry_after_is_capped_at_1h(tmp_path, monkeypatch):
    fake = FakeFetch(monkeypatch, lambda pid, now:
                     _usage(pid, error="HTTP 429", fetched_at=now, retry_after=99999.0)
                     if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)
    poller.fetch(NOW + timedelta(minutes=59))
    assert fake.times_called("claude") == 1         # 長くても最大 1 時間
    poller.fetch(NOW + timedelta(minutes=60, seconds=1))
    assert fake.times_called("claude") == 2


def test_backoff_doubles_and_caps_without_retry_after(tmp_path, monkeypatch):
    FakeFetch(monkeypatch, lambda pid, now:
              _usage(pid, error="HTTP 429", fetched_at=now)
              if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path, enabled={"claude"})
    t = NOW
    delays = []
    for _ in range(6):
        poller.fetch(t)
        nxt = poller._next_attempt["claude"]
        delays.append((nxt - t).total_seconds() / 60)
        t = nxt + timedelta(seconds=1)
    assert delays == [5, 10, 20, 40, 60, 60]        # 倍々で 60 分上限


def test_success_clears_backoff(tmp_path, monkeypatch):
    state = {"n": 0}

    def behavior(pid, now):
        if pid != "claude":
            return _other(pid, now)
        state["n"] += 1
        if state["n"] == 1:
            return _usage(pid, error="HTTP 429", fetched_at=now)
        if state["n"] == 2:
            return _other(pid, now)                  # 成功で解除
        return _usage(pid, error="HTTP 429", fetched_at=now)

    fake = FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)                                # 429 -> 5 分
    assert poller.fetch(NOW + timedelta(minutes=1))[0].error == "HTTP 429"
    assert fake.times_called("claude") == 1
    poller.fetch(NOW + timedelta(minutes=6))         # 成功
    assert poller.last_good["claude"].error is None
    poller.fetch(NOW + timedelta(minutes=7))         # すぐまた呼ばれる
    assert fake.times_called("claude") == 3
    nxt = poller._next_attempt["claude"]             # 倍々の回数もリセット済み
    assert (nxt - (NOW + timedelta(minutes=7))).total_seconds() == 300


def test_non_429_failure_resets_backoff_count(tmp_path, monkeypatch):
    state = {"n": 0}

    def behavior(pid, now):
        if pid != "claude":
            return _other(pid, now)
        state["n"] += 1
        if state["n"] == 1:
            return _usage(pid, error="HTTP 429", fetched_at=now)
        if state["n"] == 2:
            return _usage(pid, error="HTTP 503", fetched_at=now)  # 429 以外はリセット
        return _usage(pid, error="HTTP 429", fetched_at=now)

    fake = FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)                                # 429, count=1
    poller.fetch(NOW + timedelta(minutes=6))         # 503 (回数リセット)
    poller.fetch(NOW + timedelta(minutes=7))         # 429 -> また 5 分から
    nxt = poller._next_attempt["claude"]
    assert (nxt - (NOW + timedelta(minutes=7))).total_seconds() == 300


def test_429_warns_once_not_every_poll(tmp_path, monkeypatch, caplog):
    FakeFetch(monkeypatch, lambda pid, now:
              _usage(pid, error="HTTP 429", fetched_at=now)
              if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path, enabled={"claude"})
    with caplog.at_level(logging.WARNING, logger="quotacanvas"):
        poller.fetch(NOW)
        poller.fetch(NOW + timedelta(minutes=1))     # バックオフ中のスキップは debug
        poller.fetch(NOW + timedelta(minutes=2))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "claude" in warnings[0].getMessage() and "429" in warnings[0].getMessage()


def test_backoff_substitute_keeps_last_success_fetch_time(tmp_path, monkeypatch):
    # 429 バックオフ中の代役 (last_good) も、取得時刻は前回成功時のまま
    state = {"ok": True}

    def behavior(pid, now):
        if state["ok"]:
            return _usage(pid, [_win(pid, "weekly")], fetched_at=now)
        return _usage(pid, error="HTTP 429", fetched_at=now)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)
    state["ok"] = False
    later = NOW + timedelta(minutes=1)
    assert poller.fetch(later)[0].fetched_at == NOW          # 429 を受けた周回
    assert poller.fetch(later + timedelta(minutes=1))[0].fetched_at == NOW  # バックオフ中


# -------------------------------------------- (B2) バックオフの永続化

RATE_LIMIT = "rate-limit.json"


class _FrozenDatetime(datetime):
    """Poller._load_backoff が見る実時計を NOW に固定する。"""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


def test_429_backoff_survives_poller_restart(tmp_path, monkeypatch):
    """429 を受けたら rate-limit.json に待ちを書き、新しい Poller は復元して
    起き直しでも即再取得しない。解除 (成功) も保存する。"""
    from quotacanvas import cli

    def behavior(pid, now):
        if pid == "claude":
            return _usage(pid, error="HTTP 429", fetched_at=now)
        return _other(pid, now)

    fake = FakeFetch(monkeypatch, behavior)
    monkeypatch.setattr(cli, "datetime", _FrozenDatetime)
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)
    saved = json.loads((tmp_path / RATE_LIMIT).read_text(encoding="utf-8"))
    until = datetime.fromisoformat(saved["claude"]["until"])
    assert until == NOW + timedelta(minutes=5)      # 次回取得可能時刻
    assert saved["claude"]["count"] == 1            # 連続 429 回数

    restarted = _poller(tmp_path, enabled={"claude"})  # 起き直し
    fake.calls.clear()
    assert restarted.fetch(NOW + timedelta(minutes=1))[0].error == "HTTP 429"
    assert fake.times_called("claude") == 0         # 待ちを守って取りに行かない
    restarted.fetch(NOW + timedelta(minutes=6))
    assert fake.times_called("claude") == 1         # 期限を過ぎたら再取得


def test_backoff_clear_is_persisted(tmp_path, monkeypatch):
    """成功 (解除) も rate-limit.json に残さないと、起き直したプロセスが
    古い待ちを復元してしまう。"""
    from quotacanvas import cli

    state = {"n": 0}

    def behavior(pid, now):
        if pid != "claude":
            return _other(pid, now)
        state["n"] += 1
        return (_usage(pid, error="HTTP 429", fetched_at=now) if state["n"] == 1
                else _other(pid, now))

    FakeFetch(monkeypatch, behavior)
    monkeypatch.setattr(cli, "datetime", _FrozenDatetime)
    poller = _poller(tmp_path, enabled={"claude"})
    poller.fetch(NOW)                                # 429
    poller.fetch(NOW + timedelta(minutes=6))         # 成功で解除
    saved = json.loads((tmp_path / RATE_LIMIT).read_text(encoding="utf-8"))
    assert "claude" not in saved
    restarted = _poller(tmp_path, enabled={"claude"})
    assert "claude" not in restarted._next_attempt   # 起き直しても復活しない


def test_broken_or_expired_backoff_file_is_ignored(tmp_path, monkeypatch):
    """壊れた・期限切れの rate-limit.json は無視して通常どおり取りに行く。"""
    from quotacanvas import cli

    fake = FakeFetch(monkeypatch, lambda pid, now: _other(pid, now))
    monkeypatch.setattr(cli, "datetime", _FrozenDatetime)
    path = tmp_path / RATE_LIMIT
    path.write_text("{oops", encoding="utf-8")
    poller = _poller(tmp_path, enabled={"claude"})
    assert poller._next_attempt == {}
    path.write_text(json.dumps({
        "claude": {"until": (NOW - timedelta(minutes=1)).isoformat(), "count": 4},
        "bad": "not-a-dict",
    }), encoding="utf-8")
    poller = _poller(tmp_path, enabled={"claude"})
    assert poller._next_attempt == {}               # 期限切れ・不正エントリは捨てる
    poller.fetch(NOW)
    assert fake.times_called("claude") == 1


def test_read_only_poller_does_not_write_backoff_file(tmp_path, monkeypatch):
    """record=False (pick など) の Poller は rate-limit.json を書かない。"""
    FakeFetch(monkeypatch, lambda pid, now:
              _usage(pid, error="HTTP 429", fetched_at=now)
              if pid == "claude" else _other(pid, now))
    poller = _poller(tmp_path, enabled={"claude"}, record=False)
    poller.fetch(NOW)
    assert "claude" in poller._next_attempt         # メモリ上の待ちは有効
    assert not (tmp_path / RATE_LIMIT).exists()     # ファイルは作らない


# -------------------------------------------- (C) ローカル枠だけの取り直し

def test_fetch_local_without_local_returns_empty(tmp_path, monkeypatch):
    """[providers.local] が無ければ providers.local.fetch_all を呼ばない。"""
    calls = []
    monkeypatch.setattr(providers.local, "fetch_all",
                        lambda entries, now: calls.append((entries, now)) or [])
    poller = _poller(tmp_path)                      # local 未設定 (空)
    assert poller.fetch_local(NOW) == []
    assert calls == []


def test_fetch_local_delegates_to_providers_local(tmp_path, monkeypatch):
    """local があれば providers.local.fetch_all(self.local, now) に委譲する。"""
    entry = object()
    usage = ProviderUsage("local:srv", "Local", [], None, NOW,
                          slots=LocalSlots(running=2, waiting=1, capacity=4))
    calls = []

    def fake(entries, now):
        calls.append((entries, now))
        return [usage]

    monkeypatch.setattr(providers.local, "fetch_all", fake)
    poller = _poller(tmp_path, local={"srv": entry})
    assert poller.fetch_local(NOW) == [usage]
    assert calls == [({"srv": entry}, NOW)]
    assert poller.local == {"srv": entry}           # 設定は書き換えない


def test_fetch_includes_local_after_registry(tmp_path, monkeypatch):
    """全体取得でもローカル枠は従来どおり末尾に並ぶ (fetch_local 経由)。"""
    FakeFetch(monkeypatch, lambda pid, now: _other(pid, now))
    usage = ProviderUsage("local:srv", "Local", [], None, NOW,
                          slots=LocalSlots(running=0, waiting=0, capacity=4))
    monkeypatch.setattr(providers.local, "fetch_all", lambda entries, now: [usage])
    poller = _poller(tmp_path, enabled={"claude"}, local={"srv": object()})
    result = poller.fetch(NOW)
    assert [u.provider for u in result] == ["claude", "local:srv"]


def test_last_good_invalid_utf8_is_treated_as_corrupt(tmp_path, caplog):
    path = tmp_path / LAST_GOOD
    path.write_bytes(b'\xff')
    cache = LastGood(path)
    assert cache.data == {}
    assert "壊れている" in caplog.text
    cache.set(_usage("claude", [_win("claude", "weekly")], fetched_at=NOW))
    assert "claude" in LastGood(path).data


# ------------------------------------------------- リセット時刻を過ぎた窓の繰り越し

def test_window_past_reset_is_rolled_over(tmp_path, monkeypatch):
    # API がリセット後も古い期間 (100% 使用・過去のリセット時刻) を返し続けるケース
    old = Window("codex", "weekly", "weekly", 100.0, NOW - timedelta(minutes=14),
                 timedelta(days=7))
    FakeFetch(monkeypatch, lambda pid, now: _usage(pid, [old], fetched_at=now)
              if pid == "codex" else _other(pid, now))
    poller = _poller(tmp_path)
    codex = next(u for u in poller.fetch(NOW) if u.provider == "codex")
    w = codex.windows[0]
    assert w.used_percent == 0.0
    assert w.resets_at == old.resets_at + timedelta(days=7)
    # 保存する last-good は API の値のまま
    assert LastGood(tmp_path / LAST_GOOD).data["codex"].windows[0].used_percent == 100.0


def test_last_good_past_reset_is_rolled_over(tmp_path, monkeypatch):
    old = Window("codex", "5h", "5h", 100.0, NOW - timedelta(hours=11), timedelta(hours=5))
    state = {"ok": True}
    FakeFetch(monkeypatch, lambda pid, now: (_usage(pid, [old], fetched_at=now) if state["ok"]
              else _usage(pid, error="HTTP 500", fetched_at=now))
              if pid == "codex" else _other(pid, now))
    poller = _poller(tmp_path)
    poller.fetch(NOW - timedelta(hours=12))
    state["ok"] = False
    codex = next(u for u in poller.fetch(NOW) if u.provider == "codex")
    w = codex.windows[0]
    assert codex.stale_error == "HTTP 500"
    assert w.used_percent == 0.0
    # 11 時間前のリセット + 5h * 3 = 4 時間後
    assert w.resets_at == NOW + timedelta(hours=4)


@pytest.mark.parametrize("kind, reason", [
    ("relogin", "providers.muse.logged_out"),
    ("unconfigured", "providers.muse.login_required"),
])
def test_last_good_past_reset_is_not_rolled_for_relogin_or_unconfigured(
        tmp_path, monkeypatch, kind, reason):
    old = Window("codex", "5h", "5h", 100.0, NOW - timedelta(hours=11),
                 timedelta(hours=5))
    future = _win("codex", "weekly", 30.0)
    state = {"ok": True}

    def behavior(pid, now):
        if pid != "codex":
            return _other(pid, now)
        if state["ok"]:
            return _usage("codex", [old, future], fetched_at=now)
        return replace(_usage("codex", error=t(reason), fetched_at=now),
                       error_kind=kind)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path)
    poller.fetch(NOW - timedelta(hours=12))
    state["ok"] = False
    codex = next(u for u in poller.fetch(NOW) if u.provider == "codex")
    assert codex.stale_error == t(reason)
    assert codex.error_kind == kind
    past, still_future = codex.windows
    # リセット時刻を過ぎていても 0% に繰り越さず前回の値をそのまま残す
    assert past.used_percent == 100.0
    assert past.resets_at == old.resets_at
    assert past.reset_estimated is False
    assert still_future.used_percent == 30.0


@pytest.mark.parametrize("kind, reason", [
    ("relogin", "providers.muse.logged_out"),
    ("unconfigured", "providers.muse.login_required"),
])
def test_last_good_all_past_reset_becomes_error_for_relogin_or_unconfigured(
        tmp_path, monkeypatch, kind, reason):
    old = Window("codex", "5h", "5h", 100.0, NOW - timedelta(hours=11),
                 timedelta(hours=5))
    state = {"ok": True}

    def behavior(pid, now):
        if pid != "codex":
            return _other(pid, now)
        if state["ok"]:
            return _usage("codex", [old], fetched_at=now)
        return replace(_usage("codex", error=t(reason), fetched_at=now),
                       error_kind=kind)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path)
    poller.fetch(NOW - timedelta(hours=12))
    state["ok"] = False
    codex = next(u for u in poller.fetch(NOW) if u.provider == "codex")
    # 古い前回値しか残らないので 0% 化けさせず、エラー (要ログイン等) のカードにする
    assert codex.windows == []
    assert codex.error == t(reason)
    assert codex.error_kind == kind
    assert codex.stale_error is None
    payload = status.build_status(Config(), [], [codex], NOW)
    assert [e["provider"] for e in payload["errors"]] == ["codex"]
    assert payload["provider_fetches"]["codex"]["error_kind"] == kind
    assert [c for c in payload["cards"] if c["provider"] == "codex"] == []


def test_future_reset_window_is_unchanged(tmp_path, monkeypatch):
    # リセット時刻が未来・不明の窓は繰り越さない (条件を逆にして未過ぎの窓まで
    # 0% にする過剰適用を used_percent の実値で検出する)。内訳窓 (part_of) や
    # リセット権もそのまま。no-op なら同一オブジェクトのまま。
    future = Window("claude", "weekly", "weekly", 10.0,
                    NOW + timedelta(days=1), timedelta(days=7))
    build = Window("claude", "weekly_build", "週間 Build", 20.0,
                   future.resets_at, timedelta(days=7), part_of="weekly")
    unknown = Window("claude", "5h", "5h", 30.0, None, timedelta(hours=5))
    credit = ResetCredit("週リセット", NOW - timedelta(days=1), NOW + timedelta(days=6))
    # 期待値は fetch 前に値のコピーとして確保する (処理後に窓やリセット権の
    # フィールドを直接書き換える退行でも期待値が一緒に変わらないように)
    expected_windows = [replace(w) for w in (future, build, unknown)]
    expected_credit = replace(credit)
    built = {}

    def behavior(pid, now):
        usage = (replace(_usage("claude", [future, build, unknown], fetched_at=now),
                         reset_credits=[credit])
                 if pid == "claude" else _other(pid, now))
        built[pid] = usage
        return usage

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path)
    result = poller.fetch(NOW)
    # fetch が [] を返しても通らないよう、件数と provider 集合 (REGISTRY 順) を見る
    assert [u.provider for u in result] == [p for p in providers.REGISTRY
                                            if p in {"claude", "codex"}]
    claude = result[0]
    assert claude is built["claude"]                # roll 不要なら同一オブジェクト
    assert claude.windows == expected_windows       # 全フィールドが期待値のコピーと一致
    assert [w.used_percent for w in claude.windows] == [10.0, 20.0, 30.0]
    assert [w.resets_at for w in claude.windows] == [NOW + timedelta(days=1),
                                                     NOW + timedelta(days=1), None]
    assert [w.part_of for w in claude.windows] == [None, "weekly", None]  # 内訳は保持
    assert all(not w.reset_estimated for w in claude.windows)
    assert claude.reset_credits == [expected_credit]   # リセット権への影響もなし
    codex = result[1]
    assert codex.windows[0].used_percent == 10.0
    assert codex.windows[0].resets_at == NOW + timedelta(days=1)
    assert not codex.windows[0].reset_estimated


def test_zero_length_window_past_reset_is_reset_with_unknown_next():
    w = Window("x", "k", "k", 100.0, NOW - timedelta(minutes=1), timedelta(0))
    rolled = w.rolled_over(NOW)
    assert (rolled.used_percent, rolled.resets_at, rolled.reset_estimated) == (0.0, None, True)
    assert w.rolled_over(NOW - timedelta(minutes=2)) is w


# ------------------------------------- リセット境界の追加取得 (予定と記録)

def _reset_usage(pid, *resets):
    """resets_at を指定した窓だけを持つ usage。各窓の長さは 7 日。"""
    windows = [Window(pid, "w%d" % i, "w%d" % i, 10.0, at, timedelta(days=7))
               for i, at in enumerate(resets)]
    return _usage(pid, windows)


def test_reset_fetch_delay_is_30_seconds():
    assert RESET_FETCH_DELAY == timedelta(seconds=30)


def test_reset_fetches_schedules_earliest_boundary_plus_delay():
    """全サービスの全窓を見て、最も早い resets_at の 30 秒後を取り直す。"""
    fetches = ResetFetches()
    usages = [_reset_usage("claude", NOW + timedelta(minutes=5)),
              _reset_usage("codex", NOW + timedelta(minutes=1))]
    assert fetches.next_at(usages) == NOW + timedelta(minutes=1, seconds=30)
    assert fetches.due(usages, NOW + timedelta(minutes=1, seconds=29)) is False
    assert fetches.due(usages, NOW + timedelta(minutes=1, seconds=30)) is True


def test_reset_fetches_ignores_windows_without_reset_time():
    unknown = Window("claude", "5h", "5h", 10.0, None, timedelta(hours=5))
    assert ResetFetches().next_at([_usage("claude", [unknown])]) is None


def test_reset_fetches_earliest_boundary_wins_within_one_service():
    fetches = ResetFetches()
    usages = [_reset_usage("claude", NOW + timedelta(minutes=9),
                           NOW + timedelta(minutes=2))]
    assert fetches.next_at(usages) == NOW + timedelta(minutes=2, seconds=30)


def test_reset_fetches_same_boundary_is_fetched_once():
    """複数サービスが同じ境界でも 1 回。同じ resets_at が残っていても再取得しない。"""
    boundary = NOW + timedelta(minutes=5)
    usages = [_reset_usage("claude", boundary), _reset_usage("codex", boundary)]
    fetches = ResetFetches()
    at = boundary + RESET_FETCH_DELAY
    assert fetches.next_at(usages) == at
    fetches.mark_result(usages, usages, at)
    assert fetches.next_at(usages) is None       # 記録済みの境界は予定に入らない
    assert fetches.due(usages, at + timedelta(minutes=1)) is False


def test_reset_fetches_past_boundary_fires_once_not_every_loop():
    """resets_at が過去でも 1 回だけ。記録後は毎秒ループの対象にならない。"""
    boundary = NOW - timedelta(hours=1)
    usages = [_reset_usage("claude", boundary)]
    fetches = ResetFetches()
    assert fetches.next_at(usages) == boundary + RESET_FETCH_DELAY
    assert fetches.due(usages, NOW) is True
    fetches.mark_result(usages, usages, NOW)
    assert fetches.due(usages, NOW + timedelta(seconds=1)) is False
    assert fetches.next_at(usages) is None


def test_reset_fetches_marks_only_boundaries_already_passed():
    """取得した時点で過ぎている境界だけを記録し、未来の境界は予定に残す。"""
    early = NOW + timedelta(minutes=1)
    late = NOW + timedelta(minutes=10)
    usages = [_reset_usage("claude", early, late)]
    fetches = ResetFetches()
    fetches.mark_result(usages, usages, NOW + timedelta(minutes=2))
    assert fetches.next_at(usages) == late + RESET_FETCH_DELAY


def test_reset_fetches_boundary_moved_forward_is_scheduled_again():
    """リセット時刻が next 側へずれたら、その境界を新しく 1 回だけ予定する。"""
    fetches = ResetFetches()
    first = NOW + timedelta(minutes=5)
    before = [_reset_usage("claude", first)]
    fetches.mark_result(before, before, first + RESET_FETCH_DELAY)
    later = first + timedelta(days=7)
    assert fetches.next_at([_reset_usage("claude", later)]) == later + RESET_FETCH_DELAY


def test_reset_fetches_forgets_oldest_boundaries():
    """覚えておく境界の数には上限があり、古いものから捨てる (メモリを増やさない)。"""
    fetches = ResetFetches(limit=2)
    for minutes in range(3):
        boundary = NOW + timedelta(minutes=minutes)
        usages = [_reset_usage("claude", boundary)]
        fetches.mark_result(usages, usages, boundary + timedelta(minutes=1))
    assert len(fetches._state) == 2
    assert fetches.done_pairs() == [("claude", NOW + timedelta(minutes=1)),
                                    ("claude", NOW + timedelta(minutes=2))]


def test_reset_fetches_same_boundary_completes_per_provider():
    """同じ境界でも成功した provider だけ完了する (429 の provider は未完のまま)。"""
    boundary = NOW + timedelta(minutes=5)
    at = boundary + RESET_FETCH_DELAY
    before = [_reset_usage("claude", boundary), _reset_usage("codex", boundary)]
    results = [_reset_usage("claude", boundary),
               _usage("codex", error="HTTP 429")]
    fetches = ResetFetches()
    fetches.mark_result(before, results, at)
    assert fetches.done_pairs() == [("claude", boundary)]
    assert fetches.tried_pairs() == [("codex", boundary)]
    # 失敗した provider のぶんまで取り直し続けない (毎周回の取得にしない)
    assert fetches.next_at(before) is None


def test_reset_fetches_429_skip_keeps_boundary_until_success():
    """429 バックオフでスキップされても境界は消えず、後の成功で完了する。"""
    boundary = NOW + timedelta(minutes=5)
    at = boundary + RESET_FETCH_DELAY
    before = [_reset_usage("codex", boundary)]
    fetches = ResetFetches()
    stale = replace(_reset_usage("codex", boundary), stale_error="HTTP 429")
    fetches.mark_result(before, [stale], at)
    assert fetches.done_pairs() == []            # バックオフ中の代役では完了にしない
    assert fetches.tried_pairs() == [("codex", boundary)]
    fresh = [_reset_usage("codex", boundary)]
    fetches.mark_result(before, fresh, at + timedelta(minutes=5))
    assert fetches.done_pairs() == [("codex", boundary)]   # 後の成功で完了
    assert fetches.tried_pairs() == []


def test_reset_fetches_stale_error_last_good_is_not_complete():
    """stale_error 付きの last-good は「取得できた実値」ではないので完了にしない。"""
    boundary = NOW + timedelta(minutes=5)
    at = boundary + RESET_FETCH_DELAY
    before = [_reset_usage("claude", boundary)]
    stale = replace(_reset_usage("claude", boundary), stale_error="HTTP 500")
    fetches = ResetFetches()
    fetches.mark_result(before, [stale], at)
    assert fetches.done_pairs() == []
    assert fetches.tried_pairs() == [("claude", boundary)]


def test_fetch_warning_hides_private_error(tmp_path, monkeypatch, caplog):
    secret = 'private-marker-value'
    FakeFetch(monkeypatch, lambda pid, now: _usage(pid, error=secret, fetched_at=now))
    with caplog.at_level(logging.WARNING):
        result = _poller(tmp_path, enabled={'claude'}).fetch(NOW)
    assert secret not in caplog.text
    assert 'Failure details withheld' in caplog.text
    assert result[0].error == secret


def test_fetch_logs_same_error_once_again_on_change_and_recovery_once(
        tmp_path, monkeypatch, caplog):
    state = {"mode": "500"}

    def behavior(pid, now):
        if pid != "claude":
            return _other(pid, now)
        if state["mode"] == "500":
            return _usage("claude", error="HTTP 500", fetched_at=now)
        if state["mode"] == "503":
            return _usage("claude", error="HTTP 503", fetched_at=now)
        return _usage("claude", [_win("claude", "weekly")], fetched_at=now)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude"})
    with caplog.at_level(logging.INFO, logger="quotacanvas"):
        poller.fetch(NOW)
        poller.fetch(NOW + timedelta(minutes=1))
        warnings = [r.getMessage() for r in caplog.records
                    if r.levelno == logging.WARNING]
        assert warnings == ["claude: HTTP 500"]

        caplog.clear()
        state["mode"] = "503"
        poller.fetch(NOW + timedelta(minutes=2))
        poller.fetch(NOW + timedelta(minutes=3))
        warnings = [r.getMessage() for r in caplog.records
                    if r.levelno == logging.WARNING]
        assert warnings == ["claude: HTTP 503"]

        caplog.clear()
        state["mode"] = "ok"
        poller.fetch(NOW + timedelta(minutes=4))
        poller.fetch(NOW + timedelta(minutes=5))
        infos = [r.getMessage() for r in caplog.records
                 if r.levelno == logging.INFO]
        assert infos == ["claude: recovered"]


def test_fetch_logs_500_after_429_and_recovery_after_429(
        tmp_path, monkeypatch, caplog):
    state = {"mode": "500"}

    def behavior(pid, now):
        if pid != "claude":
            return _other(pid, now)
        if state["mode"] == "500":
            return _usage("claude", error="HTTP 500", fetched_at=now)
        if state["mode"] == "429":
            return _usage("claude", error="HTTP 429", fetched_at=now)
        return _usage("claude", [_win("claude", "weekly")], fetched_at=now)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude"})
    with caplog.at_level(logging.INFO, logger="quotacanvas"):
        poller.fetch(NOW)
        state["mode"] = "429"
        poller.fetch(NOW + timedelta(minutes=1))

        caplog.clear()
        state["mode"] = "500"
        poller.fetch(NOW + timedelta(hours=2))
        warnings = [r.getMessage() for r in caplog.records
                    if r.levelno == logging.WARNING]
        assert warnings == ["claude: HTTP 500"]

        state["mode"] = "429"
        poller.fetch(NOW + timedelta(hours=2, minutes=1))
        caplog.clear()
        state["mode"] = "ok"
        poller.fetch(NOW + timedelta(hours=5))
        infos = [r.getMessage() for r in caplog.records
                 if r.levelno == logging.INFO]
        assert infos == ["claude: recovered"]


# -------------------------------------------- (D) 429 以外の一時障害リトライ

def _transient_error(pid, now, message="network error"):
    return replace(_usage(pid, error=message, fetched_at=now), error_kind="transient")


def test_transient_error_retries_only_failed_provider_and_recovers(tmp_path, monkeypatch):
    """network error 時は失敗した provider だけ 30 秒後に取り直し、成功で回復する。"""
    good_codex = _usage("codex", [_win("codex", "weekly", 100.0)], fetched_at=NOW - timedelta(minutes=10))
    LastGood(tmp_path / LAST_GOOD).set(good_codex)
    state = {"codex_ok": False}

    def behavior(pid, now):
        if pid == "claude":
            return _usage("claude", [_win("claude", "weekly", 20.0)], fetched_at=now)
        if state["codex_ok"]:
            return _usage("codex", [_win("codex", "weekly", 100.0)], fetched_at=now)
        return _transient_error("codex", now)

    fake = FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude", "codex"})
    usages = poller.fetch(NOW)
    assert poller.next_transient_retry() == NOW + TRANSIENT_RETRY_DELAYS[0]
    assert poller.due_transient_retries(NOW + TRANSIENT_RETRY_DELAYS[0] - timedelta(seconds=1)) == set()
    retry_at = NOW + TRANSIENT_RETRY_DELAYS[0]
    assert poller.due_transient_retries(retry_at) == {"codex"}

    fake.calls.clear()
    state["codex_ok"] = True
    updated = poller.retry_transient(retry_at, usages)
    assert [c[0] for c in fake.calls] == ["codex"]  # 成功済みの claude は叩かない
    by_pid = {u.provider: u for u in updated}
    assert by_pid["codex"].stale_error is None
    assert by_pid["codex"].fetched_at == retry_at
    assert by_pid["claude"].fetched_at == NOW
    assert poller.next_transient_retry() is None
    assert poller.last_good["codex"].fetched_at == retry_at
    assert poller.history.samples("codex:weekly") != []


def test_transient_retry_backs_off_and_stops_after_limit(tmp_path, monkeypatch):
    """連続一時障害は 30s -> 60s -> 120s の上限回数で打ち切り、成功でリセットする。"""
    state = {"ok": False}

    def behavior(pid, now):
        if state["ok"]:
            return _usage(pid, [_win(pid, "weekly", 10.0)], fetched_at=now)
        return _transient_error(pid, now)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"codex"})
    t0 = NOW
    usages = poller.fetch(t0)
    assert poller.next_transient_retry() == t0 + TRANSIENT_RETRY_DELAYS[0]

    t1 = t0 + TRANSIENT_RETRY_DELAYS[0]
    usages = poller.retry_transient(t1, usages)
    assert poller.next_transient_retry() == t1 + TRANSIENT_RETRY_DELAYS[1]

    t2 = t1 + TRANSIENT_RETRY_DELAYS[1]
    usages = poller.retry_transient(t2, usages)
    assert poller.next_transient_retry() == t2 + TRANSIENT_RETRY_DELAYS[2]

    t3 = t2 + TRANSIENT_RETRY_DELAYS[2]
    usages = poller.retry_transient(t3, usages)
    # 上限回数に達したら短期リトライを止め、通常の定期取得でも復活させない
    assert poller.next_transient_retry() is None
    poller.fetch(t3 + timedelta(minutes=15))
    assert poller.next_transient_retry() is None

    # 1 回成功すればリセットされ、再び失敗したときに短期リトライが効く
    state["ok"] = True
    t4 = t3 + timedelta(minutes=30)
    poller.fetch(t4)
    state["ok"] = False
    t5 = t4 + timedelta(minutes=15)
    poller.fetch(t5)
    assert poller.next_transient_retry() == t5 + TRANSIENT_RETRY_DELAYS[0]


@pytest.mark.parametrize("error,error_kind", [
    ("HTTP 429", "transient"),
    ("HTTP 401", "relogin"),
    ("not configured", "unconfigured"),
    (t("providers.token_expired_refreshing"), "transient"),
])
def test_transient_retry_skips_429_relogin_and_auto_refresh(
        tmp_path, monkeypatch, error, error_kind):
    def behavior(pid, now):
        return replace(_usage(pid, error=error, fetched_at=now), error_kind=error_kind)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"codex"})
    poller.fetch(NOW)
    assert poller.next_transient_retry() is None


def test_transient_retry_respects_disabled_provider_and_poll_wait(tmp_path, monkeypatch):
    FakeFetch(monkeypatch, lambda pid, now: _transient_error(pid, now))
    poller = _poller(tmp_path, enabled={"codex"})
    poller.fetch(NOW)
    retry_at = poller.next_transient_retry()
    assert retry_at == NOW + TRANSIENT_RETRY_DELAYS[0]
    # _poll_wait は sleeping=False のとき retry_at まで待ち時間を縮める
    assert _poll_wait(60, False, 100.0, 100.0, NOW, 160.0, None, None, None, 1000.0,
                      retry_at=retry_at) == 30.0
    assert _poll_wait(60, True, 100.0, 100.0, NOW, 160.0, None, None, None, 1000.0,
                      retry_at=retry_at) == 60
    # 設定変更で無効になったらリトライ予定にも対象にも出ない
    poller.enabled = {"claude"}
    assert poller.next_transient_retry() is None
    assert poller.due_transient_retries(retry_at) == set()


def test_regular_fetch_does_not_overwrite_pending_transient_retry(tmp_path, monkeypatch):
    """短い poll.interval の通常取得が失敗しても、進行中の短期再試行予定と回数を消費しない。"""
    FakeFetch(monkeypatch, lambda pid, now: _transient_error(pid, now))
    poller = _poller(tmp_path, enabled={"codex"})
    t0 = NOW
    usages = poller.fetch(t0)
    t1 = t0 + TRANSIENT_RETRY_DELAYS[0]
    assert poller.next_transient_retry() == t1

    usages = poller.retry_transient(t1, usages)
    t2 = t1 + TRANSIENT_RETRY_DELAYS[1]
    assert poller.next_transient_retry() == t2

    # t2 より前に通常取得が走って失敗しても、t2 の予定も残り回数もそのまま保つ
    poller.fetch(t0 + timedelta(seconds=60))
    assert poller.next_transient_retry() == t2

    usages = poller.retry_transient(t2, usages)
    t3 = t2 + TRANSIENT_RETRY_DELAYS[2]
    assert poller.next_transient_retry() == t3

    usages = poller.retry_transient(t3, usages)
    assert poller.next_transient_retry() is None


def test_transient_retry_tracks_only_retried_provider_for_reset_fetches(tmp_path, monkeypatch):
    """他 provider のリセット境界通過後に codex だけ再試行しても、他 provider を完了扱いにしない。"""
    boundary = NOW + timedelta(seconds=20)
    claude_usage = _reset_usage("claude", boundary)
    state = {"codex_ok": False}

    def behavior(pid, now):
        if pid == "claude":
            return replace(claude_usage, fetched_at=now)
        if state["codex_ok"]:
            return _usage("codex", [_win("codex", "weekly", 100.0)], fetched_at=now)
        return _transient_error("codex", now)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"claude", "codex"})
    fetches = ResetFetches()
    usages = poller.fetch(NOW)
    before = list(poller.boundary_usages)

    # claude のリセット境界 (NOW+20s) の直後・境界取得予定 (NOW+50s) より前の NOW+30s に
    # codex だけ短期再試行が走る
    retry_at = NOW + TRANSIENT_RETRY_DELAYS[0]
    state["codex_ok"] = True
    poller.retry_transient(retry_at, usages)
    _mark_retried_resets(fetches, before, poller.last_retried_boundary, retry_at)
    # claude の境界追加取得 (boundary + 30s) は消えずに残る
    assert fetches.done_pairs() == []
    assert fetches.next_at(poller.boundary_usages) == boundary + RESET_FETCH_DELAY


def test_failed_transient_retry_does_not_cancel_reset_boundary_fetch(tmp_path, monkeypatch):
    """失敗した短期再試行は、その provider のリセット後 30 秒の追加取得予定を消さない。"""
    boundary = NOW + timedelta(seconds=20)
    good = _reset_usage("codex", boundary)
    LastGood(tmp_path / LAST_GOOD).set(good)
    FakeFetch(monkeypatch, lambda pid, now: _transient_error(pid, now))
    poller = _poller(tmp_path, enabled={"codex"})
    fetches = ResetFetches()
    usages = poller.fetch(NOW)
    before = list(poller.boundary_usages)

    # リセット通過後 (NOW+20s) かつ追加取得予定 (NOW+50s) より前の NOW+30s に短期再試行が失敗
    retry_at = NOW + TRANSIENT_RETRY_DELAYS[0]
    poller.retry_transient(retry_at, usages)
    _mark_retried_resets(fetches, before, poller.last_retried_boundary, retry_at)
    assert fetches.tried_pairs() == []
    assert fetches.next_at(poller.boundary_usages) == boundary + RESET_FETCH_DELAY


def test_transient_retry_appends_usage_when_missing_from_current_list(tmp_path, monkeypatch):
    """通常一覧に欠けていた provider でも、短期再試行で成功すれば結果へ補完される。"""
    state = {"ok": False}

    def behavior(pid, now):
        if state["ok"]:
            return _usage(pid, [_win(pid, "weekly", 10.0)], fetched_at=now)
        return _transient_error(pid, now)

    FakeFetch(monkeypatch, behavior)
    poller = _poller(tmp_path, enabled={"codex"})
    poller.fetch(NOW)
    state["ok"] = True
    merged = poller.retry_transient(NOW + TRANSIENT_RETRY_DELAYS[0], [])
    assert [u.provider for u in merged] == ["codex"]
    assert merged[0].stale_error is None
