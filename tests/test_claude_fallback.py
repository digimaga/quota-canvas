"""Claude の予備の取得経路 (ステータスライン / 対話画面の /usage) のテスト。

claude の代わりに test_claude_status_touch の偽スクリプトを PTY で起動する。
実際の claude / キーチェーン / ネットワークには触れない。
"""

from __future__ import annotations

import io
import json
import stat
import sys
import threading
import urllib.error
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quotacanvas import cli, gate, providers, status
from quotacanvas.config import load_config
from quotacanvas.history import History
from quotacanvas.providers import _claude_fallback as fallback
from quotacanvas.providers import claude
from test_claude_status_touch import QUIET, install

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
LOGIN = fallback.login_id("tok")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in fallback.OTHER_LOGIN_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in (("_refresh_mode", "cli"), ("_child", None), ("_status_child", None),
                        ("_refresh_thread", None), ("_last_expiry", None),
                        ("_usage_handoff", None), ("_api_reading", None), ("_api_resets", None),
                        ("STATUS_TIMEOUT", 15.0), ("STATUS_STARTUP_QUIET", QUIET),
                        ("STATUS_INPUT_QUIET", QUIET), ("STATUS_QUIET", QUIET),
                        ("STATUS_MIN_HOLD", QUIET), ("STATUS_EXIT_GRACE", 10.0)):
        monkeypatch.setattr(claude, name, value)
    login(monkeypatch, "tok")


def login(monkeypatch, token):
    monkeypatch.setattr(claude, "_read_keychain_payload", lambda: (token, "max", None))


def statusline(now=NOW, five=23.5, seven=41.2, five_in=timedelta(hours=2)):
    return json.dumps({
        "session_id": "dummy-session", "cwd": "/example/project",
        "transcript_path": "/example/transcript.jsonl",
        "rate_limits": {
            "five_hour": {"used_percentage": five,
                          "resets_at": int((now + five_in).timestamp())},
            "seven_day": {"used_percentage": seven,
                          "resets_at": int((now + timedelta(days=3)).timestamp())},
        }}).encode()


def primary(now=NOW, five=20, seven=40):
    """statusline() と同じ reset を持つ API の応答。"""
    return {"five_hour": {"utilization": five,
                          "resets_at": (now + timedelta(hours=2)).isoformat()},
            "seven_day": {"utilization": seven,
                          "resets_at": (now + timedelta(days=3)).isoformat()}}


def prime(monkeypatch, **kwargs):
    """NOW の 1 分前に API で読めた状態にする。"""
    api(monkeypatch, primary(**kwargs))
    claude.fetch(NOW - timedelta(minutes=1))


def used(usage):
    return {w.key: w.used_percent for w in usage.windows}


@pytest.fixture
def probes(monkeypatch):
    calls = []
    monkeypatch.setattr(claude, "_spawn_usage_probe", calls.append)
    return calls


def api(monkeypatch, result):
    """result が例外なら投げ、それ以外は応答として返す。呼ばれた回数の一覧を返す。"""
    calls = []

    def get(url, headers):
        calls.append(url)
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(claude, "http_get_json", get)
    return calls


def http_error(code, headers=None):
    return urllib.error.HTTPError(claude.CLAUDE_USAGE_URL, code, "x", headers or {}, None)


# -------------------------------------------------------------- status line

def test_statusline_saves_only_rate_limits_privately():
    assert claude.ingest_statusline(statusline(), NOW) == "saved"

    path = fallback.statusline_path()
    data = json.loads(path.read_text())
    assert set(data) == {"login", "observed_at", "windows"}
    assert data["login"] == LOGIN
    for secret in ("dummy-session", "example", '"tok"'):
        assert secret not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("raw", [
    b'{"session_id": "x"}', b"[]",
    statusline(five=101, seven=-1),
    statusline(now=NOW - timedelta(days=8)),  # reset が過去
    b'{"rate_limits": {"five_hour": {"used_percentage": "10", "resets_at": 1}}}',
    b'{"rate_limits": {"five_hour": {"used_percentage": 10, "resets_at": 99999999999}}}',
])
def test_statusline_without_usable_values_is_not_saved(raw):
    assert claude.ingest_statusline(raw, NOW) == "no-data"
    assert not fallback.statusline_path().exists()


