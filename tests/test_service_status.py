"""サービス障害情報 (service_status) の取得・正規化・表示のテスト。

実ネットワークには一切触れない。HTTP は service_status._open を差し替えた
モックで、statuspage / incident.io / Google Workspace の正常・degraded /
outage / malformed / timeout / 429 を確かめる。画像は作るだけで保存しない。
"""

from __future__ import annotations

import json
import socket
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from quotacanvas import service_status
from quotacanvas.config import Config
from quotacanvas.i18n import t
from quotacanvas.models import Pace, PaceStatus, ProviderUsage, Window
from quotacanvas.render import render
from quotacanvas.status import build_status

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=timezone.utc)


class _FakeResponse:
    """service_status._get_json が読める最小の応答。"""

    def __init__(self, body):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, amt=None):
        chunk, self._body = self._body[:amt], self._body[amt:]
        return chunk


def _http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "err", None, None)


def _patch_open(monkeypatch, handlers):
    """URL -> (本文 | 例外 | 例外を返す関数) の対応で _open を差し替える。

    対応の無い URL は AssertionError にして、思わぬ URL へのアクセスを
    テスト失敗として検出する。呼び出し (URL, timeout) を返す。"""
    calls = []

    def fake_open(request, timeout):
        url = request.full_url
        calls.append((url, timeout))
        outcome = handlers[url]
        if callable(outcome) and not isinstance(outcome, BaseException):
            outcome = outcome()
        if isinstance(outcome, BaseException):
            raise outcome
        return _FakeResponse(outcome)

    monkeypatch.setattr(service_status, "_open", fake_open)
    return calls


def _source(provider):
    return next(s for s in service_status.SOURCES if s.provider == provider)


# --------------------------------------------------------------- statuspage

@pytest.mark.parametrize("indicator, state", [
    ("none", "operational"),
    ("minor", "degraded"),
    ("major", "outage"),
    ("critical", "outage"),
    ("maintenance", "degraded"),
])
def test_statuspage_indicator_maps_to_state(monkeypatch, indicator, state):
    calls = _patch_open(monkeypatch, {
        service_status.CLAUDE_STATUS_URL: {
            "status": {"indicator": indicator, "description": "ok"},
            "page": {"updated_at": "2026-11-29T12:00:00Z"},
        },
    })
    result = service_status.fetch_source(_source("claude"), NOW)
    assert result.ok is True
    assert result.entry["state"] == state
    assert result.entry["provider"] == "claude"
    assert result.entry["source"] == service_status.CLAUDE_STATUS_URL
    assert result.entry["updated_at"] == NOW.astimezone().isoformat(timespec="seconds")
    assert calls == [(service_status.CLAUDE_STATUS_URL, service_status.STATUS_TIMEOUT)]


def test_statuspage_summary_is_fixed_and_not_external_html(monkeypatch):
    # 外部の description はそのまま出さない (固定文言 + HTML を含まない)
    _patch_open(monkeypatch, {
        service_status.CLAUDE_STATUS_URL: {
            "status": {"indicator": "major",
                       "description": "<b>API down</b><script>x()</script>"},
        },
    })
    result = service_status.fetch_source(_source("claude"), NOW)
    assert result.entry["summary"] == t("service_status.state.outage")
    assert "<" not in result.entry["summary"]
    assert "API down" not in result.entry["summary"]


