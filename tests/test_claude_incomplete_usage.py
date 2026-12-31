import json
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import cli, gate, providers, status
from quotacanvas.config import load_config
from quotacanvas.history import History
from quotacanvas.providers import claude
from quotacanvas.recommend import recommend


NOW = datetime(2030, 1, 10, tzinfo=timezone.utc)
RESET = NOW + timedelta(hours=2)
WEEK = {"utilization": 20, "resets_at": (NOW + timedelta(days=4)).isoformat()}
EXHAUSTED = {"utilization": 100, "resets_at": RESET.isoformat()}
MISSING = {"utilization": None, "resets_at": RESET.isoformat()}


@pytest.fixture
def engine(tmp_path, monkeypatch):
    history = History(tmp_path / "history.jsonl")
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[routing]\nenabled = true\n')
    cfg = load_config(cfg_path)
    monkeypatch.setattr(gate, "BURN_PATH", tmp_path / "burn.json")
    monkeypatch.setattr(gate, "OFF_PATH", tmp_path / "off.json")
    path = tmp_path / "status.json"

    def poller():
        return cli.Poller(history, enabled={"claude"})

    def fetch(body, at=NOW, *, plan="max", poll=None):
        monkeypatch.setattr(gate, "now_local", lambda: at)
        monkeypatch.setattr(claude, "http_get_json", lambda *args: body)
        monkeypatch.setattr(providers, "fetch_all", lambda now, **kw: [
            claude._get_usage("dummy-token", plan, now),
        ])
        engine_poller = poll if poll is not None else poller()
        return engine_poller.fetch(at)[0]

    def payload(usage, at=NOW):
        data = status.build_status(
            cfg, cli.build_cards([usage], history, at), [usage], at,
            all_windows=cli.all_window_paces([usage], history, at),
        )
        status.write_status(data, path)
        return data

    return fetch, payload, poller, history, cfg, cfg_path, path


@pytest.mark.parametrize("field", [
    MISSING, [], {"utilization": "bad"}, {"utilization": 120}, {"resets_at": "bad"},
    {"utilizaton": 100}])
def test_incomplete_short_window_keeps_week_visible_without_boost(engine, capsys, field):
    fetch, payload, _, history, _, cfg_path, path = engine
    usage = fetch({"five_hour": field, "seven_day": WEEK})
    data = payload(usage)
    assert [(w["id"], w["remaining"]) for w in data["windows"]] == [("claude:weekly", 80)]
    assert data["cards"][0]["remaining"] == 80
    assert history.samples("claude:5h") == []
    assert recommend([usage], history, NOW, burn={"claude"}) is None

    gate.store_burn(gate.BURN_PATH, "claude", NOW + timedelta(hours=1), NOW)
    args = ["--config", str(cfg_path), "routing", "check", "claude", "--json", "--status", str(path)]
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["verdict"], result["reason"], result["remaining"]) == ("unknown", "missing", 80)


BLANKS = [None, {}, {"utilization": None, "resets_at": None}]


@pytest.mark.parametrize("field", BLANKS)
def test_blank_short_window_never_measured_uses_weekly_window(engine, field):
    fetch, payload, _, _, _, _, _ = engine
    data = payload(fetch({"five_hour": field, "seven_day": WEEK}))
    assert "missing_windows" not in data["provider_fetches"]["claude"]
    result = data["routing"]["workers"][0]
    assert (result["verdict"], result["remaining"]) == ("boost", 80)


@pytest.mark.parametrize("field", BLANKS)
def test_blank_short_window_measured_within_a_week_stays_unknown(engine, field):
    fetch, payload, _, _, _, _, _ = engine
    fetch({"five_hour": {"utilization": 10, "resets_at": RESET.isoformat()}, "seven_day": WEEK})

    def verdict(at):
        week = {**WEEK, "resets_at": (at + timedelta(days=4)).isoformat()}
        return payload(fetch({"five_hour": field, "seven_day": week}, at),
                       at)["routing"]["workers"][0]["verdict"]

    assert verdict(NOW + timedelta(days=7) - timedelta(minutes=1)) == "unknown"
    assert verdict(NOW + timedelta(days=7)) != "unknown"


