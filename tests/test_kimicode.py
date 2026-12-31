"""Kimi Code quota fixtures and entry-point tests with fake keys and transport."""

import json
import tomllib
from datetime import datetime, timedelta, timezone
from io import BytesIO
from urllib.error import HTTPError

import pytest

from quotacanvas import cli, detect_cache, gate, providers
from quotacanvas.config import ConfigError, config_from_dict, config_to_dict, format_toml
from quotacanvas.history import History
from quotacanvas.providers import _base, kimicode
from quotacanvas.render import PanelSpec, _layout_columns

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
RESET_5H = "2026-12-01T04:23:13.716839300Z"
RESET_MONTH = "2027-01-01T09:00:00+09:00"
MODERN = {
    "usages": {
        "limit_5h": {"used_ratio": "0.125", "reset_time": RESET_5H},
        "limit_month_total": {"used_ratio": 0.75, "reset_time": RESET_MONTH},
        "limit_month_code": {"used_ratio": 0.5},
    },
}


def test_modern_shared_monthly_and_code_breakdown():
    by_key = {w.key: w for w in kimicode.parse_usage(MODERN)}
    assert set(by_key) == {"5h", "monthly", "monthly_code"}
    assert by_key["5h"].used_percent == 12.5
    assert by_key["5h"].resets_at == NOW.replace(hour=4, minute=23, second=13, microsecond=716839)
    assert by_key["monthly"].label == "共有月間"
    assert by_key["monthly"].used_percent == 75
    assert by_key["monthly"].resets_at == NOW.replace(year=2027, month=1)
    assert by_key["monthly_code"].used_percent == 50
    assert by_key["monthly_code"].part_of == "monthly"


def test_monthly_length_follows_calendar_month_and_keeps_key():
    response = {"usages": {
        "limit_month_total": {"used_ratio": 0.5,
                              "reset_time": "2027-01-01T00:00:00Z"},
        "limit_month_code": {"used_ratio": 0.25},
    }}
    by_key = {w.key: w for w in kimicode.parse_usage(
        response, datetime(2026, 12, 15, tzinfo=timezone.utc))}
    assert set(by_key) == {"monthly", "monthly_code"}
    assert by_key["monthly"].length == timedelta(days=31)
    assert by_key["monthly_code"].length == timedelta(days=31)

    response["usages"]["limit_month_total"]["reset_time"] = "2027-02-28T08:00:00Z"
    by_key = {w.key: w for w in kimicode.parse_usage(
        response, datetime(2027, 2, 1, tzinfo=timezone.utc))}
    assert by_key["monthly"].key == "monthly"
    assert by_key["monthly"].length == timedelta(days=28)
    assert by_key["monthly_code"].length == timedelta(days=28)


def test_modern_weekly_only_when_returned_and_valid():
    response = {"usages": dict(MODERN["usages"], limit_7d={"used_ratio": 0})}
    weekly, = [w for w in kimicode.parse_usage(response) if w.key == "weekly"]
    assert weekly.used_percent == 0 and weekly.resets_at is None


def test_mixed_legacy_usage_does_not_invent_weekly_with_new_monthly():
    response = dict(MODERN, usage={"limit": "100", "remaining": "100"})
    by_key = {w.key: w for w in kimicode.parse_usage(response)}
    assert set(by_key) == {"5h", "monthly", "monthly_code"}
    assert by_key["5h"].used_percent == 12.5
    assert by_key["monthly"].used_percent == 75
    assert by_key["monthly_code"].used_percent == 50
    assert by_key["monthly_code"].part_of == "monthly"


def test_mixed_keeps_explicit_weekly_from_new_or_legacy_limits():
    base = dict(MODERN, usage={"limit": "100", "remaining": "100"})
    explicit = dict(base, usages=dict(MODERN["usages"], limit_7d={"used_ratio": 0.3}))
    by_key = {w.key: w for w in kimicode.parse_usage(explicit)}
    assert by_key["weekly"].used_percent == 30

    legacy_limit = dict(base, limits=[
        {"window": {"duration": 7, "timeUnit": "TIME_UNIT_DAY"},
         "detail": {"limit": 100, "used": 40, "resetTime": RESET_MONTH}},
    ])
    by_key = {w.key: w for w in kimicode.parse_usage(legacy_limit)}
    assert by_key["weekly"].used_percent == 40
    assert by_key["weekly"].resets_at == NOW.replace(year=2027, month=1)


