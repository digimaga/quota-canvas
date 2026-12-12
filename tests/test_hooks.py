"""Tests for external event hooks (config, ledger, execution, run-loop wiring)."""

from __future__ import annotations

import json
import logging
import os
import signal
import stat
import subprocess
import sys
import threading
import time
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from quotacanvas import cli, providers, refresh
import quotacanvas.hooks as hooks_mod
from quotacanvas.atomic import atomic_write
from quotacanvas.config import HOOK_EVENTS, ConfigError, config_from_dict, config_to_dict, format_toml, load_config
from quotacanvas.hooks import HookDispatcher, HookLedger, HookRunner
from quotacanvas.platform_support.config_lock import config_lock
from quotacanvas.models import ProviderUsage, Window
from quotacanvas.status import write_status

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
RESET = "2026-01-02T00:00:00+00:00"
GO_CARD = {"id": "glm:5h", "provider": "glm", "name": "GLM", "label": "5h",
           "status": "go", "resets_at": RESET}
OVER_CARD = dict(GO_CARD, status="over", error="secret error")


def _write_executable(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _config_file(tmp_path: Path, argv, events=("status",)) -> Path:
    path = tmp_path / "config.toml"
    events_text = json.dumps(list(events))
    argv_text = json.dumps([str(item) for item in argv])
    path.write_text(
        "[hooks]\nenabled = true\nevents = %s\nargv = %s\n" % (events_text, argv_text),
        encoding="utf-8")
    return path


def _runner(tmp_path: Path, script: Path, events=("status",), extra_argv=(), timeout=5.0):
    cfg = load_config(_config_file(tmp_path, [script, *extra_argv], events))
    ledger = HookLedger(tmp_path / "hooks-ledger.json")
    dispatcher = HookDispatcher(timeout=timeout, lock_path=tmp_path / "hooks-execution.lock")
    return cfg, HookRunner(ledger, dispatcher)


def _prime_and_transition(runner, cfg) -> None:
    # 最初の評価は基準値記録。台帳へ書き終わるまでは後の差分も送らない。
    runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]}, NOW)
    assert runner.dispatcher.wait_idle(2.0) is True
    runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [OVER_CARD]},
                         NOW + timedelta(seconds=1))


def test_hooks_config_defaults_parse_and_roundtrip(tmp_path):
    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.hooks.enabled is False
    assert cfg.hooks.events == ["status", "reset", "burst", "credit"]
    assert cfg.hooks.argv == []

    path = tmp_path / "config.toml"
    path.write_text(
        '[hooks]\nenabled = true\nevents = ["status", "credit"]\n'
        'argv = ["/tmp/quota-canvas-hook", "--fixed-arg"]\n',
        encoding="utf-8")
    cfg = load_config(path)
    assert cfg.hooks.enabled is True
    assert cfg.hooks.events == ["status", "credit"]
    assert cfg.hooks.argv == ["/tmp/quota-canvas-hook", "--fixed-arg"]

    data = config_to_dict(cfg)
    assert data["hooks"] == {"enabled": True, "events": ["status", "credit"],
                             "argv": ["/tmp/quota-canvas-hook", "--fixed-arg"]}
    assert config_to_dict(config_from_dict(data)) == data
    parsed = tomllib.loads(format_toml(cfg))
    assert parsed["hooks"] == data["hooks"]
    copy = tmp_path / "copy.toml"
    copy.write_text(format_toml(cfg), encoding="utf-8")
    assert config_to_dict(load_config(copy))["hooks"] == data["hooks"]


@pytest.mark.parametrize("text", [
    '[hooks]\nenabled = "yes"\n',
    '[hooks]\nevents = "status"\n',
    '[hooks]\nevents = ["unknown"]\n',
    '[hooks]\nargv = "/tmp/hook"\n',
    '[hooks]\nargv = ["relative/hook"]\n',
    '[hooks]\nenabled = true\n',
    '[hooks]\nenabled = true\nargv = []\n',
])
def test_hooks_config_rejects_unsafe_or_incomplete_values(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_first_snapshot_is_baseline_and_not_sent(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'cat > "$1"\n')
    out = tmp_path / "payload.json"
    cfg, runner = _runner(tmp_path, script, events=("credit",), extra_argv=(out,))
    try:
        current = {"reset_credits": {"glm": [{"title": "reset", "expires_at": RESET}]}}
        runner.handle_status(cfg, None, current, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True
        assert not out.exists()  # 非同期の基準値記録が終わっても実行しない
        runner.handle_status(cfg, None, current, NOW + timedelta(seconds=1))
        assert runner.dispatcher.wait_idle(2.0) is True
        assert not out.exists()  # 記録済みなので繰り返さない
    finally:
        runner.close()


def test_hook_stdin_is_minimal_json_and_parent_secret_is_not_inherited(tmp_path, monkeypatch):
    script = _write_executable(
        tmp_path / "hook.sh",
        'cat > "$1".json\n'
        'if [ -n "$QUOTA_CANVAS_TEST_SECRET" ]; then echo secret > "$1"; else echo clean > "$1"; fi\n')
    marker = tmp_path / "env-result"
    monkeypatch.setenv("QUOTA_CANVAS_TEST_SECRET", "parent-secret")
    cfg, runner = _runner(tmp_path, script, extra_argv=(marker,))
    try:
        _prime_and_transition(runner, cfg)
        assert runner.dispatcher.wait_idle(5.0) is True
    finally:
        runner.close()

    payload = json.loads((tmp_path / "env-result.json").read_text(encoding="utf-8"))
    period = int(datetime.fromisoformat(RESET).timestamp() / 300)
    raw_key = f"status|glm:5h|{period}|over"
    assert payload == {"version": 1, "kind": "status",
                       "key": hooks_mod._digest(raw_key),
                       "provider": "glm", "window": "glm:5h", "status": "over"}
    assert raw_key not in json.dumps(payload)
    assert "name" not in payload and "label" not in payload and "error" not in payload
    assert marker.read_text(encoding="utf-8").strip() == "clean"


def test_failed_hook_is_not_resent_even_after_restart(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'echo ran >> "$1"\nexit 1\n')
    count_file = tmp_path / "count"
    cfg, runner = _runner(tmp_path, script, extra_argv=(count_file,))
    try:
        _prime_and_transition(runner, cfg)
        assert runner.dispatcher.wait_idle(5.0) is True
    finally:
        runner.close()
    assert count_file.read_text(encoding="utf-8").count("ran") == 1

    # プロセス再起動相当: runner と dispatcher を作り直しても台帳済みなので再送しない。
    restarted = HookRunner(HookLedger(tmp_path / "hooks-ledger.json"),
                           HookDispatcher(lock_path=tmp_path / "hooks-execution.lock"))
    try:
        restarted.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [OVER_CARD]},
                                NOW + timedelta(seconds=2))
        assert restarted.dispatcher.wait_idle(1.0) is True
    finally:
        restarted.close()
    assert count_file.read_text(encoding="utf-8").count("ran") == 1