def test_statuspage_unknown_indicator_is_unknown_not_failure(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.CLAUDE_STATUS_URL: {"status": {"indicator": "something_new"}},
    })
    result = service_status.fetch_source(_source("claude"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "unknown"


def test_statuspage_html_page_is_malformed(monkeypatch):
    # statuspage がエラーページ (HTML) を 200 で返しても状態にしない
    _patch_open(monkeypatch, {
        service_status.CLAUDE_STATUS_URL: b"<!DOCTYPE html><html>maintenance</html>",
    })
    result = service_status.fetch_source(_source("claude"), NOW)
    assert result.ok is False
    assert result.error == "malformed"


@pytest.mark.parametrize("body", [
    {"status": {}},          # indicator が無い
    {"status": "none"},      # status が object でない
    [],                      # 配列
])
def test_statuspage_malformed_shapes_fail(monkeypatch, body):
    _patch_open(monkeypatch, {service_status.CLAUDE_STATUS_URL: body})
    result = service_status.fetch_source(_source("claude"), NOW)
    assert result.ok is False
    assert result.error == "malformed"


def test_statuspage_timeout_and_429_are_short_errors(monkeypatch):
    _patch_open(monkeypatch, {service_status.CLAUDE_STATUS_URL: socket.timeout("slow")})
    assert service_status.fetch_source(_source("claude"), NOW).error == "timeout"
    _patch_open(monkeypatch, {
        service_status.CLAUDE_STATUS_URL:
            _http_error(service_status.CLAUDE_STATUS_URL, 429),
    })
    assert service_status.fetch_source(_source("claude"), NOW).error == "HTTP 429"


# --------------------------------------------------------------- incident.io

def _incident_io(*component_statuses):
    """incident.io native feed の最小形。職務 (component) ごとの状態を受ける。"""
    components = [{"component_id": "c%d" % i, "name": "API %d" % i}
                  for i in range(len(component_statuses))]
    return {
        "summary": {
            "affected_components": [
                {"component_id": "c%d" % i, "status": status}
                for i, status in enumerate(component_statuses)
                if status != "operational"
            ],
            "structure": {
                "items": [{"group": {"id": "g1", "name": "Codex",
                                     "components": components}}],
            },
        },
    }


def test_codex_uses_incident_io_feed_first(monkeypatch):
    calls = _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED:
            _incident_io("operational", "degraded_performance"),
    })
    result = service_status.fetch_source(_source("codex"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "degraded"
    assert result.entry["source"] == service_status.OPENAI_INCIDENT_FEED
    assert [url for url, _timeout in calls] == [service_status.OPENAI_INCIDENT_FEED]


def test_codex_incident_io_outage(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: _incident_io("full_outage"),
    })
    assert service_status.fetch_source(_source("codex"), NOW).entry["state"] == "outage"


def test_codex_falls_back_to_statuspage(monkeypatch):
    # native feed が HTML を返す (形式違い) → statuspage 形式で読む
    calls = _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: b"<html>not json</html>",
        service_status.OPENAI_STATUS_URL: {"status": {"indicator": "minor"}},
    })
    result = service_status.fetch_source(_source("codex"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "degraded"
    assert result.entry["source"] == service_status.OPENAI_STATUS_URL
    assert [url for url, _timeout in calls] == [
        service_status.OPENAI_INCIDENT_FEED, service_status.OPENAI_STATUS_URL]


def test_codex_falls_back_when_native_feed_has_no_items(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: {"summary": {"structure": {"items": []}}},
        service_status.OPENAI_STATUS_URL: {"status": {"indicator": "none"}},
    })
    result = service_status.fetch_source(_source("codex"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "operational"


def test_codex_both_sources_fail(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: socket.timeout("slow"),
        service_status.OPENAI_STATUS_URL:
            _http_error(service_status.OPENAI_STATUS_URL, 429),
    })
    result = service_status.fetch_source(_source("codex"), NOW)
    assert result.ok is False
    assert result.error == "timeout"  # 最初の失敗を報告する


def _openai_feed(groups):
    """実配信 (確認時の /proxy/status.openai.com) と同じ形の最小の feed。

    groups = [(グループ名, [(コンポーネント名, 状態 or None), ...]), ...]。
    実配信では structure 側の status は None で、状態は
    summary.affected_components にだけ載る (載っていない = operational)。"""
    items, affected = [], []
    for gi, (group_name, components) in enumerate(groups):
        children = []
        for ci, (name, state) in enumerate(components):
            cid = "g%d-c%d" % (gi, ci)
            children.append({"component_id": cid, "name": name,
                             "hidden": False, "status": None})
            if state:
                affected.append({"component_id": cid, "status": state})
        items.append({"group": {"id": "g%d" % gi, "name": group_name,
                                "hidden": False, "components": children}})
    return {"summary": {"affected_components": affected,
                        "structure": {"items": items}}}


def _openai_like_groups(overrides=None):
    """OpenAI のページにある 5 グループ (実配信の名前) を operational で作る。"""
    base = {
        "APIs": [("Chat Completions", None), ("Responses", None)],
        "ChatGPT": [("Conversations", None), ("Codex in ChatGPT Desktop", None)],
        "Codex": [("Codex Web", None), ("Codex API", None), ("CLI", None)],
        "FedRAMP": [("FedRAMP", None)],
        "Ads Platform": [("Ads Manager", None), ("Ads API", None)],
    }
    base.update(overrides or {})
    return [(name, comps) for name, comps in base.items()]


def test_codex_ignores_components_unrelated_to_codex(monkeypatch):
    # Ads Platform だけの障害で Codex カードに印を出さない (実配信の全グループ)
    calls = _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: _openai_feed(_openai_like_groups(
            {"Ads Platform": [("Ads Manager", "major_outage")]})),
    })
    result = service_status.fetch_source(_source("codex"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "operational"
    assert result.entry["source"] == service_status.OPENAI_INCIDENT_FEED
    assert [url for url, _timeout in calls] == [service_status.OPENAI_INCIDENT_FEED]


def test_codex_chatgpt_only_incident_is_not_codex(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: _openai_feed(_openai_like_groups(
            {"ChatGPT": [("Conversations", "full_outage")]})),
    })
    assert service_status.fetch_source(_source("codex"), NOW).entry["state"] \
        == "operational"


def test_codex_group_outage_is_outage(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: _openai_feed(_openai_like_groups(
            {"Codex": [("Codex API", "major_outage")]})),
    })
    assert service_status.fetch_source(_source("codex"), NOW).entry["state"] == "outage"