def test_statusline_from_other_login_settings_is_refused(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy")
    assert claude.ingest_statusline(statusline(), NOW) == "other-login"
    assert not fallback.statusline_path().exists()


def test_statusline_repeat_keeps_time_and_older_values_are_dropped():
    claude.ingest_statusline(statusline(), NOW)
    later = NOW + timedelta(minutes=5)

    with pytest.MonkeyPatch.context() as patch:  # 同じ値ならキーチェーンを読まない
        patch.setattr(claude, "_read_keychain_payload", lambda: pytest.fail("読んではいけない"))
        assert claude.ingest_statusline(statusline(), later) == "unchanged"
    assert claude.ingest_statusline(statusline(five=20), later) == "stale"
    assert fallback.load_statusline().observed_at == NOW
    assert claude.ingest_statusline(statusline(five=30), later) == "saved"
    assert fallback.load_statusline().observed_at == later


def test_statusline_drop_within_the_same_period_is_refused_after_max_age():
    claude.ingest_statusline(statusline(five=40), NOW)
    later = NOW + timedelta(minutes=11)

    assert claude.ingest_statusline(statusline(five=30), later) == "stale"
    assert fallback.load_statusline().observed_at == NOW
    # 期限が変われば次の期間なので、低い値でも受け取る
    renewed = statusline(five=3, five_in=timedelta(hours=5))
    assert claude.ingest_statusline(renewed, later) == "saved"


def test_statusline_command_reads_stdin_and_keeps_stdout_empty(monkeypatch, capsys):
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(statusline(now))))

    assert cli.main(["claude-statusline"]) == 0

    out = capsys.readouterr()
    assert out.out == ""
    assert "saved" in out.err
    assert fallback.load_statusline().login == LOGIN


def test_statusline_command_does_not_echo_broken_input(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"secret-text")))

    assert cli.main(["claude-statusline"]) == 1
    assert "secret-text" not in capsys.readouterr().err


# ----------------------------------------------------------- switching rules

@pytest.mark.parametrize("failure", [
    http_error(400), http_error(500), http_error(503), urllib.error.URLError("offline"),
    TimeoutError(), ValueError("unexpected"), RuntimeError("unknown"),
])
def test_other_failures_show_stale_statusline_without_cli(monkeypatch, probes, failure):
    prime(monkeypatch)
    claude.ingest_statusline(statusline(), NOW)
    api(monkeypatch, failure)

    usage = claude.fetch(NOW + timedelta(minutes=3))

    assert used(usage) == {"5h": 23.5, "weekly": 41.2}
    assert usage.error is None
    assert usage.stale_error  # 振り分けには使わせない
    assert usage.fetched_at == NOW - timedelta(minutes=1)
    assert probes == []


@pytest.mark.parametrize("failure", [
    http_error(404), http_error(410), http_error(426),
    json.JSONDecodeError("bad", "", 0), UnicodeDecodeError("utf-8", b"x", 0, 1, "bad"),
    [], "text", {},
])
def test_unreadable_endpoint_probes_usage(monkeypatch, probes, failure):
    api(monkeypatch, failure)

    if failure == {}:  # 成功だが枠が無い応答
        assert claude.fetch(NOW).windows == []
    else:
        with pytest.raises((urllib.error.HTTPError, ValueError)):
            claude.fetch(NOW)
    assert probes == [LOGIN]


@pytest.mark.parametrize("failure", [
    http_error(400), http_error(429), http_error(500), urllib.error.URLError("offline"),
    ValueError("unexpected"), RuntimeError("unknown"),
])
def test_other_failures_never_probe(monkeypatch, probes, failure):
    api(monkeypatch, failure)

    with pytest.raises(type(failure)):
        claude.fetch(NOW)
    assert probes == []


@pytest.mark.parametrize("case", [
    "other-login", "too-old", "older-than-api", "no-api", "other-reset", "lower-value",
])
def test_unmatched_statusline_is_not_used(monkeypatch, probes, case):
    if case == "other-reset":
        prime(monkeypatch, now=NOW + timedelta(minutes=2))
    elif case == "lower-value":
        prime(monkeypatch, five=90, seven=90)
    elif case != "no-api":
        prime(monkeypatch)
    claude.ingest_statusline(statusline(), NOW)
    later = NOW + timedelta(minutes=11 if case == "too-old" else 1)
    if case == "other-login":
        login(monkeypatch, "other")
    if case == "older-than-api":
        monkeypatch.setattr(claude, "_primary_ok_at", NOW)
    api(monkeypatch, http_error(500))

    with pytest.raises(urllib.error.HTTPError):
        claude.fetch(later)
    assert probes == []