def test_ledger_deduplicates_atomically_and_expires_entries(tmp_path):
    path = tmp_path / "ledger.json"
    ledger = HookLedger(path)
    digest = hooks_mod._digest("key-1")
    assert ledger.prepare("fingerprint", [], NOW) == (False, [])
    assert ledger.prepare("fingerprint", ["key-1"], NOW) == (True, [digest])
    assert ledger.prepare("fingerprint", ["key-1"], NOW) == (True, [])
    assert HookLedger(path).prepare("fingerprint", ["key-1"], NOW) == (True, [])

    state = json.loads(path.read_text(encoding="utf-8"))
    assert list(state["entries"]) == [digest]
    assert "key-1" not in path.read_text(encoding="utf-8")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for key in state["entries"]:
        state["entries"][key] = NOW.timestamp() - 1
    path.write_text(json.dumps(state), encoding="utf-8")
    assert ledger.prepare("fingerprint", ["key-1"], NOW) == (True, [digest])


def test_reenabled_hook_primes_baseline_before_sending(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'cat > "$1"\n')
    out = tmp_path / "payload.json"
    cfg, runner = _runner(tmp_path, script, extra_argv=(out,))
    exhausted = dict(OVER_CARD, status="exhausted")
    try:
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]}, NOW)
        cfg.hooks.enabled = False
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]},
                               NOW + timedelta(seconds=1))
        cfg.hooks.enabled = True
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [OVER_CARD]},
                             NOW + timedelta(seconds=2))
        assert runner.dispatcher.wait_idle(1.0) is True
        assert not out.exists()  # 有効化直後の既存差分は基準値にする

        runner.handle_status(cfg, {"cards": [OVER_CARD]}, {"cards": [exhausted]},
                             NOW + timedelta(seconds=3))
        assert runner.dispatcher.wait_idle(5.0) is True
        assert json.loads(out.read_text(encoding="utf-8"))["status"] == "exhausted"
    finally:
        runner.close()


def test_dispatch_uses_direct_exec_small_env_and_discards_output(monkeypatch, tmp_path):
    captured = []

    class FakeStdin:
        def __init__(self):
            self.data = b""
            self.closed = False

        def write(self, data):
            self.data += data

        def close(self):
            self.closed = True

    class FakeProc:
        def __init__(self):
            self.stdin = FakeStdin()

    def fake_start(popen, argv, **kwargs):
        proc = FakeProc()
        captured.append((argv, kwargs, proc))
        return proc

    monkeypatch.setattr(hooks_mod.process, "start", fake_start)
    monkeypatch.setattr(hooks_mod.process, "wait_exit", lambda proc, timeout: 0)
    dispatcher = HookDispatcher(lock_path=tmp_path / "hook.lock")
    try:
        assert dispatcher.enqueue(["/absolute/hook", "--fixed"], {"kind": "status", "key": "k"}) is True
        assert dispatcher.wait_idle(2.0) is True
    finally:
        dispatcher.close()

    argv, kwargs, proc = captured[0]
    assert argv == ["/absolute/hook", "--fixed"]
    assert kwargs["stdin"] == subprocess.PIPE
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["env"] == {"PATH": hooks_mod.process.PATH_PREFIX}
    assert "shell" not in kwargs
    assert json.loads(proc.stdin.data.decode("ascii")) == {"kind": "status", "key": "k"}
    assert proc.stdin.closed is True


def test_oversized_stdin_is_rejected_before_process_start(monkeypatch, tmp_path):
    starts = []
    monkeypatch.setattr(hooks_mod.process, "start",
                        lambda *a, **k: starts.append((a, k)) or pytest.fail("起動してはいけない"))
    dispatcher = HookDispatcher(lock_path=tmp_path / "hook.lock")
    try:
        assert dispatcher.enqueue(["/absolute/hook"], {"kind": "status", "key": "x" * 5000}) is False
        assert dispatcher.wait_idle(0.2) is True
    finally:
        dispatcher.close()
    assert starts == []
    assert dispatcher._thread is None