def test_codex_api_group_degraded_counts(monkeypatch):
    # Codex CLI が使う Responses API は APIs グループ。そこは Codex に関係する
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: _openai_feed(_openai_like_groups(
            {"APIs": [("Responses", "degraded_performance")]})),
    })
    assert service_status.fetch_source(_source("codex"), NOW).entry["state"] \
        == "degraded"


def test_codex_named_component_in_other_group_counts(monkeypatch):
    # ChatGPT グループでも、名前が Codex のコンポーネントは関係する
    _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED: _openai_feed(_openai_like_groups(
            {"ChatGPT": [("Conversations", None),
                         ("Codex in ChatGPT Desktop", "degraded_performance")]})),
    })
    assert service_status.fetch_source(_source("codex"), NOW).entry["state"] \
        == "degraded"


def test_codex_unknown_structure_falls_back_to_page_indicator(monkeypatch):
    # 知らないグループ構成 (Codex に関係する葉が無い) は、勝手に判定せず
    # ページ全体の indicator (statuspage 形式) に切り替える
    calls = _patch_open(monkeypatch, {
        service_status.OPENAI_INCIDENT_FEED:
            _openai_feed([("Marketing", [("Blog", "major_outage")])]),
        service_status.OPENAI_STATUS_URL: {"status": {"indicator": "minor"}},
    })
    result = service_status.fetch_source(_source("codex"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "degraded"
    assert result.entry["source"] == service_status.OPENAI_STATUS_URL
    assert [url for url, _timeout in calls] == [
        service_status.OPENAI_INCIDENT_FEED, service_status.OPENAI_STATUS_URL]



# -------------------------------------------------------- Google Workspace

def _workspace_incident(product_id="npdyhgECDJ6tB66MxXyo", status="SERVICE_OUTAGE",
                        severity=None, ended=False, current=True):
    key = "currently_affected_products" if current else "affected_products"
    return {
        "end": "2026-11-29T00:00:00Z" if ended else None,
        "modified": "2026-11-29T11:00:00Z",
        "severity": severity,
        key: [{"title": "Gemini", "id": product_id}],
        "most_recent_update": {"status": status,
                               "text": "<b>We are investigating</b>"},
    }


def test_workspace_no_incidents_is_operational(monkeypatch):
    _patch_open(monkeypatch, {service_status.GEMINI_WORKSPACE_FEED: []})
    result = service_status.fetch_source(_source("gemini"), NOW)
    assert result.ok is True
    assert result.entry["state"] == "operational"
    assert result.entry["source"] == service_status.GEMINI_WORKSPACE_FEED


@pytest.mark.parametrize("status, state", [
    ("SERVICE_INFORMATION", "degraded"),
    ("SERVICE_DISRUPTION", "degraded"),
    ("SERVICE_OUTAGE", "outage"),
    ("SERVICE_MAINTENANCE", "degraded"),
])
def test_workspace_status_maps_to_state(monkeypatch, status, state):
    _patch_open(monkeypatch, {
        service_status.GEMINI_WORKSPACE_FEED: [_workspace_incident(status=status)],
    })
    assert service_status.fetch_source(_source("gemini"), NOW).entry["state"] == state


def test_workspace_severity_fallback(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.GEMINI_WORKSPACE_FEED: [
            _workspace_incident(status=None, severity="high")],
    })
    assert service_status.fetch_source(_source("gemini"), NOW).entry["state"] == "outage"


def test_workspace_ignores_other_products_and_ended_incidents(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.GEMINI_WORKSPACE_FEED: [
            _workspace_incident(product_id="other-product"),
            _workspace_incident(ended=True),
        ],
    })
    assert service_status.fetch_source(_source("gemini"), NOW).entry["state"] \
        == "operational"


