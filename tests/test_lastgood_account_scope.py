"""Account changes must not reuse another subscription's last-good usage."""

from __future__ import annotations

import base64
import errno
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from inspect import Parameter, signature
from urllib.error import HTTPError, URLError

import pytest

from quotacanvas import keychain, providers
from quotacanvas.account_scope import account_scope, valid_account_scope
from quotacanvas.accounts import ApiAccount
from quotacanvas.cli import Poller
from quotacanvas.history import History
from quotacanvas.lastgood import LastGood
from quotacanvas.models import Balance, ProviderUsage, Window


NOW = datetime(2026, 10, 25, 9, tzinfo=timezone.utc)


def _poller(tmp_path, provider, **kwargs):
    return Poller(History(tmp_path / "history.jsonl"), enabled={provider}, **kwargs)


def _usage(provider, now):
    window = Window(provider, "weekly", "Weekly", 42, NOW + timedelta(days=1), timedelta(days=7))
    return ProviderUsage(provider, provider.title(), [window], fetched_at=now)


def _write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture(params=["claude", "codex"])
def oauth(request, monkeypatch, tmp_path):
    provider = request.param
    state = {"error": None, "calls": 0, "auth_reads": 0, "claude_token": "dummy-access-one"}
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(providers.claude, "_refresh_mode", "off")
    monkeypatch.setattr(providers.codex, "_refresh_mode", "off")

    def fetch(now):
        state["calls"] += 1
        if state["error"] == 429:
            raise HTTPError("https://example.test", 429, "", {"Retry-After": "900"}, None)
        if state["error"]:
            raise URLError(OSError(errno.ECONNRESET, "connection reset"))
        return _usage(provider, now)

    if provider == "claude":
        def read_credentials():
            state["auth_reads"] += 1
            if state.get("keychain_error"):
                raise providers.CredentialError("unavailable")
            return state["claude_token"], None

        monkeypatch.setattr(providers.claude, "read_claude_credentials", read_credentials)
        monkeypatch.setattr(providers.claude, "_get_usage", lambda token, plan, now: fetch(now))

        def set_login(identity, token="dummy-access-one", **metadata):
            state["claude_token"] = token
            _write_json(tmp_path / ".claude.json", {
                "oauthAccount": {"accountUuid": identity, "organizationUuid": "dummy-org"},
                **metadata,
            })
    else:
        read_codex_credentials = providers.codex.read_codex_credentials

        def read_credentials():
            state["auth_reads"] += 1
            return read_codex_credentials()

        monkeypatch.setattr(providers.codex, "read_codex_credentials", read_credentials)
        monkeypatch.setattr(providers.codex, "_fetch_oauth",
                            lambda now, token, account, **kwargs: fetch(now))

        def set_login(identity, token="dummy-access-one", **metadata):
            _write_json(tmp_path / "auth.json", {
                "tokens": {"account_id": identity, "access_token": token}, **metadata,
            })

    set_login("dummy-account-one")
    return provider, state, set_login


def test_failure_after_refresh_and_account_switch(tmp_path, oauth):
    provider, state, set_login = oauth
    poller = _poller(tmp_path, provider)
    first, = poller.fetch(NOW)
    assert valid_account_scope(first.account_scope)
    assert first == replace(first, account_scope=None)
    assert first.account_scope not in repr(first)

    # Token refresh and unrelated settings keep the same contract.
    set_login("dummy-account-one", "dummy-access-two", unrelated_setting=2)
    state["error"] = True
    same, = poller.fetch(NOW + timedelta(seconds=1))
    assert same.windows == first.windows
    assert same.stale_error == "network error"

    set_login("dummy-account-two", "dummy-access-three")
    state["keychain_error"] = True
    switched, = poller.fetch(NOW + timedelta(seconds=2))
    assert switched.error and not switched.windows
    assert switched.account_scope != first.account_scope
    saved_text = poller.store.path.read_text(encoding="utf-8")
    assert "dummy-" not in saved_text
    saved = LastGood(poller.store.path).data[provider]
    assert saved.account_scope == first.account_scope

    # A failure after restarting has to check the current contract again.
    if provider == "codex":
        set_login("dummy-account-two", "")
    restarted = _poller(tmp_path, provider)
    result, = restarted.fetch(NOW + timedelta(seconds=3))
    assert result.error and not result.windows
    assert result.account_scope == switched.account_scope

    # A success for the new contract replaces the saved value, including its scope.
    set_login("dummy-account-two", "dummy-access-three")
    state.update(error=None, keychain_error=False)
    recovered, = restarted.fetch(NOW + timedelta(seconds=4))
    assert recovered.error is None and recovered.windows
    assert recovered.account_scope == switched.account_scope
    assert LastGood(restarted.store.path).data[provider].account_scope == recovered.account_scope

    state["error"] = True
    same_new, = restarted.fetch(NOW + timedelta(seconds=5))
    assert same_new.windows == recovered.windows and same_new.stale_error