def test_legacy_counts_usage_and_window_metadata():
    data = {
        "usage": {"limit": "200", "remaining": "125", "reset_time": RESET_MONTH},
        "limits": [
            {"window": {"duration": 1, "timeUnit": "TIME_UNIT_HOUR"},
             "detail": {"limit": 200, "used": 150}},
            {"window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
             "detail": {"limit": "200", "used": "250", "resetTime": RESET_5H}},
        ],
    }
    windows = kimicode.parse_usage(data)
    assert [(w.key, w.used_percent) for w in windows] == [("5h", 100), ("weekly", 37.5)]
    assert windows[0].resets_at.microsecond == 716839
    data["usages"] = {"limit_5h": MODERN["usages"]["limit_5h"]}
    assert kimicode.parse_usage(data)[0].used_percent == 12.5


@pytest.mark.parametrize("value", [None, True, [], "NaN", "Infinity", "", -0.01, "1.01"])
def test_invalid_ratio_does_not_become_zero(value):
    response = {"usages": dict(MODERN["usages"], limit_5h={"used_ratio": value})}
    assert [w.key for w in kimicode.parse_usage(response)] == ["monthly", "monthly_code"]


@pytest.mark.parametrize("response", [
    [],
    {"usages": {"limit_month_code": {"used_ratio": 0.3}}},
    {"usage": {"limit": "200", "used": True, "remaining": "201"}},
    {"limits": [{"detail": {"limit": "200", "used": -1, "remaining": "NaN"}}]},
])
def test_no_usable_window_is_parse_failure(response):
    with pytest.raises(ValueError, match="no valid Kimi Code quota windows"):
        kimicode.parse_usage(response)


def test_kimicode_config_keeps_moonshot_independent():
    default = config_from_dict({})
    assert default.providers.active_kimicode_region is None
    assert config_to_dict(default)["providers"]["kimicode"] == {
        "enabled": False, "windows": [], "region": "international",
    }
    assert "kimi" in default.providers.enabled()
    cfg = config_from_dict({"providers": {"kimi": {"enabled": False},
                                         "kimicode": {"enabled": True, "region": "china"}}})
    assert "kimi" not in cfg.providers.enabled() and "kimicode" in cfg.providers.enabled()
    assert cfg.providers.active_kimicode_region == "china"
    round_trip = config_from_dict(tomllib.loads(format_toml(cfg)))
    assert config_to_dict(round_trip)["providers"] == config_to_dict(cfg)["providers"]


@pytest.mark.parametrize("region", ["https://example.test", 0, [], {"region": "china"}])
def test_config_rejects_invalid_regions(region):
    with pytest.raises(ConfigError):
        config_from_dict({"providers": {"kimicode": {"region": region}}})


@pytest.mark.parametrize("region, host", [("international", "api.kimi.ai"), ("china", "api.kimi.com")])
def test_poller_uses_selected_region_and_dedicated_credentials(monkeypatch, tmp_path, region, host):
    requests = []
    key_slots = []

    def read_key(provider):
        key_slots.append(provider)
        return None

    def transport(request, timeout):
        requests.append((request.get_method(), request.full_url, request.get_header("Authorization")))
        return BytesIO(json.dumps(MODERN).encode())

    monkeypatch.setattr(_base.keychain, "read_available", read_key)
    monkeypatch.setattr(_base, "_open_with_retry", transport)
    monkeypatch.setenv("MOONSHOT_API_KEY", "dummy-moonshot-key")
    monkeypatch.setenv("KIMI_CODE_API_KEY", "dummy-kimi-code-key")
    poller = cli.Poller(History(tmp_path / "history.jsonl"), enabled={"kimicode"},
                        record=False, kimicode_region=region)
    usage, = poller.fetch(NOW)
    assert usage.provider == "kimicode" and usage.error is None
    assert key_slots == ["kimicode"]
    assert requests == [("GET", f"https://{host}/coding/v1/usages", "Bearer dummy-kimi-code-key")]
    assert gate.default_workers({"windows": [{"provider": "kimicode", "id": "kimicode:5h"}]}) == {}