def test_statusline_only_replaces_matching_windows(monkeypatch, probes):
    prime(monkeypatch)
    claude.ingest_statusline(statusline(five_in=timedelta(minutes=2)), NOW)
    api(monkeypatch, http_error(500))

    assert used(claude.fetch(NOW + timedelta(minutes=3))) == {"5h": 20, "weekly": 41.2}


def test_statusline_does_not_add_a_window_to_a_weekly_plan(monkeypatch, probes):
    api(monkeypatch, {"seven_day": primary()["seven_day"]})
    claude.fetch(NOW - timedelta(minutes=1))
    claude.ingest_statusline(statusline(), NOW)
    api(monkeypatch, http_error(500))

    assert used(claude.fetch(NOW)) == {"weekly": 41.2}


def test_successful_primary_never_probes(monkeypatch, probes):
    api(monkeypatch, {"five_hour": {"utilization": 7}})

    usage = claude.fetch(NOW)

    assert used(usage) == {"5h": 7}
    assert usage.stale_error is None
    assert probes == []
    assert claude._primary_ok_at == NOW


@pytest.mark.parametrize("code", [401, 403])
def test_rejected_login_uses_no_fallback(monkeypatch, probes, code):
    prime(monkeypatch)
    claude.ingest_statusline(statusline(), NOW)
    monkeypatch.setattr(claude, "_refresh_mode", "off")
    api(monkeypatch, http_error(code))

    with pytest.raises(claude.CredentialError):
        claude.fetch(NOW)
    assert probes == []


def test_rate_limit_uses_statusline_and_keeps_waiting(monkeypatch, probes):
    prime(monkeypatch)
    claude.ingest_statusline(statusline(), NOW)
    calls = api(monkeypatch, http_error(429, {"Retry-After": "1800"}))

    assert used(claude.fetch(NOW))["5h"] == 23.5
    held = claude.fetch(NOW + timedelta(minutes=1))
    assert (used(held)["5h"], held.stale_error) == (23.5, "HTTP 429")
    with pytest.raises(urllib.error.HTTPError) as exc:
        claude.fetch(NOW + timedelta(minutes=20))  # 値は古くなったが待機は続く

    assert exc.value.code == 429
    assert 0 < int(exc.value.headers["Retry-After"]) <= 1801
    assert len(calls) == 1
    assert probes == []


def test_rate_limit_without_values_never_probes(monkeypatch, probes):
    api(monkeypatch, http_error(429))

    with pytest.raises(urllib.error.HTTPError):
        claude.fetch(NOW)
    assert probes == []
    assert claude._api_hold_until is None


def usage_sample(monkeypatch, *keys):
    monkeypatch.setattr(claude, "_usage_sample", fallback.Sample(
        LOGIN, NOW, tuple((key, 13.0, None) for key in keys)))


@pytest.mark.parametrize("shown,missing", [("weekly", "5h"), ("5h", "weekly")])
def test_window_absent_from_usage_screen_is_missing(monkeypatch, probes, shown, missing):
    usage_sample(monkeypatch, shown)
    api(monkeypatch, http_error(404))

    usage = claude.fetch(NOW)

    assert used(usage) == {shown: 13.0}
    assert usage.missing_windows == {missing: None}


@pytest.mark.parametrize("empty_between", [False, True])
def test_usage_value_from_before_a_known_reset_is_dropped(monkeypatch, probes, empty_between):
    prime(monkeypatch)  # API が知っている 5h の reset は NOW の 2 時間後
    reset = NOW + timedelta(hours=2)
    if empty_between:  # 枠の無い応答のあとも reset は覚えている
        api(monkeypatch, {})
        claude.fetch(NOW)
    monkeypatch.setattr(claude, "_usage_sample", fallback.Sample(
        LOGIN, reset - timedelta(minutes=2), (("5h", 90.0, None), ("weekly", 13.0, None))))
    api(monkeypatch, http_error(404))

    assert used(claude.fetch(reset - timedelta(minutes=1))) == {"5h": 90.0, "weekly": 13.0}
    usage = claude.fetch(reset + timedelta(minutes=1))

    assert used(usage) == {"weekly": 13.0}
    assert usage.missing_windows == {"5h": None}
    assert usage.fetched_at == reset - timedelta(minutes=2)


