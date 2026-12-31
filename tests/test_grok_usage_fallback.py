"""billing API の応答を使えないときの `grok usage --json` への切り替えのテスト。

grok CLI は一時フォルダに作る偽のシェルスクリプトに差し替え、billing API は
http_get_json を差し替える。実際の grok CLI・auth.json・ネットワークには触れない
(PATH に本物の grok があっても _find_grok_cli を差し替えるので起動しない)。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import config
from quotacanvas.providers import _grok_usage, grok
from quotacanvas.providers._base import ResponseTooLarge

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
RESET = datetime(2026, 10, 26, 1, 0, tzinfo=timezone.utc)
TOKEN = "dummy-token"
EMAIL = "someone@example.test"

USAGE = {"status": "ok", "plan": "Pro", "period": "weekly", "usedPercent": 42.5,
         "resetsAt": "2026-10-26T01:00:00Z", "partialFailure": None}

FAKE_CLI = """#!/bin/sh
printf '%s\\n' "$*" >> "$GROK_HOME/calls"
if [ "$1" = "--version" ]; then cat "$GROK_HOME/version"; exit 0; fi
env > "$GROK_HOME/env"
if [ -f "$GROK_HOME/hook" ]; then . "$GROK_HOME/hook"; fi
cat "$GROK_HOME/output"
exit "$(cat "$GROK_HOME/exit")"
"""


def login(**extra):
    entry = {"key": TOKEN, "user_id": "user-1", "email": EMAIL,
             "expires_at": "2099-01-01T00:00:00Z"}
    entry.update(extra)
    return {"https://auth.example.test::client": entry}


class Fake:
    def __init__(self, home, monkeypatch):
        self.home = home
        self.payload = {}
        self.error = None
        self.script = home / "grok-fake"
        self.script.write_text(FAKE_CLI)
        self.script.chmod(0o700)
        self.write("version", "grok 2.0.25 (abc) [stable]\n")
        self.write("exit", "0")
        self.output(USAGE)
        self.auth(login())
        monkeypatch.setattr(grok, "_find_grok_cli", lambda path=None: str(self.script))
        monkeypatch.setattr(grok, "http_get_json", self.http)

    def write(self, name, text):
        (self.home / name).write_text(text)

    def output(self, value):
        self.write("output", value if isinstance(value, str) else json.dumps(value))

    def auth(self, value):
        self.write("auth.json", json.dumps(value))

    def http(self, url, headers):
        if self.error is not None:
            raise self.error
        return self.payload

    @property
    def calls(self):
        path = self.home / "calls"
        return path.read_text().splitlines() if path.exists() else []


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    for module, names in ((grok, ("_cooldown_until", "_child", "_refresh_thread")),
                          (_grok_usage, ("_child", "_retry_at"))):
        for name in names:
            monkeypatch.setattr(module, name, None)
    monkeypatch.setattr(grok, "_refresh_mode", "cli")
    monkeypatch.setattr(grok, "_usage_opted_in", True, raising=False)
    monkeypatch.setattr(grok, "_spawn_refresh_thread", lambda: True)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    home = tmp_path / "grok-home"
    home.mkdir()
    monkeypatch.setenv("GROK_HOME", str(home))
    return Fake(home, monkeypatch)


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid", code, "Error", None, None)


def bad_json():
    return json.JSONDecodeError("bad", "<html>", 0)


def assert_fallback_used(usage):
    assert usage.error is None and usage.name == "Grok"
    (window,) = usage.windows
    assert (window.id, window.used_percent, window.resets_at, window.length) == \
        ("grok:weekly", 42.5, RESET, timedelta(days=7))


# ------------------------------------------------------------ switching

@pytest.mark.parametrize("error", [
    bad_json(), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
    ResponseTooLarge("large"), http_error(404), http_error(410), http_error(426),
], ids=["json", "utf8", "large", "404", "410", "426"])
def test_unreadable_or_incompatible_response_uses_cli(fake, error):
    fake.error = error
    assert_fallback_used(grok.fetch(NOW))
    assert fake.calls == ["--version", "usage --json"]


@pytest.mark.parametrize("payload", [
    {}, [], None, {"config": "changed"},
    {"config": {"creditUsagePercent": "not-a-number",
                "currentPeriod": {"start": "2026-10-19T00:00:00Z",
                                  "end": "2026-10-26T00:00:00Z"}}},
    {"config": {"productUsage": [{"product": "GrokBuild", "usagePercent": 1.0}]}},
], ids=["empty", "list", "null", "config-type", "value", "no-window"])
def test_wrong_shape_uses_cli(fake, payload):
    fake.payload = payload
    assert_fallback_used(grok.fetch(NOW))
    assert fake.calls == ["--version", "usage --json"]


def test_readable_response_never_starts_cli(fake):
    fake.payload = {"config": {"creditUsagePercent": 10.0, "currentPeriod": {
        "start": "2026-10-19T00:00:00Z", "end": "2026-10-26T00:00:00Z"}}}
    assert grok.fetch(NOW).windows[0].used_percent == 10.0
    assert fake.calls == []


@pytest.mark.parametrize("error", [
    http_error(429), http_error(500), http_error(503), http_error(400),
    urllib.error.URLError("down"), TimeoutError(),
], ids=["429", "500", "503", "400", "network", "timeout"])
def test_other_failures_do_not_use_cli(fake, error):
    fake.error = error
    with pytest.raises(type(error)) as caught:
        grok.fetch(NOW)
    assert caught.value is error
    assert fake.calls == []


@pytest.mark.parametrize("code", [401, 403])
def test_auth_errors_do_not_use_cli_fallback(fake, code):
    fake.error = http_error(code)
    with pytest.raises(grok.CredentialError):
        grok.fetch(NOW)
    assert fake.calls == []


@pytest.mark.parametrize("mode", ["off", None])
def test_disabled_modes_keep_the_original_failure(fake, monkeypatch, mode):
    monkeypatch.setattr(grok, "_refresh_mode", mode)
    fake.error = bad_json()
    with pytest.raises(json.JSONDecodeError):
        grok.fetch(NOW)
    assert fake.calls == []


# ------------------------------------------------------------ CLI output

@pytest.mark.parametrize("output", [
    "not json", "[]", "", {"status": "modelEndpoint"},
    dict(USAGE, status="error"),
    dict(USAGE, partialFailure="billing"),
    {k: v for k, v in USAGE.items() if k != "partialFailure"},
    dict(USAGE, usedPercent=101), dict(USAGE, usedPercent=-1),
    dict(USAGE, usedPercent=True), dict(USAGE, usedPercent="42"),
    dict(USAGE, usedPercent=None), dict(USAGE, usedPercent=float("nan")),
    dict(USAGE, period="monthly"), dict(USAGE, period=None),
    dict(USAGE, resetsAt="soon"),
])
def test_unusable_cli_output_keeps_the_original_failure(fake, output):
    fake.output(output)
    original = bad_json()
    fake.error = original
    with pytest.raises(json.JSONDecodeError) as caught:
        grok.fetch(NOW)
    assert caught.value is original


@pytest.mark.parametrize("used", [0, 100])
def test_cli_bounds_and_missing_reset_are_accepted(fake, used):
    fake.output(dict(USAGE, usedPercent=used, resetsAt=None))
    (window,) = grok.fetch(NOW).windows
    assert (window.used_percent, window.resets_at) == (used, None)


def test_no_window_response_keeps_original_message_when_cli_fails(fake):
    fake.write("exit", "1")
    usage = grok.fetch(NOW)
    assert usage.windows == [] and usage.error == "利用枠の情報を取得できない"
    assert fake.calls == ["--version", "usage --json"]


@pytest.mark.parametrize("version", [
    "grok 1.0.116\n", "grok dev\n", "",
    # アップデート通知の版は grok 自身の版ではない
    "A new version is available: 2.1.0\n",
    "A new version is available: 2.1.0\ngrok 1.0.116 (abc) [stable]\n",
    "grok 2.1.0 is available\ngrok dev\n",
    "grok dev\nUpdate: 1.0.116 -> 2.1.0\n",
])
def test_old_or_unknown_cli_version_never_runs_usage(fake, version):
    fake.write("version", version)
    fake.error = bad_json()
    with pytest.raises(json.JSONDecodeError):
        grok.fetch(NOW)
    assert fake.calls == ["--version"]


# ------------------------------------------------------------ same login

@pytest.mark.parametrize("auth", [
    {**login(), "https://accounts.example.test": {"key": "other", "user_id": "u2"}},
    login(principal_type="Team"),
    login(team_id="team-9"),
    login(key="switched-after-request"),
], ids=["two-logins", "team", "team-id-only", "token-changed"])
def test_ambiguous_login_does_not_start_cli(fake, monkeypatch, auth):
    fake.auth(auth)
    monkeypatch.setattr(grok, "_read_entry", lambda now=None: (TOKEN, None))
    fake.error = bad_json()
    with pytest.raises(json.JSONDecodeError):
        grok.fetch(NOW)
    assert fake.calls == []


@pytest.mark.parametrize("after", [
    login(user_id="user-2", key="new"), login(team_id="team-9"),
    login(email="other@example.test"), {},
], ids=["user", "team-id", "email", "logout"])
def test_login_changed_during_cli_discards_value(fake, after):
    fake.write("next-auth", json.dumps(after))
    fake.write("hook", 'cp "$GROK_HOME/next-auth" "$GROK_HOME/auth.json"\n')
    fake.error = bad_json()
    with pytest.raises(json.JSONDecodeError):
        grok.fetch(NOW)


def test_token_renewed_by_cli_for_the_same_user_is_accepted(fake):
    fake.write("next-auth", json.dumps(login(key="renewed")))
    fake.write("hook", 'cp "$GROK_HOME/next-auth" "$GROK_HOME/auth.json"\n')
    fake.error = bad_json()
    assert_fallback_used(grok.fetch(NOW))


def test_unnamed_login_requires_an_unchanged_token(fake):
    unnamed = {"scope": {"key": TOKEN}}
    fake.auth(unnamed)
    fake.write("next-auth", json.dumps({"scope": {"key": "renewed"}}))
    fake.write("hook", 'cp "$GROK_HOME/next-auth" "$GROK_HOME/auth.json"\n')
    fake.error = bad_json()
    with pytest.raises(json.JSONDecodeError):
        grok.fetch(NOW)


# ------------------------------------------------------------ process safety

def test_child_environment_has_no_api_keys_and_an_absolute_grok_home(
        fake, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "dummy-api-key")
    monkeypatch.setenv("GROK_CODE_XAI_API_KEY", "dummy-api-key")
    monkeypatch.chdir(fake.home.parent)
    monkeypatch.setenv("GROK_HOME", fake.home.name)
    fake.error = bad_json()
    assert_fallback_used(grok.fetch(NOW))
    env = (fake.home / "env").read_text().splitlines()
    assert "GROK_HOME=%s" % fake.home in env
    assert not any("dummy-api-key" in line for line in env)


@pytest.mark.parametrize("limit, value, hook", [
    ("CLI_TIMEOUT", 1.0, "sleep 30\n"),
    ("OUTPUT_LIMIT", 16, ""),
], ids=["timeout", "overflow"])
def test_cli_limits_stop_the_process(fake, monkeypatch, limit, value, hook):
    monkeypatch.setattr(_grok_usage, limit, value)
    fake.write("hook", hook)
    fake.error = bad_json()
    started = time.monotonic()
    with pytest.raises(json.JSONDecodeError):
        grok.fetch(NOW)
    assert time.monotonic() - started < 10
    assert _grok_usage._child is None


def test_failed_cli_is_not_retried_immediately(fake):
    fake.write("exit", "1")
    fake.error = bad_json()
    for _ in range(3):
        with pytest.raises(json.JSONDecodeError):
            grok.fetch(NOW)
    assert fake.calls == ["--version", "usage --json"]


def test_busy_cli_is_skipped(fake):
    fake.error = bad_json()
    with _grok_usage.CLI_LOCK:
        with pytest.raises(json.JSONDecodeError):
            grok.fetch(NOW)
    assert fake.calls == []


def test_token_refresh_holds_the_cli_lock(monkeypatch):
    locked = []
    monkeypatch.setattr(grok, "_refresh_via_cli",
                        lambda: locked.append(_grok_usage.CLI_LOCK.locked()) or False)
    grok._refresh_worker()
    assert locked == [True]
    assert not _grok_usage.CLI_LOCK.locked()


def test_turning_off_stops_a_running_usage_command(fake):
    fake.write("hook", ': > "$GROK_HOME/running"\nsleep 30\n')
    fake.error = bad_json()
    caught = []

    def run():
        try:
            grok.fetch(NOW)
        except json.JSONDecodeError as exc:
            caught.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 10
    while not (fake.home / "running").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    grok.set_token_refresh("off")
    thread.join(10)
    assert not thread.is_alive() and len(caught) == 1
    assert _grok_usage._child is None


@pytest.mark.parametrize("exit_status", ["0", "1"])
def test_logs_contain_no_secrets_or_cli_output(fake, caplog, exit_status):
    fake.write("exit", exit_status)
    fake.output(dict(USAGE, note="private-output"))
    fake.error = bad_json()
    with caplog.at_level("DEBUG"):
        try:
            grok.fetch(NOW)
        except json.JSONDecodeError:
            pass
    for secret in (TOKEN, EMAIL, "private-output", "user-1"):
        assert secret not in caplog.text


@pytest.mark.parametrize("version", [
    "grok 2.0.25\n",
    "A new version is available: 3.0.0\ngrok 2.0.25 (abc) [stable]\n",
], ids=["bare", "after-notice"])
def test_own_version_line_is_accepted(fake, version):
    fake.write("version", version)
    assert_fallback_used(grok.fetch(NOW))


@pytest.mark.parametrize("line, opted_in", [
    ("", False), ('token_refresh = "cli"\n', True), ('token_refresh = "off"\n', False),
], ids=["omitted", "cli", "off"])
def test_usage_command_needs_an_explicit_cli_setting(fake, tmp_path, line, opted_in):
    path = tmp_path / "config.toml"
    path.write_text("[providers.grok]\nenabled = true\n" + line)
    loaded = config.load_config(path).providers
    grok.set_token_refresh(loaded.grok_token_refresh,
                           explicit=loaded.grok_token_refresh_explicit)
    usage = grok.fetch(NOW)
    assert bool(usage.windows) is opted_in
    assert fake.calls == (["--version", "usage --json"] if opted_in else [])


@pytest.mark.parametrize("line, explicit", [
    ("", False), ('token_refresh = "cli"\n', True),
], ids=["omitted", "cli"])
def test_saving_settings_does_not_invent_the_opt_in(tmp_path, line, explicit):
    path = tmp_path / "config.toml"
    path.write_text("[providers.grok]\nenabled = true\n" + line)
    original = config.config_to_dict(config.load_config(path))
    # JSON の形は変えない。省略していても実効値を返す
    assert original["providers"]["grok"]["token_refresh"] == "cli"

    # 画面の保存 (apply-json) と丸ごと保存 (set-json) の両方
    edited = json.loads(json.dumps(original))
    edited["providers"]["grok"]["enabled"] = False
    config.apply_config_changes(original, edited, path)
    assert config.load_config(path).providers.grok_token_refresh_explicit is explicit
    config.save_config(config.config_from_dict(edited), path)
    assert config.load_config(path).providers.grok_token_refresh_explicit is explicit


def test_saved_opt_in_follows_the_file(tmp_path):
    path = tmp_path / "config.toml"

    def declared():
        return config.load_config(path).providers.grok_token_refresh_explicit

    def change(value):
        original = config.config_to_dict(config.load_config(path))
        edited = json.loads(json.dumps(original))
        if value is None:
            del edited["providers"]["grok"]["token_refresh"]
        else:
            edited["providers"]["grok"]["token_refresh"] = value
        config.apply_config_changes(original, edited, path)

    config.save_config(config.config_from_dict({}), path)  # 新規作成
    assert not declared()
    path.write_text('[providers.grok]\ntoken_refresh = "off"\n')
    change("cli")
    assert declared()
    change(None)
    assert not declared()
