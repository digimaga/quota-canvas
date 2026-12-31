"""Extra API-key accounts exercised through the CLI and poller with dummy data."""

import io
import json
import shlex
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from quotacanvas import cli, gate, keychain, providers
from quotacanvas.accounts import API_KEY_PROVIDERS, account_identity
from quotacanvas.config import ConfigError, config_from_dict, config_to_dict, load_config, save_config
from quotacanvas.history import History
from quotacanvas.models import Balance, ProviderUsage, ResetCredit, Window
from quotacanvas.notifications import plan as plan_notifications
from quotacanvas.platform_support import security
from quotacanvas.render import (
    BRAND_COLORS, PanelSpec, _brand_color, _layout_columns, auto_layout, calendar_marks, render,
)
from quotacanvas.status import build_status


NOW = datetime(2030, 1, 1, tzinfo=timezone.utc)


def settings(*provider_ids):
    return config_from_dict({"providers": {
        pid: {"accounts": {"work": {}}} for pid in provider_ids
    }})


def test_account_config_roundtrip(tmp_path):
    cfg = config_from_dict({"providers": {"glm": {
        "enabled": False,
        "color": "#123456",
        "accounts": {
            "work": {"windows": ["weekly"]},
            "other": {"enabled": False},
        },
    }}, "routing": {"workers": {"glm-work": ["glm@work:weekly"]}},
        "layout": {"panels": [{"main": "glm@work:weekly"}]}})
    assert cfg.providers.enabled() & {"glm", "glm@work", "glm@other"} == {"glm@work"}
    assert cfg.providers.windows_for("glm@work") == {"weekly"}
    assert cfg.providers.windows_for("glm") == set()
    assert cfg.providers.accounts["glm@work"].name == "work"
    assert account_identity("glm", "claude") == ("glm", "claude", "glm@claude")
    expected = config_to_dict(cfg)
    assert config_to_dict(config_from_dict(expected)) == expected
    path = save_config(cfg, tmp_path / "config.toml")
    assert config_to_dict(load_config(path)) == expected


def test_account_label_is_not_configurable(caplog):
    cfg = config_from_dict({"providers": {"glm": {"accounts": {"work": {"label": "dummy"}}}}})
    assert "providers.glm.accounts.work.label" in caplog.text
    assert "label" not in config_to_dict(cfg)["providers"]["glm"]["accounts"]["work"]
    assert providers.account_provider(cfg.providers.accounts["glm@work"]).name == "GLM · work"


@pytest.mark.parametrize("name", ["", "default", "Work", " work", "a:b", "a@b", "a+b",
                                 ".", "..", "a.b", "a*", "a\n", "仕事", "x" * 41])
def test_invalid_account_names(name):
    assert account_identity("glm", name) is None
    with pytest.raises(ConfigError):
        config_from_dict({"providers": {"glm": {"accounts": {name: {}}}}})


@pytest.mark.parametrize("provider", ["claude", "codex", "gemini", "grok", "muse", "local"])
def test_no_accounts_on_other_provider_types(provider):
    assert account_identity(provider + "@work") is None
    with pytest.raises(ConfigError):
        settings(provider)


def test_duplicates_rejected_in_toml_and_cli_json(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.toml"
    path.write_text("[providers.glm.accounts.work]\n[providers.glm.accounts.work]\n")
    with pytest.raises(ConfigError):
        load_config(path)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(
        '{"providers":{"glm":{"accounts":{"work":{},"work":{}}}}}'))
    assert cli._cmd_config_set_json(SimpleNamespace(config=path)) == 1
    assert "work" in json.loads(capsys.readouterr().out)["error"]


def test_keychain_accounts_roundtrip_and_cooldown(monkeypatch, capsys, mocked_keychain_transport):
    items = {}
    attempts = []
    read = keychain.read

    def command(argv, *, input, **kwargs):
        assert argv[0] == "security"
        tokens = shlex.split(input) if argv[1:] == ["-i"] else argv[1:]
        action = tokens[0]
        account = tokens[tokens.index("-a") + 1]
        service = tokens[tokens.index("-s") + 1]
        assert service == keychain.SERVICE
        item = service, account
        attempts.append((action, account))
        if action == "add-generic-password":
            assert argv == ["security", "-i"]
            items[item] = tokens[tokens.index("-w") + 1]
        elif action == "find-generic-password":
            if account == "glm@timeout":
                raise subprocess.TimeoutExpired(argv, timeout=1)
            if item in items:
                return subprocess.CompletedProcess(argv, 0, items[item] + "\n")
            return subprocess.CompletedProcess(argv, 44, "")
        elif action == "delete-generic-password":
            items.pop(item, None)
        return subprocess.CompletedProcess(argv, 0, "")

    monkeypatch.setattr(security.subprocess, "run", command)
    for account in ("glm", "glm@work"):
        monkeypatch.setattr(cli, "_read_secret", lambda _: "dummy-" + account)
        args = SimpleNamespace(provider=account, delete=False, json=True)
        assert cli._cmd_set_key(args) == 0
        assert json.loads(capsys.readouterr().out) == {"provider": account, "stored": True}
        assert read(account) == "dummy-" + account
    with pytest.raises(keychain.KeychainError):
        read("glm@timeout")
    assert read("glm@timeout") is None
    assert attempts.count(("find-generic-password", "glm@timeout")) == 1
    assert read("glm@work") == "dummy-glm@work"
    assert cli._cmd_set_key(SimpleNamespace(provider="glm@work", delete=True, json=True)) == 0
    assert read("glm@work") is None
    assert read("glm") == "dummy-glm"


