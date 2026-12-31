import base64
import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quotacanvas.cli import TRANSIENT_RETRY_DELAYS, Poller
from quotacanvas.history import History
from quotacanvas.providers import codex


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
RESET = NOW + timedelta(days=2)
ACCOUNT = "dummy-account"
TOKEN = "dummy-access-token"
AUTH = json.dumps({"tokens": {"access_token": TOKEN, "account_id": ACCOUNT}})


def weekly(used, *, plan="pro", reset=RESET):
    return {
        "plan_type": plan,
        "rate_limit": {"secondary_window": {
            "used_percent": used,
            "limit_window_seconds": 7 * 86400,
            "reset_at": int(reset.timestamp()) if reset else None,
        }},
    }


def write_auth(home, account=ACCOUNT):
    (home / "auth.json").write_text(json.dumps({
        "tokens": {"access_token": TOKEN, "account_id": account},
    }), encoding="utf-8")


def unexpected(*args, **kwargs):
    raise AssertionError("unexpected I/O")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex, "_refresh_mode", "off")
    monkeypatch.setattr(codex, "_weekly_reset_guard", codex.WeeklyResetGuard())
    monkeypatch.setattr(codex, "_RESET_CACHE", {"at": None, "credits": None, "account_id": None})
    monkeypatch.setattr(codex, "http_get_json", unexpected)
    monkeypatch.setattr(codex, "_query_app_server", unexpected)
    monkeypatch.setattr(codex, "_spawn_refresh_thread", unexpected)


def usage_responses(monkeypatch, *responses):
    responses = iter(responses)
    requests = []

    def fake_http(url, headers):
        requests.append((url, headers["ChatGPT-Account-Id"]))
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        if url == codex.CODEX_RESET_CREDITS_URL:
            return {"credits": []}
        assert url == codex.CODEX_USAGE_URL
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(codex, "http_get_json", fake_http)
    return requests


@pytest.mark.parametrize("interruption", [
    FileNotFoundError(), PermissionError(), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "dummy"),
    '{"tokens": {"access_token": "dummy-unfinished', '{"tokens": {}}',
])
def test_auth_recovery_only_waits_at_fetch(monkeypatch, tmp_path, interruption):
    reads = iter([interruption, interruption, interruption, AUTH])
    sleeps = []

    def read(path, **kwargs):
        assert path == tmp_path / "auth.json"
        result = next(reads)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(codex.time, "sleep", sleeps.append)
    requests = usage_responses(monkeypatch, weekly(17))

    assert not codex.detect().detected
    assert sleeps == []
    assert codex.fetch(NOW).windows[0].used_percent == 17
    assert sleeps == [0.05, 0.05]
    assert requests == [(codex.CODEX_USAGE_URL, ACCOUNT), (codex.CODEX_RESET_CREDITS_URL, ACCOUNT)]
    assert list(reads) == []


@pytest.mark.parametrize("contents, waits", [('{"dummy-unfinished', 2), ('{"tokens": 42}', 0)])
def test_auth_failure_has_a_bounded_retry_and_only_safe_error(monkeypatch, tmp_path, contents, waits):
    (tmp_path / "auth.json").write_text(contents, encoding="utf-8")
    sleeps = []
    monkeypatch.setattr(codex.time, "sleep", sleeps.append)

    with pytest.raises(codex.CredentialError) as failure:
        codex.fetch(NOW)
    assert "dummy-unfinished" not in str(failure.value)
    assert sleeps == [0.05] * waits


def test_normal_detection_and_fetch_do_not_wait(monkeypatch, tmp_path):
    write_auth(tmp_path)
    monkeypatch.setattr(codex.time, "sleep", unexpected)
    usage_responses(monkeypatch, weekly(17))
    assert codex.detect().detected
    assert codex.fetch(NOW).windows[0].used_percent == 17