def test_workspace_picks_worst_active_incident(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.GEMINI_WORKSPACE_FEED: [
            _workspace_incident(status="SERVICE_DISRUPTION"),
            _workspace_incident(status="SERVICE_OUTAGE"),
            _workspace_incident(status="SERVICE_INFORMATION"),
        ],
    })
    assert service_status.fetch_source(_source("gemini"), NOW).entry["state"] == "outage"


def test_workspace_uses_affected_products_when_current_list_missing(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.GEMINI_WORKSPACE_FEED: [
            _workspace_incident(status="SERVICE_DISRUPTION", current=False)],
    })
    assert service_status.fetch_source(_source("gemini"), NOW).entry["state"] \
        == "degraded"


def test_workspace_malformed_json_fails(monkeypatch):
    _patch_open(monkeypatch, {
        service_status.GEMINI_WORKSPACE_FEED: {"incidents": []},
    })
    result = service_status.fetch_source(_source("gemini"), NOW)
    assert result.ok is False
    assert result.error == "malformed"


# ------------------------------------------------------------------ 監視状態

def _result(provider, state, now=NOW):
    return service_status._Result(True, service_status._entry(
        _source(provider), state, now))


def test_monitor_failure_keeps_previous_value_as_stale():
    outcomes = iter([
        {"claude": _result("claude", "degraded")},
        {"claude": service_status._Result(False, error="HTTP 429")},
    ])
    monitor = service_status.ServiceStatusMonitor(fetch=lambda now: next(outcomes))
    monitor._run(NOW)
    first = monitor.entries()[0]
    assert first["state"] == "degraded"
    assert "stale" not in first
    monitor._run(NOW)
    second = monitor.entries()[0]
    assert second["state"] == "degraded"  # 前回値のまま
    assert second["stale"] is True
    assert second["error"] == "HTTP 429"
    assert second["updated_at"] == first["updated_at"]  # 取得できた時刻のまま


def test_monitor_without_previous_value_is_unknown():
    monitor = service_status.ServiceStatusMonitor(
        fetch=lambda now: {"gemini": service_status._Result(False, error="timeout")})
    monitor._run(NOW)
    entries = monitor.entries()
    assert len(entries) == 1  # まだ取得していない provider は載せない
    assert entries[0]["provider"] == "gemini"
    assert entries[0]["state"] == "unknown"
    assert entries[0]["summary"] == t("service_status.state.unknown")
    assert entries[0]["updated_at"] is None
    assert entries[0]["error"] == "timeout"


def test_monitor_success_clears_stale():
    outcomes = iter([
        {"claude": _result("claude", "outage")},
        {"claude": service_status._Result(False, error="network error")},
        {"claude": _result("claude", "operational")},
    ])
    monitor = service_status.ServiceStatusMonitor(fetch=lambda now: next(outcomes))
    monitor._run(NOW)
    monitor._run(NOW)
    assert monitor.entries()[0]["stale"] is True
    monitor._run(NOW)
    entry = monitor.entries()[0]
    assert entry["state"] == "operational"
    assert "stale" not in entry and "error" not in entry


def test_monitor_fetch_exception_does_not_escape():
    def boom(now):
        raise RuntimeError("broken")

    monitor = service_status.ServiceStatusMonitor(fetch=boom)
    monitor._run(NOW)  # 例外を外に出さない
    assert monitor.entries() == []