def test_dispatcher_queue_limit_drops_overflow(monkeypatch):
    dispatcher = HookDispatcher(queue_limit=2)
    monkeypatch.setattr(dispatcher, "_start_thread", lambda: None)
    try:
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status"}) is True
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status"}) is True
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status"}) is False
    finally:
        dispatcher.close()


def test_dispatcher_timeout_stops_hook_process_group(tmp_path, caplog):
    script = _write_executable(tmp_path / "hook.sh", "sleep 30 & wait\n")
    dispatcher = HookDispatcher(timeout=0.2, lock_path=tmp_path / "hook.lock")
    try:
        with caplog.at_level(logging.WARNING, logger="quotacanvas"):
            assert dispatcher.enqueue([str(script)], {"kind": "status"}) is True
            started = time.monotonic()
            assert dispatcher.wait_idle(5.0) is True
            assert time.monotonic() - started < 3.0
    finally:
        dispatcher.close()
    messages = [record.getMessage() for record in caplog.records]
    assert sum("終了しなかったため停止します" in message for message in messages) == 1
    assert not any("異常終了しました" in message for message in messages)


def test_write_app_files_calls_hook_only_after_successful_status_write(tmp_path, monkeypatch):
    status_path = tmp_path / "status.json"
    monkeypatch.setattr(cli, "STATUS_PATH", status_path)
    monkeypatch.setattr(cli, "write_status", lambda payload: write_status(payload, status_path))
    write_status({"cards": [], "old": True}, status_path)
    calls = []

    class FakeRunner:
        def handle_status(self, cfg, previous, current, now):
            calls.append((previous, current))

    config = tmp_path / "config.toml"
    config.write_text('[hooks]\nenabled = true\nargv = ["/dummy-hook"]\n', encoding="utf-8")
    cli._write_app_files(load_config(config), [], [], NOW, None,
                         hook_runner=FakeRunner())
    assert len(calls) == 1
    assert calls[0][0]["old"] is True
    assert calls[0][1]["updated_at"]

    calls.clear()
    def boom(payload):
        raise ValueError("broken status")
    monkeypatch.setattr(cli, "write_status", boom)
    cli._write_app_files(load_config(tmp_path / "missing.toml"), [], [], NOW, None,
                         hook_runner=FakeRunner())
    assert calls == []  # status 保存失敗時は hook を評価しない


class StopLoop(Exception):
    pass


class FakeClock:
    def __init__(self, limit):
        self.now = 0.0
        self.limit = limit

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.now >= self.limit:
            raise StopLoop


@pytest.mark.parametrize("paused", [True, False])
def test_run_loop_connects_hook_runner(monkeypatch, tmp_path, paused):
    clock = FakeClock(limit=0.5)
    monkeypatch.setattr(refresh, "time", clock)
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(cli.app_watchdog, "check", lambda: None)
    monkeypatch.setattr(providers, "fetch_all", lambda now=None, enabled=None: [])
    written = []
    rendered = []
    def render(cards, now, cfg, layout, recommendation=None, offset=None,
               service_status=None, scale=1.0, burn_mode=frozenset()):
        rendered.append((scale, burn_mode))
        return Image.new("RGB", (8, 8))
    monkeypatch.setattr(cli, "_render_frame", render)
    monkeypatch.setattr(cli, "_output", lambda *args: None)
    monkeypatch.setattr(cli, "write_frame", lambda img: None)
    monkeypatch.setattr(cli, "write_status", lambda payload: written.append(payload))
    calls = []

    closed = []

    class FakeRunner:
        def handle_status(self, cfg, previous, current, now):
            calls.append(current)

        def close(self):
            closed.append(True)

    monkeypatch.setattr(cli, "HookRunner", FakeRunner)
    config = tmp_path / "config.toml"
    config.write_text(
        f'[display]\npaused = {str(paused).lower()}\n[poll]\ninterval = 60\nredraw = 10\n'
        '[hooks]\nenabled = true\nargv = ["/dummy-hook"]\n',
        encoding="utf-8")
    with pytest.raises(StopLoop):
        cli.main(["--config", str(config), "--no-screen",
                  "--history", str(tmp_path / "history.jsonl"), "run"])
    assert rendered == ([] if paused else [(1.0, frozenset())])
    assert len(written) == 1
    assert len(calls) == 1  # run の status 保存成功後にだけ評価される
    assert closed == [True]  # 例外・終了時に実行中 hook を片付ける


def test_once_does_not_create_hook_runner(monkeypatch, tmp_path):
    created = []

    class FakeRunner:
        def __init__(self):
            created.append(self)

    monkeypatch.setattr(cli, "HookRunner", FakeRunner)
    monkeypatch.setattr(providers, "fetch_all", lambda now=None, enabled=None: [
        ProviderUsage("glm", "GLM", [Window("glm", "5h", "5h", 10.0, None, timedelta(hours=5))], None, NOW)])
    monkeypatch.setattr(cli, "_render_frame", lambda *a, **k: Image.new("RGB", (8, 8)))
    monkeypatch.setattr(cli, "_output", lambda *a, **k: None)
    config = tmp_path / "config.toml"
    config.write_text('[hooks]\nenabled = true\nargv = ["/dummy-hook"]\n', encoding="utf-8")
    assert cli.main(["--config", str(config), "--no-screen",
                     "--history", str(tmp_path / "history.jsonl"), "once"]) == 0
    assert created == []