def test_bad_regional_key_is_not_sent_to_other_region(monkeypatch):
    calls = []
    monkeypatch.setattr(_base.keychain, "read_available", lambda provider: "dummy-kimi-code-key")

    def reject(url, headers):
        calls.append(url)
        raise HTTPError(url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(kimicode, "http_get_json", reject)
    row, = providers.fetch_all(NOW, enabled={"kimicode"}, kimicode_region="china")
    assert row.error_kind == "relogin"
    assert calls == ["https://api.kimi.com/coding/v1/usages"]


def test_detect_stays_local_until_enabled_with_dedicated_key(monkeypatch, tmp_path, capsys):
    calls = []
    monkeypatch.setattr(_base.keychain, "read_available", lambda provider: None)
    monkeypatch.setattr(kimicode, "http_get_json", lambda url, headers: calls.append(url) or MODERN)
    for var in ("KIMI_CODE_API_KEY", "MOONSHOT_API_KEY", "KIMI_AUTH_TOKEN"):
        monkeypatch.setenv(var, "dummy-" + var.lower())
    path = tmp_path / "config.toml"
    args = ["detect", "--config", str(path), "--service", "kimicode", "--json"]

    assert cli.main(args) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["detected"] and row["needs_key"] and row["windows"] == []
    assert not calls
    assert providers.fetch_all(NOW, enabled={"kimicode"}) == []

    path.write_text('[display]\nlanguage = "en"\n[providers.kimicode]\nenabled = true\nregion = "china"\n')
    assert cli.main(args) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["windows"] == [{"key": "5h", "label": "5h"},
                              {"key": "monthly", "label": "Shared monthly"}]
    assert calls == ["https://api.kimi.com/coding/v1/usages"]

    monkeypatch.delenv("KIMI_CODE_API_KEY")
    assert cli.main(args) == 0
    row, = json.loads(capsys.readouterr().out)
    assert not row["detected"] and row["error"] == "API key not set"
    missing, = providers.fetch_all(NOW, enabled={"kimicode"}, kimicode_region="china")
    assert missing.error_kind == "unconfigured"
    assert len(calls) == 1


def test_small_panel_shows_shared_monthly_and_five_hours(tmp_path):
    usage = kimicode.ProviderUsage("kimicode", "Kimi Code", kimicode.parse_usage(MODERN), None, NOW)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    cols = _layout_columns(cards, [PanelSpec(main="kimicode", size="small")])
    panel = cols[0][1][0]
    assert panel["main"][1].window.key == "monthly"
    assert panel["second"][2].window.key == "5h"
    assert [w.key for w, _ in panel["parts"]] == ["monthly_code"]


def test_old_detect_cache_includes_local_kimicode_row(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KIMI_CODE_API_KEY", "dummy-kimi-code-key")
    old = {"provider": "kimi", "name": "Kimi (Moonshot)", "detected": False,
           "needs_key": True, "windows": []}
    detect_cache.write_cache([old], NOW)
    path = tmp_path / "config.toml"
    path.write_text("[providers.kimicode]\nenabled = true\n")

    calls = []
    monkeypatch.setattr(kimicode, "http_get_json", lambda *args: calls.append(args) or MODERN)
    assert cli.main(["detect", "--config", str(path), "--cached", "--json"]) == 0
    moonshot, code = json.loads(capsys.readouterr().out)["services"]
    assert moonshot["provider"] == "kimi"
    assert code["provider"] == "kimicode" and code["detected"] and code["windows"] == []
    assert not calls