def test_usage_value_read_after_a_known_reset_is_kept(monkeypatch, probes):
    prime(monkeypatch)
    after = NOW + timedelta(hours=2, minutes=1)
    monkeypatch.setattr(claude, "_usage_sample",
                        fallback.Sample(LOGIN, after, (("5h", 2.0, None),)))
    api(monkeypatch, http_error(404))

    assert used(claude.fetch(after)) == {"5h": 2.0}


def test_weekly_plan_has_no_missing_short_window(monkeypatch, probes):
    api(monkeypatch, {"seven_day": primary()["seven_day"]})
    claude.fetch(NOW - timedelta(minutes=1))
    usage_sample(monkeypatch, "weekly")
    api(monkeypatch, http_error(404))

    assert claude.fetch(NOW).missing_windows == {}


def test_empty_response_keeps_api_fields_around_usage_values(monkeypatch, probes):
    usage_sample(monkeypatch, "weekly")
    reset = NOW + timedelta(hours=1)
    api(monkeypatch, {"five_hour": {"utilization": None, "resets_at": reset.isoformat()}})

    usage = claude.fetch(NOW)

    assert used(usage) == {"weekly": 13.0}
    assert usage.missing_windows == {"5h": reset}


@pytest.mark.parametrize("result,blank", [
    (http_error(404), {"5h"}),
    ({}, {"5h"}),
    ({"five_hour": None, "seven_day": None}, {"5h"}),
    ({"five_hour": {"utilization": "bad"}}, set()),
])
def test_short_window_without_heading_on_usage_screen_is_blank(monkeypatch, probes, result, blank):
    usage_sample(monkeypatch, "weekly")
    api(monkeypatch, result)

    usage = claude.fetch(NOW)

    assert usage.missing_windows == {"5h": None}
    assert usage.blank_windows == blank


def test_short_window_dropped_from_screen_after_reset_is_not_blank(monkeypatch, probes):
    prime(monkeypatch)
    api(monkeypatch, http_error(404))
    reset = NOW + timedelta(hours=2)
    monkeypatch.setattr(claude, "_usage_sample", fallback.Sample(
        LOGIN, reset - timedelta(minutes=2), (("5h", 90.0, None), ("weekly", 13.0, None))))
    usage = claude.fetch(reset + timedelta(minutes=1))
    assert used(usage) == {"weekly": 13.0}
    assert usage.blank_windows == frozenset()


MEASURED = primary()["five_hour"]
RESET_ONLY = {**MEASURED, "utilization": None}
BROKEN = {"utilization": "bad"}


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("days_ago,short,weekly,expected", [
    (None, None, 13.0, ("go", 87)),
    (1, None, 13.0, ("go", 87)),
    (8, MEASURED, 13.0, ("go", 87)),
    (6, MEASURED, 13.0, ("unknown", 87)),
    (8, RESET_ONLY, 13.0, ("go", 87)),
    (6, RESET_ONLY, 13.0, ("unknown", 87)),
    (8, BROKEN, 13.0, ("go", 87)),
    (6, BROKEN, 13.0, ("unknown", 87)),
    (None, None, 99.0, ("stop", 1)),
])
def test_routing_uses_weekly_only_usage_screen(monkeypatch, tmp_path, probes, restart,
                                               days_ago, short, weekly, expected):
    history = History(tmp_path / "history.jsonl")
    poller = cli.Poller(history, enabled={"claude"})
    monkeypatch.setattr(providers, "fetch_all", lambda now, **kw: [claude.fetch(now)])
    monkeypatch.setattr(gate, "BURN_PATH", tmp_path / "burn.json")
    monkeypatch.setattr(gate, "OFF_PATH", tmp_path / "off.json")
    monkeypatch.setattr(gate, "now_local", lambda: NOW)
    (tmp_path / "config.toml").write_text("[routing]\nenabled = true\n")
    cfg = load_config(tmp_path / "config.toml")
    if days_ago is not None:
        at = NOW - timedelta(days=days_ago)
        api(monkeypatch, {**primary(now=at), "five_hour": short})
        poller.fetch(at)
    if restart:  # API の記憶は消え、前回値と履歴だけが残る
        monkeypatch.setattr(claude, "_api_resets", None)
        monkeypatch.setattr(claude, "_api_reading", None)
        poller = cli.Poller(history, enabled={"claude"})
    monkeypatch.setattr(claude, "_usage_sample", fallback.Sample(
        LOGIN, NOW, (("weekly", weekly, None), ("weekly_fable", 0.0, None))))
    api(monkeypatch, http_error(404))

    usage = poller.fetch(NOW)[0]
    data = status.build_status(cfg, cli.build_cards([usage], history, NOW), [usage], NOW,
                               all_windows=cli.all_window_paces([usage], history, NOW))

    result = data["routing"]["workers"][0]
    assert (result["verdict"], result["remaining"]) == expected