def test_blank_short_window_keeps_known_exhaustion(engine):
    fetch, payload, _, _, _, _, _ = engine
    reset = NOW + timedelta(days=9)
    fetch({"five_hour": {"utilization": 100, "resets_at": reset.isoformat()}, "seven_day": WEEK})
    at = NOW + timedelta(days=8)
    week = {**WEEK, "resets_at": (at + timedelta(days=4)).isoformat()}
    result = payload(fetch({"five_hour": None, "seven_day": week}, at), at)["routing"]["workers"][0]
    assert (result["verdict"], result["reason"]) == ("stop", "exhausted")


def test_blank_short_window_stays_missing_when_history_cannot_confirm(engine, monkeypatch):
    fetch, _, _, history, _, _, _ = engine
    blank = {"five_hour": None, "seven_day": WEEK}
    history.retention_days = 3
    assert fetch(blank).missing_windows == {"5h": None}
    history.retention_days = 7
    assert fetch(blank).missing_windows == {}

    def unreadable(_path):
        raise PermissionError("history")

    monkeypatch.setattr("quotacanvas.history.file_state", unreadable)
    assert fetch(blank).missing_windows == {"5h": None}


@pytest.mark.parametrize("restart", [False, True])
def test_blank_short_window_measured_only_in_last_good_stays_missing(engine, restart):
    fetch, _, poller, history, _, _, _ = engine
    fetch({"five_hour": {"utilization": 10, "resets_at": RESET.isoformat()}, "seven_day": WEEK})
    history.path.unlink()  # 前回値だけ保存できて、履歴には追記できなかった状態
    poll = poller()
    for minutes in (1, 2, 3):
        usage = fetch({"five_hour": None, "seven_day": WEEK}, NOW + timedelta(minutes=minutes),
                      poll=poller() if restart else poll)
        assert usage.missing_windows == {"5h": None}
    late = fetch({"five_hour": None, "seven_day": WEEK}, NOW + timedelta(days=7), poll=poll)
    assert late.missing_windows == {}


def test_blank_short_window_without_weekly_measurement_stays_missing(engine):
    fetch, _, _, _, _, _, _ = engine
    usage = fetch({"five_hour": None, "seven_day": None})
    assert usage.missing_windows == {"5h": None, "weekly": None}


def test_weekly_only_contract_still_uses_weekly_window(engine):
    fetch, payload, _, _, cfg, _, _ = engine
    cfg.routing.workers = {"claude": ["claude:5h", "claude:weekly"]}
    result = payload(fetch({"seven_day": WEEK}))["routing"]["workers"][0]
    assert (result["verdict"], result["remaining"]) == ("boost", 80)


def test_exhaustion_survives_missing_and_vanished_windows_across_restart(engine):
    fetch, payload, poller, history, cfg, _, _ = engine
    poll = poller()
    assert fetch({"five_hour": EXHAUSTED, "seven_day": WEEK}, poll=poll).windows[0].used_percent == 100
    at = NOW + timedelta(minutes=1)
    fetch({"five_hour": MISSING, "seven_day": WEEK}, at, poll=poll)

    at = RESET - timedelta(minutes=1)
    usage = fetch({"seven_day": WEEK}, at)
    data = payload(usage, at)
    result = data["routing"]["workers"][0]
    assert [window["id"] for window in data["windows"]] == ["claude:weekly"]
    assert (result["verdict"], result["reason"], result["window"]) == ("stop", "exhausted", "claude:5h")
    assert datetime.fromisoformat(result["resets_at"]) == RESET
    assert [s.at for s in history.samples("claude:5h")] == [NOW]
    burn = {"claude": (RESET + timedelta(hours=1)).isoformat()}
    assert gate.evaluate(data, cfg.routing, burn, at).worker("claude").verdict == "stop"
    assert gate.evaluate(data, cfg.routing, {}, RESET).worker("claude").verdict == "boost"
    assert payload(fetch({"seven_day": WEEK}, RESET), RESET)["routing"]["workers"][0]["verdict"] == "boost"