def test_poller_keeps_previous_usage_and_confirms_with_scheduled_fetch(monkeypatch, tmp_path):
    write_auth(tmp_path)
    requests = usage_responses(monkeypatch, weekly(75), weekly(0.5), weekly(0.75))
    poller = Poller(History(tmp_path / "history.jsonl"), enabled={"codex"})
    previous, = poller.fetch(NOW)
    saved_paths = [tmp_path / "last-good.json", tmp_path / "history.jsonl"]
    saved_usage = [path.read_bytes() for path in saved_paths]
    # Make the optional credit query due. A withheld measurement must not trigger it.
    attempted_at = NOW + codex.RESET_CREDITS_TTL
    pending, = poller.fetch(attempted_at)
    assert pending.error_kind == "transient"
    assert pending.windows == previous.windows
    assert pending.fetched_at == NOW
    assert poller.last_good["codex"].fetched_at == NOW
    assert [path.read_bytes() for path in saved_paths] == saved_usage
    assert [url for url, _ in requests] == [
        codex.CODEX_USAGE_URL, codex.CODEX_RESET_CREDITS_URL, codex.CODEX_USAGE_URL,
    ]

    retry_at = attempted_at + TRANSIENT_RETRY_DELAYS[0]
    assert poller.next_transient_retry() == retry_at
    confirmed, = poller.retry_transient(retry_at, [pending])
    assert confirmed.stale_error is None
    assert confirmed.fetched_at == retry_at
    assert confirmed.windows[0].used_percent == 0.75
    assert poller.next_transient_retry() is None


def test_rate_limit_still_defers_fetch_during_confirmation(monkeypatch, tmp_path):
    write_auth(tmp_path)
    monkeypatch.setattr(codex, "_refresh_mode", "cli")
    limited = urllib.error.HTTPError(codex.CODEX_USAGE_URL, 429, "dummy", {"Retry-After": "120"}, None)
    requests = usage_responses(monkeypatch, weekly(75), weekly(0), limited, weekly(0))
    poller = Poller(History(tmp_path / "history.jsonl"), enabled={"codex"})
    poller.fetch(NOW)
    candidate_at = NOW + timedelta(minutes=1)
    pending = poller.fetch(candidate_at)
    retry_at = candidate_at + TRANSIENT_RETRY_DELAYS[0]
    limited_usage, = poller.retry_transient(retry_at, pending)
    assert limited_usage.stale_error == "HTTP 429"
    assert limited_usage.windows[0].used_percent == 75
    assert poller.next_transient_retry() is None

    resume_at = retry_at + timedelta(minutes=2)
    before = list(requests)
    deferred, = poller.fetch(resume_at - timedelta(seconds=1))
    assert deferred.stale_error == "HTTP 429"
    assert requests == before
    confirmed, = poller.fetch(resume_at)
    assert confirmed.windows[0].used_percent == 0
    assert confirmed.stale_error is None


def test_only_separate_recent_observation_can_confirm(monkeypatch, tmp_path):
    write_auth(tmp_path)
    usage_responses(monkeypatch, weekly(75), *(weekly(0) for _ in range(5)))
    t1 = NOW + timedelta(minutes=1)
    t2 = t1 + timedelta(minutes=31)
    assert codex.fetch(NOW).error is None
    for at in (t1, t1, t1 - timedelta(seconds=1), t2):
        pending = codex.fetch(at)
        assert pending.error_kind == "transient"
        assert pending.windows == pending.reset_credits == pending.balances == []
    assert codex.fetch(t2 + timedelta(seconds=30)).windows[0].used_percent == 0


def test_recovery_invalidates_unconfirmed_drop(monkeypatch, tmp_path):
    write_auth(tmp_path)
    usage_responses(monkeypatch, weekly(75), weekly(0), weekly(77), weekly(0))
    at = [NOW + timedelta(minutes=minute) for minute in range(4)]
    assert codex.fetch(at[0]).windows[0].used_percent == 75
    assert codex.fetch(at[1]).error_kind == "transient"
    assert codex.fetch(at[2]).windows[0].used_percent == 77
    assert codex.fetch(at[3]).error_kind == "transient"