@pytest.mark.parametrize("pid", sorted(API_KEY_PROVIDERS))
def test_unmocked_api_provider_credentials_never_reach_keychain_or_network(pid, monkeypatch):
    cfg = settings(pid)
    provider = getattr(providers, pid)
    account, = cfg.providers.accounts.values()

    def unexpected(*args, **kwargs):
        pytest.fail("Credential discovery must not reach Keychain or a provider API")

    monkeypatch.setattr(security.subprocess, "run", unexpected)
    method = "http_post_json" if pid == "devin" else "http_get_json"
    monkeypatch.setattr(provider, method, unexpected)
    assert keychain.read(pid) is None
    assert keychain.read(account.id) is None
    assert not provider.detect().detected
    default, extra = providers.fetch_all(NOW, enabled={pid, account.id}, accounts=cfg.providers.accounts)
    assert default.error_kind == extra.error_kind == "unconfigured"


def test_poller_fetches_all_eight_account_types_in_parallel(tmp_path, monkeypatch):
    cfg = settings(*sorted(API_KEY_PROVIDERS))
    tasks = cfg.providers.accounts
    credentials = []

    def read(account):
        credentials.append(account)
        assert account in tasks
        return f"dummy-{account}"

    active = threading.Barrier(2, timeout=5)

    def get(url, headers, **kwargs):
        auth = headers["Authorization"]
        for pid in ("deepseek", "kimi", "openrouter", "glm", "commandcode", "opencode", "opendesign", "vercel", "fireworks"):
            if auth.removeprefix("Bearer ") == f"dummy-{pid}@work":
                break
        else:
            pytest.fail("request used the wrong account credential")
        if pid == "deepseek":
            active.wait()
            return {"is_available": True,
                    "balance_infos": [{"currency": "CNY", "total_balance": "50.0"}]}
        if pid == "kimi":
            active.wait()
            return {"code": 0, "status": True, "data": {"available_balance": 8}}
        if pid == "openrouter":
            if url == providers.openrouter.KEY_URL:
                return {"data": {"limit": 100, "limit_remaining": 70, "limit_reset": "monthly"}}
            return {"data": {"total_credits": 100, "total_usage": 30}}
        if pid == "glm":
            if url == providers.glm.GLM_USAGE_URL:
                return {"data": {"level": "pro", "limits": [
                    {"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 10}
                ]}}
            return {"data": {}}
        if pid == "commandcode":
            if url.endswith(providers.commandcode.CREDITS_PATH):
                return {"windowLimits": {"limited": True, "weekly": {"used": 9, "cap": 20}}}
            return {"data": {}}
        if pid == "opencode":
            return {"usage": {"weekly": {"percent": 20, "status": "ok"}}}
        if pid == "vercel":
            assert url == providers.vercel.CREDITS_URL
            return {"token_pass": {"granted": "100", "remaining": "40", "resets_at": None}}
        if pid == "fireworks":
            if url.endswith("/v1/accounts?pageSize=2"):
                return {"accounts": [{"name": "accounts/dummy-account"}]}
            if url.endswith("/users?pageSize=2"):
                return {"users": [{"name": "accounts/dummy-account/users/dummy-user"}]}
            assert url.endswith("/nexusPlanUsage")
            return {
                "monthly": {
                    "usedPercent": 10.0,
                    "startTime": NOW.isoformat(),
                    "endTime": (NOW + timedelta(days=30)).isoformat(),
                },
                "rollingWindow": {
                    "usedPercent": 5.0,
                    "startTime": NOW.isoformat(),
                    "endTime": (NOW + timedelta(hours=5)).isoformat(),
                },
            }
        if url.endswith("/workspaces/current"):
            return {"workspaceId": "dummy-workspace"}
        return {"wallet": {"balanceUsd": "2.5"}, "designPlanWindows": [
            {"kind": "5h", "remainingCredits": "20", "limitCredits": "40"}]}

    def post(url, headers, body):
        assert url.startswith(providers.devin.DEVIN_SERVER)
        assert body["metadata"]["apiKey"] == "dummy-devin@work"
        return {"userStatus": {"planStatus": {"dailyQuotaRemainingPercent": 66}}}

    monkeypatch.setattr(keychain, "read_available", read)
    for pid in API_KEY_PROVIDERS - {"devin"}:
        monkeypatch.setattr(getattr(providers, pid), "http_get_json", get)
    monkeypatch.setattr(providers.devin, "http_post_json", post)
    monkeypatch.setattr(providers.glm, "_ACCOUNT_RESET_CACHES", {})
    poller = cli.Poller(History(tmp_path / "history.jsonl"), enabled=set(tasks), accounts=tasks)
    usages = poller.fetch(NOW)
    assert sorted(credentials) == sorted(tasks)
    assert [u.provider for u in usages] == list(tasks)
    for usage in usages:
        assert usage.error is None, (usage.provider, usage.error)
        assert usage.windows or usage.balances
        assert usage.name.endswith(" · work")
        if usage.provider == "glm@work":
            assert usage.name == "GLM Pro · work"
        assert all(w.id == f"{usage.provider}:{w.key}" and w.key != "free" for w in usage.windows)
    assert poller.last_good.keys() == tasks.keys()


def test_default_and_extra_do_not_share_credentials_or_backoff(tmp_path, monkeypatch):
    cfg = settings("glm")
    monkeypatch.setattr(providers.glm, "_RESET_CACHE", {"at": None, "credits": [], "key_id": None})
    monkeypatch.setattr(keychain, "read_available", lambda pid: "dummy" if pid == "glm" else None)
    monkeypatch.setattr(providers.glm, "http_get_json", lambda url, headers: {
        "data": {"limits": [{"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 10}]}
    })
    default, = providers.fetch_all(NOW, enabled={"glm"})
    assert default.provider == "glm"
    assert default.windows[0].id == "glm:5h"
    poller = cli.Poller(History(tmp_path / "history.jsonl"), enabled={"glm", "glm@work"},
                       accounts=cfg.providers.accounts)
    default, work = poller.fetch(NOW)
    assert default.error is None and work.error and work.error_kind == "unconfigured"

    monkeypatch.setattr(keychain, "read_available", lambda pid: "dummy-" + pid)
    calls = []

    def get(url, headers):
        key = headers["Authorization"]
        calls.append(key)
        if key.endswith("@work"):
            raise HTTPError(url, 429, "dummy", None, None)
        return {"data": {"limits": [{"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 10}]}}

    monkeypatch.setattr(providers.glm, "http_get_json", get)
    poller.fetch(NOW)
    calls.clear()
    default, work = poller.fetch(NOW + timedelta(minutes=1))
    assert calls and set(calls) == {"dummy-glm"}
    assert default.error is None and work.error == "HTTP 429"


def test_glm_accounts_keep_separate_reset_credit_caches(monkeypatch):
    glm = providers.glm
    monkeypatch.setattr(glm, "_RESET_CACHE", {"at": None, "credits": [], "key_id": None})
    monkeypatch.setattr(glm, "_ACCOUNT_RESET_CACHES", {})
    calls = []

    def get(url, headers):
        calls.append(headers["Authorization"])
        return {"data": {}}

    monkeypatch.setattr(glm, "http_get_json", get)
    glm.fetch_reset_credits(NOW, "default-dummy")
    glm.fetch_reset_credits(NOW, "work-dummy", account="glm@work")
    glm.fetch_reset_credits(NOW + timedelta(minutes=1), "default-dummy")
    glm.fetch_reset_credits(NOW + timedelta(minutes=1), "work-dummy", account="glm@work")
    assert calls == ["default-dummy", "work-dummy"]


def test_commandcode_account_relogin_clears_only_its_cache(monkeypatch):
    commandcode = providers.commandcode
    monkeypatch.setattr(commandcode, "_last_subscriptions", {})
    subscription = {"data": {"currentPeriodEnd": (NOW + timedelta(days=1)).isoformat()}}
    monkeypatch.setattr(keychain, "read_available", lambda pid: f"dummy-{pid}")

    def unauthorized(path, key, org_id):
        raise HTTPError(path, 401, "dummy", None, None)

    monkeypatch.setattr(commandcode, "_optional", unauthorized)
    commandcode._remember_subscription(subscription, "dummy-commandcode", None, None)
    commandcode._remember_subscription(subscription, "dummy-commandcode@work", None, "commandcode@work")
    with pytest.raises(providers.CredentialError):
        commandcode.fetch(NOW, account="commandcode@work")
    assert commandcode._fallback_subscription(NOW, "dummy-commandcode", None, None)
    assert commandcode._fallback_subscription(NOW, "dummy-commandcode@work", None, "commandcode@work") is None


def test_status_and_layout_keep_account_ids_and_inherited_colors(tmp_path):
    cfg = settings("glm", "kimi")
    cfg.providers.colors["glm"] = "#123456"
    usages = [ProviderUsage(pid, pid, [Window(pid, "weekly", "週", 20, NOW + timedelta(days=3),
                                            timedelta(days=7))], fetched_at=NOW)
              for pid in ("glm", "glm@work")]
    usages[1].reset_credits = [ResetCredit("dummy-reset", NOW, NOW + timedelta(days=1))]
    usages += [
        ProviderUsage("kimi@work", "Kimi · work", fetched_at=NOW, balances=[Balance("USD", 8)]),
        ProviderUsage("glm@broken", "GLM · broken", error="HTTP 429", fetched_at=NOW),
    ]
    history = History(tmp_path / "history.jsonl")
    cards = cli.build_cards(usages, history, NOW)
    assert cli.recommend([usages[1]], history, NOW) is None
    panel = PanelSpec(main="glm@work:weekly", subs=[], size="large")
    assert [p.main for p in auto_layout(cards)] == ["glm:weekly"]
    assert _layout_columns(cards, [panel])[0][1][0]["g"]["provider"] == "glm@work"
    default_cards = [card for card in cards if card[0].provider == "glm"]
    assert render(cards, NOW).tobytes() == render(default_cards, NOW).tobytes()
    assert render(cards, NOW, layout=[panel]).tobytes() != render(default_cards, NOW, layout=[panel]).tobytes()
    assert [m[0] for m in calendar_marks(cards, NOW.year, NOW.month)] == ["glm"]
    assert _brand_color(cfg.providers.colors, "glm@work") == (18, 52, 86)
    payload = build_status(cfg, cards, usages, NOW, layout=[panel])
    assert [w["id"] for w in payload["windows"]] == ["glm:weekly", "glm@work:weekly"]
    assert "glm@work:weekly" in [c["id"] for c in payload["cards"]]
    assert payload["balances"][0]["provider"] == "kimi@work"
    assert payload["errors"][0]["provider"] == "glm@broken"
    assert "glm@work" in payload["reset_credits"]
    assert payload["colors"]["glm@work"] == "#123456"
    assert payload["colors"]["kimi@work"] == BRAND_COLORS["kimi"]


def test_error_providers_matches_exact_ids_after_legacy_base_id_normalization():
    status = {"errors": [" GLM ", {"provider": "glm-old"}, {"provider": "codex-old"},
                         {"provider": " glm@work "}, {"provider": "glm@WORK"},
                         {"provider": "gemini2"}]}
    assert gate.error_providers(status) == {"glm", "glm@work"}


def test_routing_requires_explicit_account_and_isolates_errors():
    cfg = settings("glm")
    payload = {
        "windows": [
            {"id": f"{pid}:5h", "provider": pid, "remaining": 60, "status": "tight",
             "fetched_at": NOW.isoformat()} for pid in ("glm", "glm@work")
        ],
        "errors": [{"provider": "glm@work"}, {"provider": "glm-old"}],
    }
    assert gate.error_providers(payload) == {"glm@work"}
    auto = gate.evaluate(payload, cfg.routing, {}, NOW, off={"glm@work"})
    assert auto.worker("glm").verdict == "go"
    assert all("@" not in worker.name for worker in auto.workers)
    cfg.routing.workers = {"glm": ["glm*"], "glm-work": ["glm@work:*"]}
    result = gate.evaluate(payload, cfg.routing, {}, NOW)
    assert result.worker("glm").windows == ["glm:5h"]
    assert result.worker("glm-work").reason == "error"
    payload["errors"].clear()
    result = gate.evaluate(payload, cfg.routing, {}, NOW)
    assert result.worker("glm-work").windows == ["glm@work:5h"]
    assert "glm-work=" in gate.format_line(result, NOW)


def test_menu_bar_planner_ignores_account_cards_and_credits():
    current = {
        "cards": [{"provider": pid, "id": f"{pid}:5h", "status": "over"}
                  for pid in ("glm", "glm@work")],
        "reset_credits": {pid: [{"expires_at": (NOW + timedelta(hours=1)).isoformat()}]
                          for pid in ("glm", "glm@work")},
    }
    candidates = plan_notifications({}, current, NOW, set())
    assert [row["kind"] for row in candidates] == ["status", "credit"]
    assert all("glm@work" not in row["key"] for row in candidates)
