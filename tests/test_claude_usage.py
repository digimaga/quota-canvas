from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas.i18n import t
from quotacanvas.models import Balance, ResetCredit
from quotacanvas.providers import claude

NOW = datetime(2030, 1, 10, tzinfo=timezone.utc)
RESET = "2030-01-12T09:00:00+09:00"
RESET_AT = datetime(2030, 1, 12, tzinfo=timezone.utc)


def test_flat_weekly_windows_preserve_newer_scoped_limits():
    def window(used):
        return {"utilization": used, "resets_at": RESET}

    _, windows = claude.parse_claude({
        "seven_day": window(11),
        "seven_day_opus": window(22),
        "seven_day_sonnet": window(33),
        "seven_day_oauth_apps": window(44),
        "seven_day_routines": window(55),
        "limits": [
            {"kind": "weekly_scoped", "percent": 66, "resets_at": RESET,
             "scope": {"model": {"display_name": "Opus"}}},
            {"kind": "weekly_scoped", "percent": 77, "resets_at": RESET,
             "scope": {"model": {"display_name": "Fable"}}, "is_active": False},
            {"kind": "weekly_scoped", "scope": {"model": []}, "percent": 20},
        ],
    })

    # seven_day があれば OAuth Apps は別の窓にしない (is_active でも絞り込まない)
    assert [(w.key, w.used_percent) for w in windows] == [
        ("weekly", 11), ("weekly_opus", 66), ("weekly_fable", 77),
        ("weekly_sonnet", 33), ("weekly_routines", 55),
    ]
    assert all(w.resets_at == RESET_AT and w.length == timedelta(days=7) for w in windows)


def test_oauth_apps_stands_in_for_weekly_only_when_seven_day_key_is_missing():
    data = {"five_hour": {"utilization": 5},
            "seven_day_oauth_apps": {"utilization": 44, "resets_at": RESET}}
    _, windows = claude.parse_claude(data)
    assert [(w.key, w.label, w.used_percent) for w in windows] == [
        ("5h", t("providers.window.five_hours"), 5),
        ("weekly", t("providers.window.weekly"), 44),
    ]
    assert windows[1].resets_at == RESET_AT and windows[1].length == timedelta(days=7)


@pytest.mark.parametrize("seven_day", [None, {"utilization": None}, {}, [], "broken"])
def test_oauth_apps_is_not_used_when_seven_day_key_exists(seven_day):
    """seven_day のキーがあれば、値が null や壊れていても OAuth Apps で代用しない。"""
    data = {"five_hour": {"utilization": 5}, "seven_day": seven_day,
            "seven_day_oauth_apps": {"utilization": 44, "resets_at": RESET}}
    _, windows = claude.parse_claude(data)
    assert [(w.key, w.used_percent) for w in windows] == [("5h", 5)]


def test_oauth_apps_never_becomes_its_own_window():
    _, windows = claude.parse_claude({
        "seven_day": {"utilization": 0},
        "seven_day_oauth_apps": {"utilization": 99},
    })
    assert [(w.key, w.used_percent) for w in windows] == [("weekly", 0)]
    _, windows = claude.parse_claude({"seven_day_oauth_apps": {"utilization": "bad"}})
    assert windows == []


@pytest.mark.parametrize("alias", ["seven_day_claude_routines", "claude_routines", "routines",
                                   "routine", "seven_day_cowork", "cowork"])
def test_routines_alias_recovers_when_preferred_field_is_malformed(alias):
    _, windows = claude.parse_claude({
        "seven_day_opus": {"utilization": 0},
        "seven_day_sonnet": {"utilization": float("nan")},
        "seven_day_oauth_apps": {"utilization": True},
        "seven_day_routines": {"utilization": -1},
        alias: {"utilization": 12},
    })
    assert [(w.key, w.used_percent) for w in windows] == [
        ("weekly_opus", 0), ("weekly_routines", 12),
    ]


def _grant(**fields):
    return {"paused": False, "resets_left": 1, **fields}


def test_fetch_maps_claude_balances_and_available_reset_credits(monkeypatch):
    payload = {
        "five_hour": {"utilization": 10},
        "extra_usage": {"is_enabled": True, "used_credits": 234, "monthly_limit": 1000,
                        "currency": " eur "},
        "iguana_necktie": {"limit_dollars": 50, "used_dollars": 25, "remaining_dollars": 20,
                           "resets_at": RESET, "locked_reason": ""},
        "cedar_ember": {"eligible": True, "grants": [
            _grant(),
            _grant(resets_left=2, resets_total=3, starts_at=NOW.isoformat(), ends_at=RESET,
                   usable_now=False, grant_id="dummy-grant-handle"),
            _grant(starts_at=RESET, ends_at="2030-01-20T00:00:00Z"),
            _grant(ends_at=NOW.isoformat()),
            _grant(paused=True),
            _grant(paused=None),
            _grant(resets_left=True),
            _grant(resets_left=0),
            _grant(resets_left=3, resets_total=2),
            _grant(starts_at="corrupt"),
            _grant(ends_at="0001-01-01T00:00:00+01:00"),
            None,
        ]},
    }
    monkeypatch.setattr(claude, "_refresh_mode", "off")
    monkeypatch.setattr(claude, "read_claude_credentials", lambda: ("dummy-token", "max"))
    monkeypatch.setattr(claude, "http_get_json", lambda url, headers: payload)

    usage = claude.fetch(NOW)

    assert usage.name == "Claude Max"
    assert usage.windows[0].used_percent == 10
    assert usage.balances == [Balance("EUR", 2.34, t("providers.monthly_usage")),
                              Balance("USD", 20, "Cloud credits")]
    title = t("providers.reset_credit")
    assert usage.reset_credits == [ResetCredit(title, NOW, RESET_AT),
                                   ResetCredit(title, NOW, RESET_AT),
                                   ResetCredit(title, None, None)]


@pytest.mark.parametrize("grants", [[_grant(resets_left=51)], [_grant()] * 201,
                                    [_grant(resets_left=49), _grant(resets_left=2)]])
def test_excessive_reset_inventory_is_ignored(grants):
    assert claude._parse_reset_credits({"eligible": True, "grants": grants}, NOW) == []


@pytest.mark.parametrize("updates", [
    {"locked_reason": "dummy-gate"}, {"resets_at": NOW.isoformat()},
    {"resets_at": "dummy-date"}, {"used_dollars": True}, {"limit_dollars": 0},
    {"remaining_dollars": float("inf")}, {"remaining_dollars": 51},
])
def test_unavailable_or_malformed_cloud_credit_is_ignored(updates):
    payload = {"limit_dollars": 50, "used_dollars": 25, **updates}
    assert claude._cloud_credits_balance(payload, NOW) is None


def test_cloud_credit_uses_dollars_and_extra_usage_requires_true_enabled():
    assert claude._cloud_credits_balance(
        {"limit_dollars": 50, "used_dollars": 25.5}, NOW,
    ) == Balance("USD", 24.5, "Cloud credits")
    assert claude._extra_usage_balance({"is_enabled": True, "used_credits": 0}) == Balance(
        "USD", 0, t("providers.monthly_usage"),
    )
    assert claude._extra_usage_balance({"is_enabled": 1, "used_credits": 300}) is None
    assert claude._extra_usage_balance({"is_enabled": True, "used_credits": "nan"}) is None