def test_normal_reset_time_releases_a_pending_drop(monkeypatch, tmp_path):
    write_auth(tmp_path)
    new_reset = RESET + timedelta(days=7)
    usage_responses(monkeypatch, weekly(75), weekly(0, reset=new_reset), weekly(0, reset=new_reset))
    assert codex.fetch(NOW).error is None
    assert codex.fetch(RESET - timedelta(seconds=1)).error_kind == "transient"
    assert codex.fetch(RESET).windows[0].resets_at == new_reset


@pytest.mark.parametrize("next_plan, next_account", [
    ("plus", ACCOUNT), ("pro", "dummy-other-account"), (None, ACCOUNT),
])
def test_other_plan_or_account_does_not_inherit_pending_state(monkeypatch, tmp_path,
                                                              next_plan, next_account):
    write_auth(tmp_path)
    usage_responses(monkeypatch, weekly(75), weekly(0), weekly(0, plan=next_plan))
    assert codex.fetch(NOW).error is None
    assert codex.fetch(NOW + timedelta(minutes=1)).error_kind == "transient"
    write_auth(tmp_path, next_account)
    assert codex.fetch(NOW + timedelta(minutes=2)).windows[0].used_percent == 0


def test_older_response_for_other_account_does_not_replace_current_baseline(monkeypatch, tmp_path):
    write_auth(tmp_path)
    usage_responses(monkeypatch, weekly(75), weekly(30), weekly(0))
    assert codex.fetch(NOW + timedelta(minutes=1)).windows[0].used_percent == 75
    write_auth(tmp_path, "dummy-other-account")
    assert codex.fetch(NOW).windows[0].used_percent == 30
    write_auth(tmp_path)
    assert codex.fetch(NOW + timedelta(minutes=2)).error_kind == "transient"


def test_weekly_guard_uses_id_token_account_without_changing_headers(monkeypatch, tmp_path):
    def write_id_token(account):
        claims = {"https://api.openai.com/auth": {"chatgpt_account_id": account}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        (tmp_path / "auth.json").write_text(json.dumps({
            "tokens": {"access_token": TOKEN, "id_token": f"dummy.{payload}.dummy"},
        }), encoding="utf-8")

    write_id_token(ACCOUNT)
    requests = usage_responses(monkeypatch, weekly(75), weekly(0), weekly(0))
    assert codex.fetch(NOW).windows[0].used_percent == 75
    assert codex.fetch(NOW + timedelta(minutes=1)).error_kind == "transient"

    write_id_token("dummy-other-account")
    assert codex.fetch(NOW + timedelta(minutes=2)).windows[0].used_percent == 0
    assert requests and all(header == "" for _, header in requests)


@pytest.mark.parametrize("previous, new", [(10, 1), (75, 2), (9.5, 0)])
def test_ordinary_weekly_decreases_publish_immediately(monkeypatch, tmp_path, previous, new):
    write_auth(tmp_path)
    usage_responses(monkeypatch, weekly(previous), weekly(new))
    assert codex.fetch(NOW).error is None
    assert codex.fetch(NOW + timedelta(minutes=1)).windows[0].used_percent == new


def test_verified_app_server_and_oauth_share_weekly_evidence(monkeypatch, tmp_path):
    write_auth(tmp_path)
    monkeypatch.setattr(codex, "_refresh_mode", "cli")
    unauthorized = urllib.error.HTTPError(codex.CODEX_USAGE_URL, 401, "dummy", None, None)
    usage_responses(monkeypatch, weekly(75), unauthorized, weekly(0))
    app_requests = []

    def fake_app(env, refresh_token):
        app_requests.append(refresh_token)
        return {"account": {"planType": "pro"}}, {
            "accountId": ACCOUNT,
            "rateLimits": {"secondary": {
                "usedPercent": 0, "windowDurationMins": 10080, "resetsAt": int(RESET.timestamp()),
            }},
        }

    monkeypatch.setattr(codex, "_query_app_server", fake_app)
    assert codex.fetch(NOW).windows[0].used_percent == 75
    assert codex.fetch(NOW + timedelta(minutes=1)).error_kind == "transient"
    assert codex.fetch(NOW + timedelta(minutes=2)).windows[0].used_percent == 0
    assert app_requests == [True]