def test_429_backoff_checks_login_without_fetching(tmp_path, oauth):
    provider, state, set_login = oauth
    poller = _poller(tmp_path, provider)
    first, = poller.fetch(NOW)
    state["error"] = 429
    limited, = poller.fetch(NOW + timedelta(seconds=1))
    assert limited.stale_error == "HTTP 429"
    assert limited.windows == first.windows

    restarted = _poller(tmp_path, provider)
    deferred, = restarted.fetch(NOW + timedelta(seconds=2))
    assert deferred.stale_error == "HTTP 429"
    assert deferred.windows == first.windows

    set_login("dummy-account-two")
    for instance in (poller, restarted, _poller(tmp_path, provider)):
        switched, = instance.fetch(NOW + timedelta(seconds=3))
        assert switched.error == "HTTP 429"
        assert switched.stale_error is None
        assert not switched.windows
        assert switched.account_scope != first.account_scope
    assert state["calls"] == 2
    assert state["auth_reads"] == 2


def test_legacy_cache_is_only_used_when_both_scopes_are_missing(tmp_path, oauth):
    provider, state, _ = oauth
    poller = _poller(tmp_path, provider)
    poller.store.set(_usage(provider, NOW))
    restarted = _poller(tmp_path, provider)
    state["error"] = True
    identified, = restarted.fetch(NOW + timedelta(seconds=1))
    assert identified.error == "network error"
    assert not identified.windows

    filename = ".claude.json" if provider == "claude" else "auth.json"
    (tmp_path / filename).unlink()
    unknown, = restarted.fetch(NOW + timedelta(seconds=2))
    assert unknown.stale_error
    assert unknown.windows