def test_routing_check_and_notifications_plan_do_not_create_hook_runner(monkeypatch, tmp_path, capsys):
    created = []

    class FakeRunner:
        def __init__(self):
            created.append(self)

    monkeypatch.setattr(cli, "HookRunner", FakeRunner)
    config = tmp_path / "config.toml"
    config.write_text('[hooks]\nenabled = true\nargv = ["/dummy-hook"]\n', encoding="utf-8")
    cli.main(["--config", str(config), "routing", "check", "glm"])
    capsys.readouterr()

    import io
    payload = {"previous": None, "current": {}, "now": NOW.isoformat(), "notified": []}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["--config", str(config), "notifications-plan"]) == 0
    capsys.readouterr()
    assert created == []




def _wait_until(predicate, timeout=2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def test_disabled_hooks_create_no_ledger_thread_lock_or_process(tmp_path, monkeypatch):
    cfg = load_config(tmp_path / "missing.toml")  # hooks.enabled の既定は false
    assert cfg.hooks.enabled is False
    starts = []
    monkeypatch.setattr(hooks_mod.process, "start", lambda *a, **k: starts.append((a, k)))
    ledger_path = tmp_path / "hooks-ledger.json"
    lock_path = tmp_path / "hooks-execution.lock"
    dispatcher = HookDispatcher(lock_path=lock_path)
    runner = HookRunner(HookLedger(ledger_path), dispatcher)
    try:
        runner.handle_status(cfg, None, {"cards": [OVER_CARD]}, NOW)
    finally:
        runner.close()
    assert not ledger_path.exists()
    assert not lock_path.exists()
    assert dispatcher._thread is None
    assert starts == []


def test_handle_status_does_not_wait_for_ledger_lock(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'cat > "$1"\n')
    cfg, runner = _runner(tmp_path, script, extra_argv=(tmp_path / "out",))
    finished = []

    def call():
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]}, NOW)
        finished.append(True)

    try:
        with config_lock(runner.ledger.path):
            worker = threading.Thread(target=call)
            worker.start()
            worker.join(0.5)
            blocked_while_locked = worker.is_alive()
        worker.join(2.0)
        assert not blocked_while_locked  # 台帳ロックは dispatcher スレッドだけが待つ
        assert finished == [True]
        assert runner.dispatcher.wait_idle(2.0) is True
    finally:
        runner.close()


def test_credit_event_key_is_digest_in_stdin_and_ledger(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'cat > "$1"\n')
    out = tmp_path / "payload.json"
    cfg, runner = _runner(tmp_path, script, events=("credit",), extra_argv=(out,))
    title = "secret credit title"
    try:
        runner.handle_status(cfg, None, {"cards": []}, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True
        current = {"cards": [], "reset_credits": {
            "glm": [{"title": title, "expires_at": RESET}]}}
        runner.handle_status(cfg, None, current, NOW + timedelta(seconds=1))
        assert runner.dispatcher.wait_idle(5.0) is True
    finally:
        runner.close()

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["kind"] == "credit"
    assert len(payload["key"]) == 64 and all(c in "0123456789abcdef" for c in payload["key"])
    assert title not in json.dumps(payload)
    ledger_text = (tmp_path / "hooks-ledger.json").read_text(encoding="utf-8")
    assert title not in ledger_text
    assert "credit|" not in ledger_text


def test_oversized_event_is_recorded_without_process_start(tmp_path, monkeypatch):
    long_id = "glm:" + "x" * 5000
    go = dict(GO_CARD, id=long_id)
    over = dict(go, status="over")
    script = _write_executable(tmp_path / "hook.sh", 'cat > "$1"\n')
    cfg, runner = _runner(tmp_path, script, extra_argv=(tmp_path / "out",))
    starts = []
    monkeypatch.setattr(hooks_mod.process, "start", lambda *a, **k: starts.append((a, k)))
    try:
        runner.handle_status(cfg, {"cards": [go]}, {"cards": [go]}, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True
        runner.handle_status(cfg, {"cards": [go]}, {"cards": [over]},
                             NOW + timedelta(seconds=1))
        assert runner.dispatcher.wait_idle(2.0) is True
    finally:
        runner.close()

    assert starts == []
    period = int(datetime.fromisoformat(RESET).timestamp() / 300)
    digest = hooks_mod._digest(f"status|{long_id}|{period}|over")
    state = json.loads((tmp_path / "hooks-ledger.json").read_text(encoding="utf-8"))
    assert digest in state["entries"]  # 起動しない入力を毎周回再評価しない


def test_events_filter_sends_only_selected_kinds(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'cat >> "$1"\n')
    out = tmp_path / "payloads.jsonl"
    cfg, runner = _runner(tmp_path, script, events=("reset",), extra_argv=(out,))
    changed_reset = dict(GO_CARD, resets_at="2026-01-03T00:00:00+00:00")
    over_after_reset = dict(changed_reset, status="over")
    try:
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]}, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [changed_reset]},
                             NOW + timedelta(seconds=1))
        assert runner.dispatcher.wait_idle(2.0) is True
        runner.handle_status(cfg, {"cards": [changed_reset]}, {"cards": [over_after_reset]},
                             NOW + timedelta(seconds=2))
        assert runner.dispatcher.wait_idle(2.0) is True
    finally:
        runner.close()

    payloads = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [payload["kind"] for payload in payloads] == ["reset"]  # status は絞り込みで出ない