class _Clock:
    """service_status の time.monotonic() を差し替える fake 時計。"""

    def __init__(self, now=1000.0):
        self.now = now

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def test_monitor_stale_value_expires_to_unknown(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(service_status, "time", clock)
    outcomes = iter([
        {"claude": _result("claude", "degraded")},
        {"claude": service_status._Result(False, error="timeout")},
    ])
    monitor = service_status.ServiceStatusMonitor(
        fetch=lambda now: next(outcomes), stale_max_age=600)
    monitor._run(NOW)
    clock.advance(599)
    monitor._run(NOW)
    entry = monitor.entries()[0]
    assert entry["state"] == "degraded"  # 期限内は前回値を stale で使う
    assert entry["stale"] is True
    clock.advance(2)  # 期限 (600 秒) を越えた
    entry = monitor.entries()[0]
    assert entry["state"] == "unknown"  # 古い「障害あり」を出し続けない
    assert entry["summary"] == t("service_status.state.unknown")
    assert entry["error"] == "stale"


def test_monitor_retries_soon_after_failure(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(service_status, "time", clock)
    ok = {pid: _result(pid, "operational") for pid in ("claude", "codex", "gemini")}
    monitor = service_status.ServiceStatusMonitor(
        interval=1800, retry_interval=300, fetch=lambda now: dict(ok))
    monitor._run(NOW)
    assert monitor._next_at == pytest.approx(clock.now + 1800)  # 成功時は 30 分
    monitor._fetch = lambda now: {"claude": service_status._Result(False, error="timeout")}
    monitor._run(NOW)
    assert monitor._next_at == pytest.approx(clock.now + 300)   # 失敗時は 5 分


def test_monitor_retries_when_a_provider_is_missing(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(service_status, "time", clock)
    monitor = service_status.ServiceStatusMonitor(
        interval=1800, retry_interval=300,
        fetch=lambda now: {"claude": _result("claude", "operational")})
    monitor._run(NOW)  # gemini / codex が欠けている → 成功扱いにしない
    assert monitor._next_at == pytest.approx(clock.now + 300)


class _FakeThread:
    """threading.Thread の差し替え。start() を記録するだけで走らせない。"""

    instances = []

    def __init__(self, target=None, args=(), name=None, daemon=None):
        self.target, self.args = target, args
        self.started = False
        _FakeThread.instances.append(self)

    def start(self):
        self.started = True

    def is_alive(self):
        return False


class _BrokenThread(_FakeThread):
    """start() が失敗する (リソース不足など) スレッド。"""

    def start(self):
        raise RuntimeError("can't start new thread")


def _patch_thread(monkeypatch, cls=_FakeThread):
    import threading
    import types

    _FakeThread.instances = []
    monkeypatch.setattr(service_status, "threading",
                        types.SimpleNamespace(Thread=cls, Lock=threading.Lock))
    return _FakeThread.instances


def test_monitor_poll_waits_for_retry_after_failure(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(service_status, "time", clock)
    created = _patch_thread(monkeypatch)
    monitor = service_status.ServiceStatusMonitor(
        interval=1800, retry_interval=300,
        fetch=lambda now: {"claude": _result("claude", "operational")})
    monitor._run(NOW)  # 失敗 (codex / gemini が欠けている) → 5 分後
    clock.advance(299)
    monitor.poll(NOW)
    assert created == []              # まだ 5 分たっていない
    clock.advance(2)
    monitor.poll(NOW)
    assert len(created) == 1          # 5 分後に試し直す
    assert created[0].started is True


def test_monitor_poll_thread_start_failure_does_not_raise(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(service_status, "time", clock)
    _patch_thread(monkeypatch, _BrokenThread)
    monitor = service_status.ServiceStatusMonitor(interval=1800, retry_interval=300)
    monitor.poll(NOW)  # 例外を外に出さない (run ループを止めない)
    assert monitor._thread is None
    assert monitor._next_at == pytest.approx(clock.now + 300)  # すぐ試し直す


def test_monitor_poll_fetches_immediately_then_waits_for_interval():
    import threading

    calls = []
    started = threading.Event()
    release = threading.Event()

    def fetch(now):
        calls.append(now)
        started.set()
        release.wait(5)
        return {"claude": _result("claude", "operational")}

    monitor = service_status.ServiceStatusMonitor(interval=3600, fetch=fetch)
    monitor.poll(NOW)
    assert started.wait(5)
    thread = monitor._thread
    assert thread is not None
    release.set()
    thread.join(timeout=5)
    assert len(calls) == 1
    assert monitor.entries()[0]["state"] == "operational"
    monitor.poll(NOW)  # 間隔内なので取得しない
    assert len(calls) == 1


# ------------------------------------------------------- status.json / 画面

def test_build_status_adds_service_status():
    updated = NOW.astimezone().isoformat(timespec="seconds")
    status = build_status(Config(), [], [], NOW, service_status=[
        {"provider": "claude", "state": "degraded",
         "summary": t("service_status.state.degraded"), "updated_at": updated,
         "source": "https://status.example.test/api/v2/status.json",
         "stale": True, "error": "HTTP 429"},
        {"provider": "codex", "state": "weird"},       # 不正な state は捨てる
        "not an entry",                                  # dict でない要素も捨てる
    ])
    assert status["service_status"] == [{
        "provider": "claude", "state": "degraded",
        "summary": t("service_status.state.degraded"), "updated_at": updated,
        "source": "https://status.example.test/api/v2/status.json",
        "stale": True, "error": "HTTP 429",
    }]


def test_build_status_omits_service_status_when_empty():
    assert "service_status" not in build_status(Config(), [], [], NOW)
    assert "service_status" not in build_status(Config(), [], [], NOW,
                                               service_status=[])


def test_build_status_unknown_service_status_keeps_quota_errors_separate():
    # サービス障害 (service_status) と quota の取得失敗 (errors) は別物。
    # 障害があっても errors / routing の判定材料は変えない。
    bad = ProviderUsage("glm", "GLM", [], "HTTP 401", NOW)
    status = build_status(Config(), [(bad, None)], [bad], NOW, service_status=[
        {"provider": "claude", "state": "unknown", "updated_at": None,
         "summary": t("service_status.state.unknown"),
         "source": service_status.CLAUDE_STATUS_URL},
    ])
    assert status["errors"] == [{"provider": "glm", "name": "GLM", "error": "HTTP 401"}]
    assert status["service_status"] == [{
        "provider": "claude", "state": "unknown", "updated_at": None,
        "summary": t("service_status.state.unknown"),
        "source": service_status.CLAUDE_STATUS_URL,
    }]
    assert "routing" not in status  # routing 無効のまま (判定を足さない)


def _card(provider="claude", used=10.0):
    win = Window(provider, "weekly", "週間", used,
                 NOW + timedelta(days=3), timedelta(days=7))
    pace = Pace(window=win, status=PaceStatus.SPARE,
                elapsed_fraction=4.0 / 7.0, ideal_used_percent=400.0 / 7.0,
                rate_per_day=2.0, projected_end_percent=60.0,
                exhausts_at=None, sustainable_per_day=10.0,
                adjust_percent=0.0, daily_used=[])
    return ProviderUsage(provider, "Claude Max", [win], None, NOW), pace


def _mark_calls(monkeypatch):
    from quotacanvas import render as render_module

    calls = []
    original = render_module._draw_service_mark

    def spy(s, x, cy, mark):
        calls.append(mark)
        return original(s, x, cy, mark)

    monkeypatch.setattr(render_module, "_draw_service_mark", spy)
    return calls


def test_render_draws_mark_only_for_degraded_or_outage(monkeypatch):
    from quotacanvas.render import YELLOW

    calls = _mark_calls(monkeypatch)
    render([_card()], NOW, service_status=[
        {"provider": "claude", "state": "degraded"}])
    assert calls == [(YELLOW, "障害あり")]


def test_render_unknown_and_operational_draw_no_mark(monkeypatch):
    calls = _mark_calls(monkeypatch)
    for state in ("unknown", "operational"):
        render([_card()], NOW, service_status=[
            {"provider": "claude", "state": state}])
    assert calls == []


def test_render_outage_mark_uses_short_label(monkeypatch):
    from quotacanvas.render import RED

    calls = _mark_calls(monkeypatch)
    render([_card()], NOW, service_status={"claude": {"state": "outage"}})
    assert calls == [(RED, "大規模障害")]


def test_render_without_service_status_draws_no_mark(monkeypatch):
    calls = _mark_calls(monkeypatch)
    render([_card()], NOW)
    assert calls == []


def test_render_stale_value_dims_the_mark(monkeypatch):
    # 前回値のまま (stale) のときは、状態語はそのままに色を淡くする
    from quotacanvas.render import YELLOW

    calls = _mark_calls(monkeypatch)
    render([_card()], NOW, service_status=[
        {"provider": "claude", "state": "degraded", "stale": True}])
    assert len(calls) == 1
    color, label = calls[0]
    assert label == "障害あり"
    assert color != YELLOW
    assert all(0 <= v <= 255 for v in color)


# ------------------------------------------------ small panel (5 サービス以上)

SERVICES = ("claude", "codex", "glm", "grok", "gemini", "openrouter",
            "deepseek", "kimi")


def _cards(n=8):
    return [_card(provider) for provider in SERVICES[:n]]


def test_render_draws_mark_in_small_panel_with_eight_services(monkeypatch):
    """8 サービスではすべて small パネルになる。そこでも印を出す。"""
    from quotacanvas import render as render_module
    from quotacanvas.render import YELLOW

    smalls, larges = [], []
    original_small = render_module._draw_small_panel
    original_large = render_module._draw_service_card
    monkeypatch.setattr(render_module, "_draw_small_panel",
                        lambda s, box, *a, **kw: smalls.append(box)
                        or original_small(s, box, *a, **kw))
    monkeypatch.setattr(render_module, "_draw_service_card",
                        lambda s, box, *a, **kw: larges.append(box)
                        or original_large(s, box, *a, **kw))
    calls = _mark_calls(monkeypatch)
    render(_cards(8), NOW, service_status=[
        {"provider": "claude", "state": "degraded"}])
    assert smalls
    assert larges == []
    assert calls == [(YELLOW, "障害あり")]


def test_render_small_panel_keeps_gap_between_mark_and_window_label(monkeypatch):
    """small パネルで印と窓ラベルが詰まらない (最低限の隙間を空ける)。

    日本語の区切り「／」でも、英語の「 · 」でも同じ隙間を空ける。"""
    import PIL.Image

    from quotacanvas import render as render_module

    marks, texts = [], []
    original_mark = render_module._draw_service_mark
    monkeypatch.setattr(render_module, "_draw_service_mark",
                        lambda s, x, cy, mark: marks.append((x, cy))
                        or original_mark(s, x, cy, mark))
    original_text = render_module._S.text
    monkeypatch.setattr(render_module._S, "text",
                        lambda self, xy, text, **kw: texts.append((xy[0], text))
                        or original_text(self, xy, text, **kw))
    for separator in (None, "／"):
        marks.clear()
        texts.clear()
        render(_cards(8), NOW, separator=separator, service_status=[
            {"provider": "claude", "state": "degraded"}])
        assert len(marks) == 1
        mark_x = marks[0][0]
        # 印の文言 ("障害あり") の幅だけ進んだ位置が、印の終わり
        probe = render_module._S(PIL.Image.new("RGB", (8, 8)), (0, 0), 1.0)
        label_w = probe.textlength(
            "障害あり", font=render_module.F(*render_module._SERVICE_MARK_FONT))
        mark_end = (mark_x + render_module._SERVICE_MARK_TRI
                    + render_module._SERVICE_MARK_TEXT_GAP + label_w)
        label = next(x for x, text in texts if "週間" in text)
        assert label - mark_end >= 5.0   # 印 → 窓ラベルのあいだに隙間がある


def test_render_marks_quota_error_card(monkeypatch):
    """quota の取得に失敗したカードでも、向こう側の障害が分かれば印を出す。"""
    from quotacanvas.render import RED

    calls = _mark_calls(monkeypatch)
    bad = ProviderUsage("claude", "Claude Max", [], "HTTP 401", NOW)
    render([(bad, None)], NOW, service_status=[
        {"provider": "claude", "state": "outage"}])
    assert calls == [(RED, "大規模障害")]


def test_render_marks_quota_error_card_in_small_panel(monkeypatch):
    from quotacanvas.render import YELLOW

    calls = _mark_calls(monkeypatch)
    bad = ProviderUsage("claude", "Claude Max", [], "HTTP 401", NOW)
    render([(bad, None)] + _cards(7), NOW, service_status=[
        {"provider": "claude", "state": "degraded"}])
    assert calls == [(YELLOW, "障害あり")]



# ----------------------------------------------------------- run ループの接続

def test_run_loop_passes_service_status_to_status_and_render(monkeypatch, tmp_path):
    """run ループの取得結果が status.json と描画の両方へ渡る (接続テスト)。

    run は fake 時計で回し、監視の poll は同期実行、HTTP は fetch_all の
    差し替えで止める (実ネットワーク・画面は使わない)。"""
    from test_refresh import FakeClock, StopLoop

    from quotacanvas import cli, providers, refresh

    clock = FakeClock(limit=25)  # redraw=10 で数周まわす
    monkeypatch.setattr(refresh, "time", clock)
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(refresh, "REFRESH_REQUEST_PATH",
                        tmp_path / "refresh-request")

    def fetch_all(now=None, enabled=None):
        return [ProviderUsage("claude", "Claude Max",
                              [Window("claude", "weekly", "週間", 10.0,
                                      NOW + timedelta(days=3),
                                      timedelta(days=7))], None, now)]

    monkeypatch.setattr(providers, "fetch_all", fetch_all)
    # 監視の取得は固定し、poll は同期にして「ループ → 監視 → 描画」を決定的にする
    monkeypatch.setattr(service_status, "fetch_all", lambda now=None: {
        "claude": service_status._Result(True, service_status._entry(
            _source("claude"), "degraded", NOW)),
    })
    monkeypatch.setattr(service_status.ServiceStatusMonitor, "poll",
                        lambda self, now=None: self._run(now or NOW))

    rendered, statuses = [], []
    monkeypatch.setattr(cli, "render",
                        lambda cards, now, **kw: rendered.append(kw)
                        or Image.new("RGB", (8, 8)))
    monkeypatch.setattr(cli, "write_status",
                        lambda payload: statuses.append(payload))
    monkeypatch.setattr(cli, "write_frame", lambda *a, **k: None)

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[poll]\ninterval = 60\nredraw = 10\n", encoding="utf-8")
    with pytest.raises(StopLoop):
        cli.main(["--config", str(cfg_path), "--no-screen",
                  "--history", str(tmp_path / "history.jsonl"), "run"])

    assert rendered and statuses
    assert rendered[0]["service_status"][0]["provider"] == "claude"
    assert rendered[0]["service_status"][0]["state"] == "degraded"
    assert statuses[0]["service_status"][0]["state"] == "degraded"


def test_run_loop_omits_service_status_when_disabled(monkeypatch, tmp_path):
    """[service_status] enabled = false なら取得も描画もしない。"""
    from test_refresh import FakeClock, StopLoop

    from quotacanvas import cli, providers, refresh

    clock = FakeClock(limit=12)
    monkeypatch.setattr(refresh, "time", clock)
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(refresh, "REFRESH_REQUEST_PATH",
                        tmp_path / "refresh-request")
    monkeypatch.setattr(providers, "fetch_all",
                        lambda now=None, enabled=None: [
                            ProviderUsage("claude", "Claude Max",
                                          [Window("claude", "weekly", "週間", 10.0,
                                                  NOW + timedelta(days=3),
                                                  timedelta(days=7))], None, now)])
    calls = []
    monkeypatch.setattr(service_status, "fetch_all",
                        lambda now=None: calls.append(now) or {})
    rendered, statuses = [], []
    monkeypatch.setattr(cli, "render",
                        lambda cards, now, **kw: rendered.append(kw)
                        or Image.new("RGB", (8, 8)))
    monkeypatch.setattr(cli, "write_status",
                        lambda payload: statuses.append(payload))
    monkeypatch.setattr(cli, "write_frame", lambda *a, **k: None)

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[poll]\ninterval = 60\nredraw = 10\n"
                        "[service_status]\nenabled = false\n", encoding="utf-8")
    with pytest.raises(StopLoop):
        cli.main(["--config", str(cfg_path), "--no-screen",
                  "--history", str(tmp_path / "history.jsonl"), "run"])

    assert calls == []                      # 取得しない
    assert rendered and statuses
    assert rendered[0]["service_status"] is None
    assert "service_status" not in statuses[0]