def test_codex_uses_account_claim_when_auth_has_no_account_id(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(providers.codex, "_fetch_oauth",
                        lambda now, token, account, **kwargs: _usage("codex", now))

    claims = {"https://api.openai.com/auth": {"chatgpt_account_id": "dummy-account-one"}}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    _write_json(tmp_path / "auth.json", {"tokens": {
        "id_token": f"dummy.{payload}.dummy", "access_token": "dummy-access-one",
    }})

    fetched, = providers.fetch_all(NOW, enabled={"codex"})
    assert valid_account_scope(fetched.account_scope)
    assert fetched.account_scope == providers.local_account_scope("codex")


def test_key_change_does_not_display_old_balance(tmp_path, monkeypatch):
    key = ["dummy-key-one"]
    reads = []
    failing = False

    def read_key(provider):
        reads.append(provider)
        return key[0]

    def fetch_json(url, headers):
        assert headers["Authorization"] == "Bearer " + key[0]
        if failing:
            raise URLError("offline")
        return {"data": {"limit": 50, "usage": 10, "total_credits": 50, "total_usage": 10}}

    monkeypatch.setattr(keychain, "read_available", read_key)
    monkeypatch.setattr(providers.openrouter, "http_get_json", fetch_json)
    poller = _poller(tmp_path, "openrouter")
    first, = poller.fetch(NOW)
    assert first.balances
    assert valid_account_scope(first.account_scope)
    failing = True
    same, = poller.fetch(NOW + timedelta(seconds=1))
    assert same.balances == first.balances and same.stale_error

    key[0] = "dummy-key-two"
    switched, = poller.fetch(NOW + timedelta(seconds=2))
    assert switched.error and not switched.balances
    assert switched.account_scope != first.account_scope
    assert reads == ["openrouter"] * 3
    assert "dummy-key" not in poller.store.path.read_text(encoding="utf-8")


@pytest.mark.parametrize("pid", ["glm", "opencode", "commandcode"])
def test_default_key_failure_keeps_same_account_usage(tmp_path, monkeypatch, pid):
    module = getattr(providers, pid)
    key = "dummy-key-one"
    error = None

    def respond(payload):
        if error:
            raise HTTPError("https://example.test", error, "", {}, None)
        return payload

    monkeypatch.setattr(module, f"read_{pid}_api_key", lambda: key)
    if pid == "glm":
        payload = {"data": {"limits": [
            {"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 40},
        ]}}
        monkeypatch.setattr(module, "fetch_reset_credits", lambda *args, **kwargs: [])
        monkeypatch.setattr(module, "http_get_json", lambda url, headers: respond(payload))
    elif pid == "opencode":
        payload = {"usage": {"rolling": {"percent": 40}}}
        monkeypatch.setattr(module, "http_get_json", lambda url, headers: respond(payload))
    else:
        payload = {"windowLimits": {"fiveHour": {"used": 4, "cap": 10}}}
        monkeypatch.setattr(module, "_optional", lambda *args: {})
        monkeypatch.setattr(module, "_get", lambda *args: respond(payload))

    poller = _poller(tmp_path, pid)
    first, = poller.fetch(NOW)
    assert first.windows and first.account_scope == account_scope(pid, key)

    error = 503
    same, = poller.fetch(NOW + timedelta(seconds=1))
    assert same.stale_error == "HTTP 503" and same.windows == first.windows

    key = "dummy-key-two"
    switched, = poller.fetch(NOW + timedelta(seconds=2))
    assert switched.error == "HTTP 503" and switched.stale_error is None
    assert switched.account_scope == account_scope(pid, key)


@pytest.mark.parametrize("pid", ["openrouter", "openrouter@extra"])
def test_key_backoff_keeps_matching_balance_only_in_same_poller(tmp_path, monkeypatch, pid):
    module = providers.openrouter
    reads = []
    requests = []
    rate_limited = False
    accounts = {pid: ApiAccount("openrouter", "extra", pid)} if pid.endswith("@extra") else {}

    def read_key(provider):
        reads.append(provider)
        return "dummy-key-one"

    def fetch_json(url, headers):
        requests.append(url)
        assert headers["Authorization"] == "Bearer dummy-key-one"
        if rate_limited:
            raise HTTPError(url, 429, "", {"Retry-After": "900"}, None)
        return {"data": {"limit": 50, "usage": 10, "total_credits": 50, "total_usage": 10}}

    monkeypatch.setattr(keychain, "read_available", read_key)
    monkeypatch.setattr(module, "http_get_json", fetch_json)
    poller = _poller(tmp_path, pid, accounts=accounts)
    first, = poller.fetch(NOW)
    assert first.balances and first.account_scope == account_scope(pid, "dummy-key-one")

    rate_limited = True
    limited, = poller.fetch(NOW + timedelta(seconds=1))
    assert limited.stale_error == "HTTP 429" and limited.balances == first.balances
    deferred, = poller.fetch(NOW + timedelta(seconds=2))
    assert deferred.stale_error == "HTTP 429" and deferred.balances == first.balances
    assert deferred.retry_after == 900

    restarted, = _poller(tmp_path, pid, accounts=accounts).fetch(NOW + timedelta(seconds=2))
    assert restarted.error == "HTTP 429" and not restarted.balances
    assert reads == [pid] * 2
    assert requests == [module.KEY_URL, module.CREDITS_URL, module.KEY_URL]


@pytest.mark.parametrize("scope", [None, account_scope("openrouter", "dummy-key-one")],
                         ids=["legacy", "other-account"])
def test_key_backoff_does_not_restore_unmatched_balance(tmp_path, monkeypatch, scope):
    pid = "openrouter"
    reads = []
    requests = []

    def read_key(provider):
        reads.append(provider)
        return "dummy-key-two"

    def fetch_json(url, headers):
        requests.append(headers["Authorization"])
        raise HTTPError(url, 429, "", {"Retry-After": "900"}, None)

    monkeypatch.setattr(keychain, "read_available", read_key)
    monkeypatch.setattr(providers.openrouter, "http_get_json", fetch_json)
    seed = _poller(tmp_path, pid)
    seed.store.set(ProviderUsage(pid, "OpenRouter", fetched_at=NOW,
                                balances=[Balance("USD", 40)], account_scope=scope))
    poller = _poller(tmp_path, pid)
    limited, = poller.fetch(NOW + timedelta(seconds=1))
    assert limited.error == "HTTP 429" and not limited.balances
    assert valid_account_scope(limited.account_scope)

    for instance in (poller, _poller(tmp_path, pid)):
        deferred, = instance.fetch(NOW + timedelta(seconds=2))
        assert deferred.error == "HTTP 429" and not deferred.balances
    assert reads == [pid]
    assert requests == ["Bearer dummy-key-two"]


def test_kimicode_region_change_does_not_display_old_quota(tmp_path, monkeypatch):
    kimicode = providers.kimicode
    requests = []
    failing = False

    def fetch_json(url, headers):
        requests.append(url)
        if failing:
            raise HTTPError(url, 503, "", {}, None)
        return {"usages": {"limit_5h": {"used_ratio": 0.25}}}

    monkeypatch.setattr(keychain, "read_available", lambda provider: "dummy-kimi-code-key")
    monkeypatch.setattr(kimicode, "http_get_json", fetch_json)
    poller = _poller(tmp_path, kimicode.ID, kimicode_region="international")
    first, = poller.fetch(NOW)
    assert first.windows and valid_account_scope(first.account_scope)

    failing = True
    same, = poller.fetch(NOW + timedelta(seconds=1))
    assert same.windows == first.windows
    assert same.stale_error == "HTTP 503"

    poller.kimicode_region = "china"
    switched, = poller.fetch(NOW + timedelta(seconds=2))
    assert requests == [kimicode.USAGE_URLS["international"]] * 2 + [kimicode.USAGE_URLS["china"]]
    assert switched.error == "HTTP 503"
    assert not switched.windows and switched.stale_error is None
    assert valid_account_scope(switched.account_scope)
    assert switched.account_scope != first.account_scope


@pytest.mark.parametrize("identity, organization", [
    ("dummy-account-two", "dummy-org-one"),
    ("dummy-account-one", "dummy-org-two"),
], ids=["account-change", "organization-change"])
def test_claude_exhaustion_is_not_held_after_login_switch(tmp_path, monkeypatch, identity, organization):
    claude = providers.claude
    reset = NOW + timedelta(hours=2)
    body = {
        "five_hour": {"utilization": 100, "resets_at": reset.isoformat()},
        "seven_day": {"utilization": 20, "resets_at": (NOW + timedelta(days=4)).isoformat()},
    }
    auth_path = tmp_path / ".claude.json"

    def set_login(account, org):
        _write_json(auth_path, {"oauthAccount": {"accountUuid": account, "organizationUuid": org}})

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(claude, "_refresh_mode", "off")
    monkeypatch.setattr(claude, "read_claude_credentials", lambda: ("dummy-token", "max"))
    monkeypatch.setattr(claude, "http_get_json", lambda url, headers: body)

    set_login("dummy-account-one", "dummy-org-one")
    poller = _poller(tmp_path, "claude")
    first, = poller.fetch(NOW)
    assert valid_account_scope(first.account_scope)

    body["five_hour"]["utilization"] = None
    held, = poller.fetch(NOW + timedelta(minutes=1))
    assert held.account_scope == first.account_scope
    assert held.exhausted_window_resets == {"5h": reset}

    set_login(identity, organization)
    switched, = poller.fetch(NOW + timedelta(minutes=2))
    assert valid_account_scope(switched.account_scope)
    assert switched.account_scope != first.account_scope
    assert switched.missing_windows == {"5h": reset}
    assert switched.exhausted_window_resets == {}


def test_invalid_scope_is_neither_written_nor_restored(tmp_path):
    path = tmp_path / "last-good.json"
    store = LastGood(path)
    store.set(replace(_usage("claude", NOW), account_scope="dummy-raw-identity"))
    assert not path.exists()
    store.set(_usage("claude", NOW))
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["claude"]["account_scope"] = "dummy-raw-identity"
    _write_json(path, raw)
    assert "claude" not in LastGood(path).data


def test_account_scope_is_the_last_keyword_only_argument():
    parameters = list(signature(ProviderUsage).parameters.values())
    assert parameters[-1].name == "account_scope"
    assert parameters[-1].kind == Parameter.KEYWORD_ONLY