def test_hooks_default_events_exclude_desktop_only_notifications(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", 'cat >> "$1"\n')
    out = tmp_path / "payloads.jsonl"
    cfg, runner = _runner(tmp_path, script, events=HOOK_EVENTS, extra_argv=(out,))
    before = {"cards": [GO_CARD]}
    after = {"cards": [OVER_CARD],
             "provider_fetches": {"codex": {"error": "HTTP 401", "error_kind": "relogin"}},
             "windows": [dict(GO_CARD, length=86400, projected_leftover=25)]}
    try:
        runner.handle_status(cfg, before, before, NOW)
        assert runner.dispatcher.wait_idle(2.0)
        runner.handle_status(cfg, before, after, NOW)
        assert runner.dispatcher.wait_idle(2.0)
    finally:
        runner.close()
    payloads = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [payload["kind"] for payload in payloads] == ["status"]


@pytest.mark.parametrize("change", ["argv", "events"])
def test_config_change_discards_unstarted_previous_generation(tmp_path, monkeypatch, change):
    script = _write_executable(tmp_path / "hook.sh", "exit 0\n")
    replacement = _write_executable(tmp_path / "replacement.sh", "exit 0\n")
    cfg, runner = _runner(tmp_path, script)
    started = []
    release_first = threading.Event()

    class FakeStdin:
        def write(self, data):
            pass

        def close(self):
            pass

    class FakeProc:
        def __init__(self, index):
            self.index = index
            self.stdin = FakeStdin()

    def fake_start(popen, argv, **kwargs):
        proc = FakeProc(len(started) + 1)
        started.append((argv, proc))
        return proc

    def fake_wait_exit(proc, timeout):
        if proc.index == 1:
            assert release_first.wait(2.0)
        return 0

    monkeypatch.setattr(hooks_mod.process, "start", fake_start)
    monkeypatch.setattr(hooks_mod.process, "wait_exit", fake_wait_exit)
    exhausted = dict(OVER_CARD, status="exhausted")
    try:
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]}, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [OVER_CARD]},
                             NOW + timedelta(seconds=1))
        assert _wait_until(lambda: len(started) == 1)
        runner.handle_status(cfg, {"cards": [OVER_CARD]}, {"cards": [exhausted]},
                             NOW + timedelta(seconds=2))
        assert _wait_until(lambda: len(runner.dispatcher._queue) == 1)

        if change == "argv":
            cfg.hooks.argv = [str(replacement)]
        else:
            cfg.hooks.events = ["reset"]
        runner.handle_status(cfg, {"cards": [exhausted]}, {"cards": [exhausted]},
                             NOW + timedelta(seconds=3))
        release_first.set()
        assert runner.dispatcher.wait_idle(3.0) is True
    finally:
        release_first.set()
        runner.close()

    assert len(started) == 1  # 実行中だった 1 件だけ。旧世代の未開始分は捨てる
    assert started[0][0] == [str(script)]


def test_legacy_plaintext_ledger_keys_are_migrated_to_digest(tmp_path):
    path = tmp_path / "ledger.json"
    raw_key = "credit|glm|secret credit title|2026-01-02T00:00:00+00:00"
    digest = hooks_mod._digest(raw_key)
    path.write_text(json.dumps({"version": 1, "primed": "fingerprint",
                                "entries": {raw_key: NOW.timestamp() + 3600}}),
                    encoding="utf-8")
    path.chmod(0o644)
    ledger = HookLedger(path)

    assert ledger.prepare("fingerprint", [raw_key], NOW) == (True, [])
    text = path.read_text(encoding="utf-8")
    state = json.loads(text)
    assert list(state["entries"]) == [digest]
    assert raw_key not in text
    assert "secret credit title" not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("text", [
    "{ broken",
    '{"version": 1, "primed": "fingerprint", "entries": []}',
])
def test_unreadable_or_unknown_ledger_is_preserved_and_not_overwritten(tmp_path, text):
    path = tmp_path / "ledger.json"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    ledger = HookLedger(path)

    with pytest.raises(hooks_mod.LedgerUnavailable):
        ledger.prepare("fingerprint", ["key-1"], NOW)
    with pytest.raises(hooks_mod.LedgerUnavailable):
        ledger.prepare("fingerprint", ["key-1"], NOW)

    assert path.read_text(encoding="utf-8") == text  # 退避も上書きもしない
    assert list(tmp_path.glob("ledger.json.corrupt-*")) == []