def test_short_window_reset_saved_by_older_version_is_evidence(monkeypatch, probes):
    usage_sample(monkeypatch, "weekly")
    api(monkeypatch, http_error(404))
    usage = claude.fetch(NOW)
    before = NOW - timedelta(days=1)
    previous = replace(usage, fetched_at=before, missing_windows={"5h": NOW})

    assert cli._track_claude_short_window(usage, previous).short_measured_at == before


@pytest.mark.parametrize("mode", ["off", None])
def test_probe_stays_off_when_cli_is_not_allowed(monkeypatch, mode):
    monkeypatch.setattr(claude, "_refresh_mode", mode)

    assert claude._spawn_usage_probe(LOGIN) is False
    assert claude._refresh_thread is None


def test_probe_does_not_overlap_status_refresh(monkeypatch):
    release = threading.Event()
    running = threading.Thread(target=release.wait, daemon=True)
    running.start()
    monkeypatch.setattr(claude, "_refresh_thread", running)
    try:
        assert claude._spawn_usage_probe(LOGIN) is False
    finally:
        release.set()
        running.join(5)


# ------------------------------------------------------------- /usage screen

def screen(*lines, certain=True):
    return [(line, certain) for line in lines]


def test_usage_screen_reads_only_labelled_percentages():
    lines = screen(
        " Current session", " ██████▌            13% used", " Resets 3:59pm", "",
        " Current week (all models)", " ████   8% used", "",
        " Current week (Sonnet only)", " 0% used",
        " 90% of your usage was in long sessions")

    assert fallback.parse_usage_screen(lines) == (
        ("5h", 13.0, None), ("weekly", 8.0, None), ("weekly_sonnet", 0.0, None))


def test_usage_screen_accepts_all_models_week_limit_note():
    lines = screen(
        " Current week (all models) \u00b7 Up to 3x", " █ 8% used",
        " Current week (Sonnet only)", " 0% used")

    assert fallback.parse_usage_screen(lines) == (
        ("weekly", 8.0, None), ("weekly_sonnet", 0.0, None))


def test_usage_screen_keeps_other_week_labels_without_limit_note():
    lines = screen(
        " Current session", " 13% used",
        " Current week (Sonnet only) \u00b7 Up to 3x", " 8% used")

    assert fallback.parse_usage_screen(lines) == (("5h", 13.0, None),)


@pytest.mark.parametrize("lines", [
    screen("Current session", "Loading usage data"),
    screen("Current session", "87% left"),
    screen("Current session", "13% used", "Current week (all models)", "Loading"),
    screen("Current session", "13% used", "Current session", "14% used"),
    screen("Current session", "13% used", certain=False),
    screen("Context window", "13% used"),
    screen("5-hour limit", "13% used", "Current week (all models)", "8% used"),
    screen("Cur", "", "Current week (all models)", "8% used"),
    screen("Current week (all models)", "Current week (Fable", "0% used"),
    screen("Current sessio", "", "Current week (all models)", "8% used"),
    screen("Current week (all models)", "8% used", "Current 5-hour session"),
] + [screen("Current session", "13% used", *notice) for notice in (
    ["Showing last-known usage"], ["Couldn\u2019t refresh usage"], ["couldn't refresh"],
    ["Partial usage data"], ["Usage is rate limited, try again"],
    ["\u2502 Showing last-known \u2502", "\u2502 usage \u2502"],
)] + [screen(f"Current week (all models){suffix}", "8% used") for suffix in (
    " \u00b7 Up to 0x", " \u00b7 Up to 03x", " \u00b7 Up to -1x", " \u00b7 Up to 3.5x",
    " \u00b7 Up to 3", " \u00b7 Up to 3xx", " \u00b7 Up to 3x extra", " \u00b7 Up to 3X",
    " \u00b7 Up to 3 x", " \u00b7 Up to \uff13x", "\u00b7 Up to 3x",
)] + [screen("Current week (Sonnet only) \u00b7 Up to 3x", "8% used")])
def test_usage_screen_rejects_ambiguous_frames(lines):
    assert fallback.parse_usage_screen(lines) == ()