@pytest.mark.parametrize("reply,plan,verdict", [
    ({"five_hour": {"utilization": 0}}, "max", "go"),
    ({"five_hour": {"utilization": None, "resets_at": (RESET + timedelta(hours=1)).isoformat()}},
     "max", "unknown"),
    ({}, "pro", "boost"),
    ({"five_hour": MISSING}, "pro", "unknown"),
])
def test_exhaustion_releases_on_recovery_reset_or_plan_change(engine, reply, plan, verdict):
    fetch, payload, _, _, _, _, _ = engine
    fetch({"five_hour": EXHAUSTED, "seven_day": WEEK})
    at = NOW + timedelta(minutes=1)
    fetch({"five_hour": MISSING, "seven_day": WEEK}, at)
    at += timedelta(minutes=1)
    usage = fetch({"seven_day": WEEK, **reply}, at, plan=plan)
    assert usage.exhausted_window_resets == {}
    assert payload(usage, at)["routing"]["workers"][0]["verdict"] == verdict


@pytest.mark.parametrize("field", ["seven_day", "seven_day_oauth_apps"])
def test_incomplete_weekly_window_also_cannot_boost_with_burn(engine, field):
    fetch, payload, _, _, cfg, _, _ = engine
    usage = fetch({"five_hour": {"utilization": 10, "resets_at": RESET.isoformat()}, field: {}})
    burn = {"claude": (NOW + timedelta(hours=1)).isoformat()}
    result = gate.evaluate(payload(usage), cfg.routing, burn, NOW).worker("claude")
    assert (result.verdict, result.reason, result.remaining) == ("unknown", "missing", 90)


def test_missing_windows_without_measurement_are_still_reported(engine):
    fetch, payload, _, _, _, _, _ = engine
    data = payload(fetch({"five_hour": MISSING}))
    assert data["windows"] == []
    assert data["routing"]["workers"][0]["verdict"] == "unknown"


def test_display_only_readings_do_not_replace_measured_history(engine, monkeypatch):
    from dataclasses import replace

    fetch, payload, poller, history, _, _, _ = engine
    poll = poller()
    primary = fetch({"seven_day": WEEK}, poll=poll)
    previous = poll.last_good["claude"]
    samples = list(history.samples("claude:weekly"))
    overlay = replace(primary, stale_error="HTTP 503", error_kind="transient",
                      windows=[replace(primary.windows[0], used_percent=40)])
    monkeypatch.setattr(providers, "fetch_all", lambda *args, **kwargs: [overlay])
    at = NOW + timedelta(minutes=1)
    shown = poll.fetch(at)[0]
    assert shown.windows[0].used_percent == 40
    assert poll.last_good["claude"] == previous
    assert history.samples("claude:weekly") == samples
    assert payload(shown, at)["routing"]["workers"][0]["verdict"] not in ("boost", "go")
    poll._record_transient_retry("claude", "HTTP 503", "transient", at, from_retry=False)
    due = poll.next_transient_retry()
    assert due is not None
    poll.retry_transient(due, [shown])
    assert poll.next_transient_retry() > due


@pytest.mark.parametrize("partial", [False, True])
def test_reused_claude_observation_does_not_record_a_new_sample(engine, monkeypatch, partial):
    from dataclasses import replace

    fetch, _, poller, history, _, _, _ = engine
    poll = poller()
    usage = fetch({"five_hour": EXHAUSTED, "seven_day": WEEK}, poll=poll)
    samples = list(history.samples("claude:weekly"))
    if partial:
        usage = replace(usage, windows=[w for w in usage.windows if w.key == "weekly"])
    monkeypatch.setattr(providers, "fetch_all", lambda *args, **kwargs: [usage])
    poll.fetch(NOW + timedelta(minutes=10))
    assert history.samples("claude:weekly") == samples