def test_non_regular_ledger_path_is_not_opened_or_replaced(tmp_path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO を作れないプラットフォーム")
    path = tmp_path / "ledger.json"
    os.mkfifo(path)
    ledger = HookLedger(path)
    started = time.monotonic()
    with pytest.raises(hooks_mod.LedgerUnavailable):
        ledger.prepare("fingerprint", ["key-1"], NOW)
    assert time.monotonic() - started < 1.0
    assert stat.S_ISFIFO(path.stat().st_mode)


def test_execution_lock_contention_drops_event_without_waiting(monkeypatch, tmp_path):
    starts = []

    def contention(fd):
        raise BlockingIOError()

    monkeypatch.setattr(hooks_mod, "_lock_fd", contention)
    monkeypatch.setattr(hooks_mod.process, "start", lambda *a, **k: starts.append((a, k)))
    lock_path = tmp_path / "shared-hook.lock"
    dispatcher = HookDispatcher(lock_path=lock_path)
    try:
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status"}) is True
        assert dispatcher.wait_idle(2.0) is True
    finally:
        dispatcher.close()
    assert starts == []  # 別 run がロックを持っていても待たずに捨てる
    assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600


def test_execution_lock_contention_in_separate_process_drops_hook(tmp_path):
    marker = tmp_path / "ran"
    hook = _write_executable(tmp_path / "hook.sh", 'echo ran > "$1"\n')
    child = tmp_path / "child.py"
    child.write_text(
        "import sys\n"
        "import quotacanvas.hooks as hooks\n"
        "dispatcher = hooks.HookDispatcher(lock_path=sys.argv[1])\n"
        "assert dispatcher.enqueue([sys.argv[2], sys.argv[3]], {'kind': 'status'})\n"
        "assert dispatcher.wait_idle(5.0)\n"
        "dispatcher.close()\n",
        encoding="utf-8")
    lock_path = tmp_path / "shared.lock"
    env = dict(os.environ)
    src = Path(__file__).resolve().parents[1] / "src"
    env["PYTHONPATH"] = str(src) + os.pathsep + env.get("PYTHONPATH", "")

    fd = hooks_mod._open_lock_file(lock_path)
    hooks_mod._lock_fd(fd)
    proc = subprocess.Popen(
        [sys.executable, str(child), str(lock_path), str(hook), str(marker)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=env)
    try:
        try:
            assert proc.wait(timeout=5.0) == 0  # ロック解放を待たずに終わる
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
    finally:
        hooks_mod._unlock_fd(fd)
        os.close(fd)
    assert not marker.exists()  # best-effort: 競合したイベントは後から実行しない


def test_close_stops_running_hook(tmp_path):
    script = _write_executable(tmp_path / "hook.sh", "sleep 30\n")
    dispatcher = HookDispatcher(timeout=30.0, lock_path=tmp_path / "hook.lock")
    try:
        assert dispatcher.enqueue([str(script)], {"kind": "status"}) is True
        assert _wait_until(lambda: dispatcher._current is not None)
        proc = dispatcher._current
        started = time.monotonic()
        dispatcher.close()
        assert time.monotonic() - started < 4.0
        assert hooks_mod.process.exit_code(proc) is not None
    finally:
        dispatcher.close()


def test_config_reload_invalidate_discards_unstarted_generation_immediately(monkeypatch, tmp_path):
    script = _write_executable(tmp_path / "hook.sh", "exit 0\n")
    cfg, runner = _runner(tmp_path, script)
    started = []
    release_first = threading.Event()

    class FakeStdin:
        def write(self, data):
            pass

        def close(self):
            pass

    class FakeProc:
        def __init__(self, index):
            self.index = index
            self.stdin = FakeStdin()

    def fake_start(popen, argv, **kwargs):
        proc = FakeProc(len(started) + 1)
        started.append((argv, proc))
        return proc

    def fake_wait_exit(proc, timeout):
        if proc.index == 1:
            assert release_first.wait(2.0)
        return 0

    monkeypatch.setattr(hooks_mod.process, "start", fake_start)
    monkeypatch.setattr(hooks_mod.process, "wait_exit", fake_wait_exit)
    exhausted = dict(OVER_CARD, status="exhausted")
    try:
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [GO_CARD]}, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True
        runner.handle_status(cfg, {"cards": [GO_CARD]}, {"cards": [OVER_CARD]},
                             NOW + timedelta(seconds=1))
        assert _wait_until(lambda: len(started) == 1)
        runner.handle_status(cfg, {"cards": [OVER_CARD]}, {"cards": [exhausted]},
                             NOW + timedelta(seconds=2))
        assert _wait_until(lambda: len(runner.dispatcher._queue) == 1)

        # 設定ファイルの再読込を検知した時点 (次の status 保存前) に未開始分を捨てる。
        runner.invalidate()
        assert len(runner.dispatcher._queue) == 0
        release_first.set()
        assert runner.dispatcher.wait_idle(3.0) is True
    finally:
        release_first.set()
        runner.close()

    assert len(started) == 1  # 実行中だったものだけ。未開始の旧世代は起動しない


def test_close_after_lock_before_start_never_starts_process(monkeypatch, tmp_path):
    dispatcher = HookDispatcher(lock_path=tmp_path / "hook.lock")
    entered_lock = threading.Event()
    allow_worker = threading.Event()
    starts = []
    original_acquire = dispatcher._acquire_execution_lock

    def pause_after_acquire(job):
        fd = original_acquire(job)
        if fd is not None:
            entered_lock.set()
            assert allow_worker.wait(2.0)
        return fd

    monkeypatch.setattr(dispatcher, "_acquire_execution_lock", pause_after_acquire)
    monkeypatch.setattr(hooks_mod.process, "start", lambda *a, **k: starts.append((a, k)))
    closing = None
    try:
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status"}) is True
        assert entered_lock.wait(2.0)
        closing = threading.Thread(target=dispatcher.close)
        closing.start()
        assert _wait_until(lambda: dispatcher._closed, timeout=1.0)
        allow_worker.set()
        closing.join(3.0)
        assert not closing.is_alive()
    finally:
        allow_worker.set()
        if closing is not None:
            closing.join(3.0)
        dispatcher.close()
    assert starts == []  # close が先なら、ロック取得済みでも process.start に入らない


def test_queue_full_credit_event_is_not_reevaluated_in_same_run(monkeypatch, tmp_path):
    config = _config_file(tmp_path, [Path("/bin/echo")], events=("credit",))
    cfg = load_config(config)
    ledger = HookLedger(tmp_path / "hooks-ledger.json")
    dispatcher = HookDispatcher(queue_limit=1, lock_path=tmp_path / "hooks-execution.lock")
    runner = HookRunner(ledger, dispatcher)
    started = []
    release_first = threading.Event()

    class FakeStdin:
        def write(self, data):
            pass

        def close(self):
            pass

    class FakeProc:
        def __init__(self, index):
            self.index = index
            self.stdin = FakeStdin()

    def fake_start(popen, argv, **kwargs):
        proc = FakeProc(len(started) + 1)
        started.append(proc)
        return proc

    def fake_wait_exit(proc, timeout):
        if proc.index == 1:
            assert release_first.wait(2.0)
        return 0

    monkeypatch.setattr(hooks_mod.process, "start", fake_start)
    monkeypatch.setattr(hooks_mod.process, "wait_exit", fake_wait_exit)
    current = {"cards": [], "reset_credits": {
        "glm": [{"title": "reset", "expires_at": RESET}]}}
    try:
        runner.handle_status(cfg, None, {"cards": []}, NOW)
        assert runner.dispatcher.wait_idle(2.0) is True

        # 実行中 1 件と pending 1 件で行列を埋める (queue_limit=1)。
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status", "key": "first"}) is True
        assert _wait_until(lambda: len(started) == 1)
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status", "key": "second"}) is True
        assert len(dispatcher._queue) == 1

        runner.handle_status(cfg, {"cards": []}, current, NOW + timedelta(seconds=1))
        assert len(dispatcher._queue) == 1  # credit は満杯で捨てられた
        release_first.set()
        assert dispatcher.wait_idle(3.0) is True
        assert len(started) == 2  # 埋めていた直接ジョブ 2 件だけ

        # credit は previous に依存せず毎回候補になるが、同じ run では再評価しない。
        runner.handle_status(cfg, current, current, NOW + timedelta(seconds=2))
        assert dispatcher.wait_idle(1.0) is True
        assert len(started) == 2
    finally:
        release_first.set()
        runner.close()


def test_non_regular_status_path_is_not_read_in_run_write(tmp_path, monkeypatch):
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO を作れないプラットフォーム")
    status_path = tmp_path / "status.json"
    os.mkfifo(status_path)
    monkeypatch.setattr(cli, "STATUS_PATH", status_path)
    monkeypatch.setattr(cli, "write_status", lambda payload: None)
    config = tmp_path / "config.toml"
    config.write_text('[hooks]\nenabled = true\nargv = ["/dummy-hook"]\n', encoding="utf-8")

    class FakeRunner:
        def handle_status(self, cfg, previous, current, now):
            pass

    finished = []
    errors = []

    def call():
        try:
            cli._write_app_files(load_config(config), [], [], NOW, None,
                                 hook_runner=FakeRunner())
            finished.append(True)
        except Exception as exc:  # noqa: BLE001 - テストでメインへ返す
            errors.append(exc)

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    worker.join(1.0)
    assert finished == [True]  # FIFO の blocking open で止まらない
    assert errors == []
    assert stat.S_ISFIFO(status_path.stat().st_mode)


def test_deeply_nested_existing_status_does_not_stop_run_write(tmp_path, monkeypatch):
    status_path = tmp_path / "status.json"
    depth = 1200
    status_path.write_text(
        '{"x":' + "[" * depth + "0" + "]" * depth + "}",
        encoding="utf-8")
    monkeypatch.setattr(cli, "STATUS_PATH", status_path)
    monkeypatch.setattr(cli, "write_status", lambda payload: None)
    config = tmp_path / "config.toml"
    config.write_text('[hooks]\nenabled = true\nargv = ["/dummy-hook"]\n', encoding="utf-8")

    class FakeRunner:
        def handle_status(self, cfg, previous, current, now):
            pass

    cli._write_app_files(load_config(config), [], [], NOW, None,
                         hook_runner=FakeRunner())


def test_unknown_ledger_version_is_preserved_and_not_overwritten(tmp_path):
    path = tmp_path / "ledger.json"
    original = json.dumps({"version": 2, "primed": "future", "entries": {}})
    path.write_text(original, encoding="utf-8")
    path.chmod(0o600)
    ledger = HookLedger(path)

    with pytest.raises(hooks_mod.LedgerUnavailable):
        ledger.prepare("fingerprint", ["key-1"], NOW)

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.glob("ledger.json.corrupt-*")) == []