# --------------------------------------------------------------- /usage PTY

USAGE_SCREEN = """
say("> ready")
read_until(b"/usage")
say("\\r\\n> /usage")
read_until(b"\\r")
say("\\x1b]7501;?\\x1b\\\\\\x1b[2J\\x1b[1;1H Current session\\r\\n ██ 13% used\\r\\n\\r\\n"
    " Current week (all models) \\u00b7 Up to 3x\\r\\n █ 8% used\\r\\n")
read_until(b"/exit")
say("\\r\\n> /exit")
read_until(b"\\r")
"""


@pytest.fixture
def refetch(monkeypatch):
    calls = []
    monkeypatch.setattr(claude, "_request_refetch", calls.append)
    return calls


def probe_once(monkeypatch, now):
    with pytest.raises(urllib.error.HTTPError):
        claude.fetch(now)
    claude._refresh_thread.join(30)
    assert not claude._refresh_thread.is_alive()


def test_gone_endpoint_reads_usage_over_pty_once(monkeypatch, tmp_path, refetch):
    fake = install(monkeypatch, tmp_path, USAGE_SCREEN)
    calls = api(monkeypatch, http_error(404))

    probe_once(monkeypatch, datetime.now(timezone.utc))
    usage = claude.fetch(datetime.now(timezone.utc))

    assert used(usage) == {"5h": 13.0, "weekly": 8.0}
    assert len(calls) == 1  # 読めた直後は失敗した API を呼び直さない
    assert used(claude.fetch(datetime.now(timezone.utc))) == {"5h": 13.0, "weekly": 8.0}
    assert len(calls) == 2
    assert [w.resets_at for w in usage.windows] == [None, None]
    assert len(refetch) == 1
    launch, = fake.launches()
    assert "-p" not in launch["argv"]
    assert "CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN" in launch["env"]
    assert fake.typed().startswith("/usage\r")
    assert claude._spawn_usage_probe(LOGIN) is False  # 冷却中
    assert not fallback.statusline_path().exists()


def test_weekly_only_usage_over_pty_marks_short_window_blank(monkeypatch, tmp_path, refetch):
    install(monkeypatch, tmp_path,
            USAGE_SCREEN.replace(" Current session\\r\\n ██ 13% used\\r\\n\\r\\n", ""))
    api(monkeypatch, http_error(404))

    probe_once(monkeypatch, datetime.now(timezone.utc))
    usage = claude.fetch(datetime.now(timezone.utc))

    assert used(usage) == {"weekly": 8.0}
    assert usage.blank_windows == {"5h"}


def test_usage_read_across_a_login_change_is_discarded(monkeypatch, tmp_path, refetch):
    install(monkeypatch, tmp_path, USAGE_SCREEN)
    tokens = iter(["tok", "tok"])
    monkeypatch.setattr(claude, "_read_keychain_payload",
                        lambda: (next(tokens, "other"), "max", None))
    api(monkeypatch, http_error(404))

    probe_once(monkeypatch, datetime.now(timezone.utc))

    assert claude._usage_sample is None
    assert refetch == []


def test_usage_panel_that_never_loads_gives_nothing(monkeypatch, tmp_path, refetch):
    install(monkeypatch, tmp_path, """
        say("> ready")
        read_until(b"/usage")
        say("\\r\\n> /usage")
        read_until(b"\\r")
        say("\\r\\nLoading usage data")
        park()
    """)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 2.0)
    api(monkeypatch, http_error(404))

    probe_once(monkeypatch, datetime.now(timezone.utc))

    assert claude._usage_sample is None
    assert claude._status_child is None
    assert refetch == []