@pytest.mark.parametrize("version", [1.0, True, "1", 2])
def test_ledger_version_must_be_exactly_integer_one(tmp_path, version):
    path = tmp_path / "ledger.json"
    state = {"version": version, "primed": "future-secret", "entries": {}}
    original = json.dumps(state)
    path.write_text(original, encoding="utf-8")
    path.chmod(0o600)

    with pytest.raises(hooks_mod.LedgerUnavailable) as excinfo:
        HookLedger(path).prepare("fingerprint", ["key-1"], NOW)

    assert path.read_text(encoding="utf-8") == original
    message = str(excinfo.value)
    assert "future-secret" not in message
    assert str(version) not in message  # 台帳の内容や値をログへ渡さない


def test_ledger_missing_version_is_preserved(tmp_path):
    path = tmp_path / "ledger.json"
    original = json.dumps({"primed": "future-secret", "entries": {}})
    path.write_text(original, encoding="utf-8")
    path.chmod(0o600)

    with pytest.raises(hooks_mod.LedgerUnavailable) as excinfo:
        HookLedger(path).prepare("fingerprint", ["key-1"], NOW)

    assert path.read_text(encoding="utf-8") == original
    assert "future-secret" not in str(excinfo.value)


def test_corrupt_ledger_error_uses_fixed_reason_without_content(tmp_path):
    path = tmp_path / "ledger.json"
    text = '{"version": 1, "entries": {"secret-key": broken'
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)

    with pytest.raises(hooks_mod.LedgerUnavailable) as excinfo:
        HookLedger(path).prepare("fingerprint", ["key-1"], NOW)

    message = str(excinfo.value)
    assert "secret-key" not in message
    assert "broken" not in message


def test_process_start_is_ordered_inside_dispatcher_state_lock(monkeypatch, tmp_path):
    dispatcher = HookDispatcher(lock_path=tmp_path / "hook.lock")
    probe_results = []

    class FakeStdin:
        def write(self, data):
            pass

        def close(self):
            pass

    class FakeProc:
        stdin = FakeStdin()

    def fake_start(popen, argv, **kwargs):
        acquired = []

        def probe():
            got = dispatcher._condition.acquire(blocking=False)
            acquired.append(got)
            if got:
                dispatcher._condition.release()

        probe_thread = threading.Thread(target=probe)
        probe_thread.start()
        probe_thread.join(1.0)
        assert not probe_thread.is_alive()
        probe_results.append(acquired[0])
        return FakeProc()

    monkeypatch.setattr(hooks_mod.process, "start", fake_start)
    monkeypatch.setattr(hooks_mod.process, "wait_exit", lambda proc, timeout: 0)
    try:
        assert dispatcher.enqueue(["/bin/echo"], {"kind": "status"}) is True
        assert dispatcher.wait_idle(2.0) is True
    finally:
        dispatcher.close()

    # close / set_generation と同じ条件ロックを process.start が保持している。
    # ロック外で起動する旧実装では別スレッドから取得できる。
    assert probe_results == [False]


def test_failed_baseline_observation_is_not_new_after_later_prime(monkeypatch, tmp_path):
    cfg = load_config(_config_file(tmp_path, [Path("/bin/echo")], events=("credit",)))
    ledger = HookLedger(tmp_path / "hooks-ledger.json")
    dispatcher = HookDispatcher(lock_path=tmp_path / "hooks-execution.lock")
    runner = HookRunner(ledger, dispatcher)
    started = []
    write_calls = 0
    real_write = ledger._write

    def fail_first_write(state):
        nonlocal write_calls
        write_calls += 1
        if write_calls == 1:
            raise OSError("simulated ledger write failure")
        return real_write(state)

    class FakeStdin:
        def write(self, data):
            pass

        def close(self):
            pass

    class FakeProc:
        stdin = FakeStdin()

    def fake_start(popen, argv, **kwargs):
        proc = FakeProc()
        started.append(proc)
        return proc

    monkeypatch.setattr(ledger, "_write", fail_first_write)
    monkeypatch.setattr(hooks_mod.process, "start", fake_start)
    monkeypatch.setattr(hooks_mod.process, "wait_exit", lambda proc, timeout: 0)
    credit = {"cards": [], "reset_credits": {
        "glm": [{"title": "reset", "expires_at": RESET}]}}
    empty = {"cards": []}
    try:
        runner.handle_status(cfg, None, credit, NOW)
        assert dispatcher.wait_idle(2.0) is True
        assert write_calls == 1  # 最初の基準値保存は失敗する

        runner.handle_status(cfg, credit, empty, NOW + timedelta(seconds=1))
        assert dispatcher.wait_idle(2.0) is True
        assert write_calls == 2  # イベントが無い状態で基準値保存に成功する

        # 最初の基準値で観測したキーは、保存失敗後に消えて再出現しても新規扱いしない。
        runner.handle_status(cfg, empty, credit, NOW + timedelta(seconds=2))
        assert dispatcher.wait_idle(2.0) is True
        assert started == []
    finally:
        runner.close()


def test_atomic_write_private_mode_is_used_at_creation(tmp_path, monkeypatch):
    target = tmp_path / "private.json"
    create_modes = []
    real_open = os.open

    def spy_open(path, flags, mode=0o777, *args, **kwargs):
        if str(path).endswith(".tmp"):
            create_modes.append(mode)
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy_open)
    atomic_write(target, lambda handle: handle.write(b"{}"), mode=0o600)

    assert create_modes == [0o600]  # fchmod 前の permissive window がない
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_sigterm_handler_raises_system_exit_for_run_cleanup():
    with pytest.raises(SystemExit) as excinfo:
        cli._sigterm_system_exit(signal.SIGTERM, None)
    assert excinfo.value.code == 128 + signal.SIGTERM


def test_seen_keys_expire_at_ledger_boundary_without_refreshing(tmp_path, monkeypatch):
    cfg, runner = _runner(tmp_path, _write_executable(tmp_path / "hook", "exit 0\n"))
    candidate = {"kind": "status", "key": "synthetic", "card": OVER_CARD}
    monkeypatch.setattr(hooks_mod, "plan", lambda *args: [candidate])
    runner.handle_status(cfg, None, {}, NOW)
    assert runner.dispatcher.wait_idle(2)
    key = hooks_mod.prepare_event(candidate).key
    runner.invalidate()
    runner.handle_status(cfg, None, {}, NOW + hooks_mod.LEDGER_TTL - timedelta(seconds=1))
    assert runner.dispatcher.wait_idle(2)
    assert key in runner._seen_keys
    runner.handle_status(cfg, None, {}, NOW + hooks_mod.LEDGER_TTL)
    assert runner._seen_keys[key] == (NOW + hooks_mod.LEDGER_TTL).timestamp()
    runner.close()


def test_unexpired_seen_keys_uses_ledger_ttl_without_mutation():
    now = NOW.timestamp()
    seen = {"expired": now - hooks_mod.LEDGER_TTL.total_seconds(),
            "fresh": now - hooks_mod.LEDGER_TTL.total_seconds() + 1}
    assert hooks_mod._unexpired_seen_keys(seen, now) == {"fresh": seen["fresh"]}
    assert len(seen) == 2
