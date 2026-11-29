"""Exercise the Codex probe against a local JSON-lines subprocess."""

import base64
import json
import os
import signal
import subprocess
import sys
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas.config import Config
from quotacanvas.gate import evaluate
from quotacanvas.pacing import compute_pace
from quotacanvas.providers import codex
from quotacanvas.status import build_status


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
RESET = int((NOW + timedelta(hours=5)).timestamp())
CODEX = {
    "plan_type": "pro",
    "rate_limit": {"primary_window": {
        "used_percent": 12, "limit_window_seconds": 18000, "reset_at": RESET,
    }},
}


def dummy_jwt(claims, signature="dummy-old"):
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{payload}.{signature}"


AUTH_CLAIM = "https://api.openai.com/auth"
DUMMY_TOKEN = dummy_jwt({AUTH_CLAIM: {"chatgpt_account_id": "dummy-account"}})
ROTATED_TOKEN = dummy_jwt({AUTH_CLAIM: {"chatgpt_account_id": "dummy-account"}}, "dummy-new")
OTHER_TOKEN = dummy_jwt({AUTH_CLAIM: {"chatgpt_account_id": "dummy-other-account"}})
FAKE_SERVER = r"""
import json
import os
import signal
import sys
import time
from pathlib import Path

home = Path(os.environ["CODEX_HOME"])
mode = sys.argv[1]
reset = int(sys.argv[2])
rotated_token, other_token = sys.argv[3:5]

def event(name):
    with (home / "shutdown.txt").open("a", encoding="utf-8") as trace:
        print(name, file=trace)

if mode == "stubborn":
    signal.signal(signal.SIGTERM, lambda *_: event("TERM"))

def receive(method):
    msg = json.loads(sys.stdin.readline())
    assert msg["method"] == method
    with (home / "rpc-trace.jsonl").open("a", encoding="utf-8") as trace:
        print(json.dumps(msg), file=trace)
    return msg

def send(payload):
    print(json.dumps(payload), flush=True)

def reply(msg, result):
    send({"id": msg["id"], "result": result})

request = receive("initialize")
assert request["params"]["clientInfo"]["name"] == "quota-canvas"
reply(request, {"userAgent": "fake test server"})
assert "id" not in receive("initialized")

request = receive("account/read")
if mode == "server-request":
    send({"id": "server-1", "method": "account/chatgptAuthTokens/refresh"})
    response = json.loads(sys.stdin.readline())
    assert response["id"] == "server-1" and response["error"]["code"] == -32601
if mode == "wait":
    time.sleep(60)
    raise AssertionError("the client should have stopped the server")
if mode in {"advance-token", "advance-time"}:
    auth_path = home / "auth.json"
    auth = json.loads(auth_path.read_text())
    assert request["params"] == {"refreshToken": True}
    auth["last_refresh"] = "2026-01-01T00:00:00Z"
    if mode == "advance-token":
        auth["tokens"]["access_token"] = rotated_token
    auth_path.write_text(json.dumps(auth), encoding="utf-8")
send({"method": "account/updated", "params": {"planType": "plus"}})
reply(request, {"account": {"type": "chatgpt", "planType": "plus"}})

request = receive("account/rateLimits/read")
if mode == "oversized":
    print("x" * (6 * 1024 * 1024), flush=True)
if mode in {"advance-token", "advance-time", "error"}:
    send({"id": request["id"], "error": {"code": -32603, "message": "private dummy detail"}})
else:
    primary = {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": reset}
    if mode == "null-main":
        primary["windowDurationMins"] = None
    rate = {
        "limitId": "codex",
        "planType": "pro" if mode != "account-plan" else " ",
        "primary": primary,
        "secondary": None,
        "credits": {"hasCredits": True, "unlimited": False, "balance": "20.25"},
        "individualLimit": {"limit": "100", "remainingPercent": 40, "resetsAt": reset},
    }
    if mode in {"extra-limit", "bucket-main-limit"}:
        del rate["individualLimit"]
    result = {
        "rateLimits": rate,
        "rateLimitsByLimitId": {
            "codex": rate,
            "test-model": {
                "limitName": "Test model",
                "primary": {"usedPercent": 30, "windowDurationMins": 300},
            },
        },
        "rateLimitResetCredits": {"credits": [{
            "status": "available", "title": "Test reset",
            "grantedAt": reset - 3600, "expiresAt": reset,
        }]},
    }
    extra = result["rateLimitsByLimitId"]["test-model"]
    if mode in {"null-extra", "null-main"}:
        extra["secondary"] = {"usedPercent": 42, "windowDurationMins": None, "resetsAt": reset}
    if mode == "extra-limit":
        extra["individualLimit"] = {"limit": "80", "used": 30, "resetsAt": reset}
        result["rateLimitsByLimitId"]["another-model"] = {"individualLimit": {"remainingPercent": 27}}
    if mode == "bucket-main-limit":
        result["rateLimitsByLimitId"]["codex"] = {
            "individualLimit": {"remainingPercent": 55, "resetsAt": reset},
        }
    if mode == "other-account":
        result["accountId"] = "dummy-other-account"
    if mode == "matching-account":
        result["accountId"] = "dummy-account"
    if mode == "null-account":
        result["accountId"] = None
    if mode == "numeric-account":
        result["accountId"] = 123
    reply(request, result)
assert sys.stdin.read() == ""
event("EOF")
if mode in {"persist-at-eof", "changed-auth-account", "changed-jwt-account", "changed-id-token",
            "missing-auth-account", "missing-auth-file"}:
    auth_path = home / "auth.json"
    auth = json.loads(auth_path.read_text())
    if mode == "changed-id-token":
        auth["tokens"]["id_token"] = other_token
    else:
        auth["tokens"]["access_token"] = other_token if mode == "changed-jwt-account" else rotated_token
    if mode == "changed-auth-account":
        auth["tokens"]["account_id"] = "dummy-other-account"
    if mode == "missing-auth-account":
        del auth["tokens"]["account_id"]
    if mode == "missing-auth-file":
        auth_path.unlink()
    else:
        auth_path.write_text(json.dumps(auth), encoding="utf-8")
    if mode == "persist-at-eof":
        print("x" * (256 * 1024), flush=True)
        event("saved")
if mode == "stubborn":
    time.sleep(60)
"""


def unexpected(*args, **kwargs):
    raise AssertionError("unexpected I/O")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex, "_refresh_mode", "cli")
    monkeypatch.setattr(codex, "_cooldown_until", None)
    monkeypatch.setattr(codex, "_app_refresh_until", None)
    monkeypatch.setattr(codex, "_child", None)
    monkeypatch.setattr(codex, "_app_child", None)
    monkeypatch.setattr(codex, "_RESET_CACHE", {
        "at": None, "credits": None, "account_id": None,
    })
    monkeypatch.setattr(codex, "http_get_json", unexpected)
    monkeypatch.setattr(codex, "_find_codex_cli", lambda search_path=None: "/fake/bin/codex")
    monkeypatch.setattr(codex.process, "start", unexpected)


def write_auth(home, *, token=DUMMY_TOKEN, account_id="dummy-account", id_token=None):
    tokens = {}
    if token is not None:
        tokens["access_token"] = token
    if account_id is not None:
        tokens["account_id"] = account_id
    if id_token is not None:
        tokens["id_token"] = id_token
    (home / "auth.json").write_text(json.dumps({
        "tokens": tokens,
        "last_refresh": "2025-12-31T00:00:00Z",
    }), encoding="utf-8")


def http_error(code):
    return urllib.error.HTTPError(codex.CODEX_USAGE_URL, code, "test error", None, None)


def run_fake_server(monkeypatch, mode="ok"):
    children = []

    def launch(popen, argv, **kwargs):
        assert argv == ["/fake/bin/codex", "-s", "read-only", "-a", "never", "app-server"]
        assert kwargs["env"]["CODEX_HOME"] == os.environ["CODEX_HOME"]
        assert kwargs["stderr"] == subprocess.DEVNULL
        proc = popen([sys.executable, "-c", FAKE_SERVER, mode, str(RESET), ROTATED_TOKEN, OTHER_TOKEN],
                     start_new_session=True, **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(codex.process, "start", launch)
    return children


def trace(home):
    return [json.loads(line) for line in (home / "rpc-trace.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("code", [401, 403])
def test_unauthorized_oauth_reads_usage_from_app_server(monkeypatch, tmp_path, code):
    write_auth(tmp_path)
    children = run_fake_server(monkeypatch)

    def reject(url, headers):
        assert url == codex.CODEX_USAGE_URL
        assert headers["Authorization"] == f"Bearer {DUMMY_TOKEN}"
        raise http_error(code)

    monkeypatch.setattr(codex, "http_get_json", reject)
    usage = codex.fetch(NOW)

    assert usage.name == "Codex Pro"
    assert [(w.key, w.used_percent) for w in usage.windows] == [
        ("5h", 25), ("test-model_5h", 30),
    ]
    assert usage.windows[0].resets_at == NOW + timedelta(hours=5)
    assert [b.amount for b in usage.balances] == [20.25, 40.0]
    assert (NOW + timedelta(hours=5)).astimezone().strftime("%Y-%m-%d %H:%M") in usage.balances[1].text
    assert [c.title for c in usage.reset_credits] == ["Test reset"]
    messages = trace(tmp_path)
    assert [m["method"] for m in messages] == [
        "initialize", "initialized", "account/read", "account/rateLimits/read",
    ]
    assert messages[2]["params"] == {"refreshToken": True}
    assert codex._read_auth_state()[0] == DUMMY_TOKEN
    assert len(children) == 1 and children[0].poll() is not None
    assert codex._child is None


def test_missing_access_token_uses_account_plan_and_does_not_force_refresh(monkeypatch, tmp_path):
    write_auth(tmp_path, token=None)
    run_fake_server(monkeypatch, "account-plan")
    assert codex.detect() == codex.Detection(True, "Codex app-server")
    assert codex.fetch(NOW).name == "Codex Plus"
    assert "params" not in trace(tmp_path)[2]


@pytest.mark.parametrize("account_id, id_token, token, mode", [
    ("dummy-account", OTHER_TOKEN, OTHER_TOKEN, "matching-account"),
    (None, None, DUMMY_TOKEN, "ok"),
    (None, None, dummy_jwt({"chatgpt_account_id": "dummy-account"}), "matching-account"),
    (None, DUMMY_TOKEN, "dummy-opaque-access-token", "matching-account"),
    (None, DUMMY_TOKEN, OTHER_TOKEN, "matching-account"),
    (None, "dummy.!.signature", DUMMY_TOKEN, "matching-account"),
], ids=[
    "explicit-account-wins", "access-token-without-rpc-account", "top-level-access-claim",
    "opaque-access-token", "id-token-wins", "malformed-id-token",
])
def test_app_server_accepts_account_from_auth(monkeypatch, tmp_path, account_id, id_token, token, mode):
    write_auth(tmp_path, account_id=account_id, id_token=id_token, token=token)
    run_fake_server(monkeypatch, mode)

    def reject(*args):
        raise http_error(401)

    monkeypatch.setattr(codex, "http_get_json", reject)
    assert codex.fetch(NOW).windows[0].used_percent == 25


def test_app_server_does_not_use_limits_without_auth_file(monkeypatch):
    run_fake_server(monkeypatch, "matching-account")
    with pytest.raises(codex.CredentialError):
        codex.fetch(NOW)


@pytest.mark.parametrize("token, id_token, mode", [
    (dummy_jwt({}), None, "ok"),
    ("dummy.!.signature", None, "matching-account"),
    (DUMMY_TOKEN, None, "changed-jwt-account"),
    ("dummy-opaque-access-token", DUMMY_TOKEN, "changed-id-token"),
])
def test_app_server_rejects_unidentified_or_changed_jwt_account(monkeypatch, tmp_path, token, id_token, mode):
    write_auth(tmp_path, account_id=None, token=token, id_token=id_token)
    run_fake_server(monkeypatch, mode)
    original = http_error(401)

    def reject(*args):
        raise original

    monkeypatch.setattr(codex, "http_get_json", reject)
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        codex.fetch(NOW)
    assert excinfo.value is original


@pytest.mark.parametrize("mode", ["advance-token", "advance-time"])
def test_oauth_retries_after_verified_auth_advancement(monkeypatch, tmp_path, mode):
    write_auth(tmp_path)
    run_fake_server(monkeypatch, mode)
    requests = []

    def oauth(url, headers):
        requests.append((url, headers["Authorization"]))
        if len(requests) == 1:
            raise http_error(401)
        return CODEX if url == codex.CODEX_USAGE_URL else {"credits": []}

    monkeypatch.setattr(codex, "http_get_json", oauth)
    assert codex.fetch(NOW).windows[0].used_percent == 12
    fresh_token = ROTATED_TOKEN if mode == "advance-token" else DUMMY_TOKEN
    assert requests == [
        (codex.CODEX_USAGE_URL, f"Bearer {DUMMY_TOKEN}"),
        (codex.CODEX_USAGE_URL, f"Bearer {fresh_token}"),
        (codex.CODEX_RESET_CREDITS_URL, f"Bearer {fresh_token}"),
    ]
    assert codex._read_auth_state() == (fresh_token, NOW)


def test_unidentified_account_can_retry_oauth_after_token_refresh(monkeypatch, tmp_path):
    write_auth(tmp_path, account_id=None, token=dummy_jwt({}))
    run_fake_server(monkeypatch, "advance-token")

    def oauth(url, headers):
        if headers["Authorization"] != f"Bearer {ROTATED_TOKEN}":
            raise http_error(401)
        return CODEX if url == codex.CODEX_USAGE_URL else {"credits": []}

    monkeypatch.setattr(codex, "http_get_json", oauth)
    assert codex.fetch(NOW).windows[0].used_percent == 12


def test_failed_rpc_preserves_oauth_error_and_throttles_forced_refresh(monkeypatch, tmp_path, caplog):
    write_auth(tmp_path)
    run_fake_server(monkeypatch, "error")
    caplog.set_level("DEBUG", logger=codex.log.name)
    original = http_error(401)

    def reject(*args):
        raise original

    monkeypatch.setattr(codex, "http_get_json", reject)
    for _ in range(2):
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            codex.fetch(NOW)
        assert excinfo.value is original
    assert [m.get("params") for m in trace(tmp_path)
            if m["method"] == "account/read"] == [{"refreshToken": True}, None]
    assert "auth.json advancement: False" in caplog.text
    assert "private dummy detail" not in caplog.text


@pytest.mark.parametrize("mode", [
    "other-account", "null-account", "numeric-account", "changed-auth-account",
    "missing-auth-account", "missing-auth-file",
])
def test_app_server_usage_is_rejected_when_account_cannot_be_verified(monkeypatch, tmp_path, mode):
    write_auth(tmp_path)
    run_fake_server(monkeypatch, mode)
    attempts = []

    def reject(*args):
        attempts.append(args)
        raise http_error(403)

    monkeypatch.setattr(codex, "http_get_json", reject)
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        codex.fetch(NOW)
    assert excinfo.value.code == 403
    assert len(attempts) == 1


def test_app_server_checks_account_from_auth_without_access_token(monkeypatch, tmp_path):
    write_auth(tmp_path, token=None)
    run_fake_server(monkeypatch, "changed-auth-account")
    with pytest.raises(codex.CredentialError):
        codex.fetch(NOW)


@pytest.mark.parametrize("account_id, id_token, token", [
    ("dummy-account", None, DUMMY_TOKEN),
    (None, None, DUMMY_TOKEN),
    (None, DUMMY_TOKEN, "dummy-opaque-access-token"),
])
def test_account_change_before_app_server_launch_blocks_probe(monkeypatch, tmp_path, account_id, id_token, token):
    write_auth(tmp_path, account_id=account_id, id_token=id_token, token=token)

    def reject(*args):
        if id_token is None:
            (tmp_path / "auth.json").unlink()
        else:
            write_auth(tmp_path, account_id=None, id_token=OTHER_TOKEN, token=token)
        raise http_error(403)

    monkeypatch.setattr(codex, "http_get_json", reject)
    with pytest.raises(urllib.error.HTTPError):
        codex.fetch(NOW)


@pytest.mark.parametrize("account_id", ["dummy-account", None])
def test_app_server_allows_same_account_token_rotation_after_stdin_eof(monkeypatch, tmp_path, account_id):
    write_auth(tmp_path, account_id=account_id)
    children = run_fake_server(monkeypatch, "persist-at-eof")

    def reject(*args):
        raise http_error(401)

    monkeypatch.setattr(codex, "http_get_json", reject)

    assert codex.fetch(NOW).windows[0].used_percent == 25
    assert (tmp_path / "shutdown.txt").read_text().splitlines() == ["EOF", "saved"]
    assert codex.read_codex_credentials() == (ROTATED_TOKEN, account_id)
    assert children[0].poll() == 0
    assert children[0].stdin.closed and children[0].stdout.closed


@pytest.mark.parametrize("mode, returncode, detail", [
    ("wait", -signal.SIGTERM, "timed out"),
    ("oversized", None, "exceeded the size limit"),
])
def test_app_server_failure_reaps_the_child(monkeypatch, caplog, mode, returncode, detail):
    children = run_fake_server(monkeypatch, mode)
    if mode == "wait":
        monkeypatch.setattr(codex, "APP_SERVER_REQUEST_TIMEOUT", 0.1)
    monkeypatch.setattr(codex, "APP_SERVER_SHUTDOWN_GRACE", 0.1)
    caplog.set_level("DEBUG", logger=codex.log.name)
    with pytest.raises(codex.CredentialError):
        codex.fetch(NOW)
    assert len(children) == 1
    assert children[0].poll() is not None
    if returncode is not None:
        assert children[0].poll() == returncode
    assert children[0].stdin.closed and children[0].stdout.closed
    assert codex._child is None
    assert detail in caplog.text


def test_app_server_sends_kill_only_after_eof_and_term(monkeypatch, tmp_path):
    write_auth(tmp_path, token=None)
    children = run_fake_server(monkeypatch, "stubborn")
    monkeypatch.setattr(codex, "APP_SERVER_SHUTDOWN_GRACE", 0.15)
    assert codex.fetch(NOW).windows
    assert (tmp_path / "shutdown.txt").read_text().splitlines() == ["EOF", "TERM"]
    assert children[0].poll() == -signal.SIGKILL
    assert children[0].stdin.closed and children[0].stdout.closed
    assert codex._child is None


def test_switching_off_reaps_active_app_server_and_keeps_original_error(monkeypatch):
    children = run_fake_server(monkeypatch)
    waiting = threading.Event()
    resume = threading.Event()
    original = codex.CodexRPC.request

    def request(self, method, *args, **kwargs):
        if method == "account/rateLimits/read":
            waiting.set()
            assert resume.wait(5)
        return original(self, method, *args, **kwargs)

    monkeypatch.setattr(codex.CodexRPC, "request", request)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(codex.fetch, NOW)
        try:
            assert waiting.wait(5)
            codex.set_token_refresh("off")
        finally:
            resume.set()
        with pytest.raises(codex.CredentialError):
            result.result(timeout=5)
    assert children[0].poll() is not None
    assert children[0].stdin.closed and children[0].stdout.closed
    assert codex._child is None


def test_app_server_responds_to_server_request_and_continues(monkeypatch, tmp_path):
    write_auth(tmp_path, token=None)
    run_fake_server(monkeypatch, "server-request")
    assert codex.fetch(NOW).windows[0].used_percent == 25


@pytest.mark.parametrize("mode, expected", [
    ("extra-limit", [50, 27, 20.25]),
    ("bucket-main-limit", [20.25, 55]),
])
def test_app_server_reads_individual_limits_in_bucket_snapshots(monkeypatch, tmp_path, mode, expected):
    write_auth(tmp_path, token=None)
    run_fake_server(monkeypatch, mode)
    balances = codex.fetch(NOW).balances
    assert [b.amount for b in balances] == expected
    limit = balances[0 if mode == "extra-limit" else 1]
    assert (NOW + timedelta(hours=5)).astimezone().strftime("%Y-%m-%d %H:%M") in limit.text
    if mode == "extra-limit":
        assert limit.label.startswith("Test model")
        assert balances[1].currency == "%"


@pytest.mark.parametrize("mode", ["null-extra", "null-main"])
def test_app_server_keeps_usage_for_windows_without_duration(monkeypatch, tmp_path, mode):
    write_auth(tmp_path, token=None)
    run_fake_server(monkeypatch, mode)
    usage = codex.fetch(NOW)
    assert [w.key for w in usage.windows] == (
        ["5h", "test-model_5h"] if mode == "null-extra" else ["test-model_5h"]
    )
    untimed = next(b for b in usage.balances if b.label == "Test model (secondary)")
    assert untimed.amount == 42 and "42%" in untimed.text
    assert (NOW + timedelta(hours=5)).astimezone().strftime("%Y-%m-%d %H:%M") in untimed.text
    assert bool(usage.error) == (mode == "null-main")
    if mode == "null-main":
        assert usage.balances[-1].amount == 25
        cfg = Config()
        cfg.routing.workers = {"codex": ["codex:5h", "codex:test-model_5h"]}
        cards = [(usage, compute_pace(w, [], NOW)) for w in usage.windows]
        status = build_status(cfg, cards, [usage], NOW)
        assert 42 in [b["amount"] for b in status["balances"]]
        worker, = evaluate(status, cfg.routing, {}, NOW).workers
        assert (worker.name, worker.verdict, worker.reason) == ("codex", "unknown", "error")


@pytest.mark.parametrize("main_has_duration", [True, False])
def test_oauth_keeps_usage_for_windows_without_duration(monkeypatch, tmp_path, main_has_duration):
    write_auth(tmp_path)
    main = dict(CODEX["rate_limit"]["primary_window"])
    if not main_has_duration:
        del main["limit_window_seconds"]
    extra = {"used_percent": 42, "reset_at": RESET}

    def oauth(url, headers):
        if url == codex.CODEX_RESET_CREDITS_URL:
            return {"credits": []}
        assert url == codex.CODEX_USAGE_URL
        return {
            "rate_limit": {"primary_window": main},
            "additional_rate_limits": [{
                "limit_name": "Test model", "rate_limit": {"primary_window": extra},
            }],
        }

    monkeypatch.setattr(codex, "http_get_json", oauth)
    usage = codex.fetch(NOW)
    assert [w.key for w in usage.windows] == (["5h"] if main_has_duration else [])
    assert [b.amount for b in usage.balances] == ([42] if main_has_duration else [42, 12])
    assert bool(usage.error) != main_has_duration


def test_busy_cli_blocks_app_server_and_exec():
    with codex._cli_lock:
        with pytest.raises(codex.CredentialError):
            codex.fetch(NOW)
        codex.set_token_refresh("exec")
        assert codex._refresh_via_cli() is False


def test_exec_mode_preserves_legacy_refresh(monkeypatch, tmp_path):
    write_auth(tmp_path)
    codex.set_token_refresh("exec")
    monkeypatch.setattr(codex, "_spawn_refresh_thread", codex._refresh_via_cli)
    launches = []

    def reject(*args):
        raise http_error(401)

    def launch(popen, argv, **kwargs):
        assert argv[:2] == ["/fake/bin/codex", "exec"]
        assert argv[-1] == "ok"
        assert kwargs["env"]["CODEX_HOME"] == str(tmp_path)
        launches.append(argv)
        return popen([sys.executable, "-c", """
import json
import os
from pathlib import Path

path = Path(os.environ["CODEX_HOME"]) / "auth.json"
data = json.loads(path.read_text())
data["tokens"]["access_token"] = "dummy-exec"
path.write_text(json.dumps(data))
"""], start_new_session=True, **kwargs)

    monkeypatch.setattr(codex, "http_get_json", reject)
    monkeypatch.setattr(codex.process, "start", launch)
    with pytest.raises(codex.CredentialError):
        codex.fetch(NOW)
    assert codex._read_auth_state()[0] == "dummy-exec"
    assert not codex._refresh_via_cli()
    assert len(launches) == 1


@pytest.mark.parametrize("mode", [None, "off"])
def test_disabled_refresh_never_launches(monkeypatch, tmp_path, mode):
    monkeypatch.setattr(codex, "_refresh_mode", mode)
    with pytest.raises(codex.CredentialError):
        codex.fetch(NOW)
    write_auth(tmp_path)

    def reject(*args):
        raise http_error(403)

    monkeypatch.setattr(codex, "http_get_json", reject)
    with pytest.raises(urllib.error.HTTPError):
        codex.fetch(NOW)


@pytest.mark.parametrize("error", [
    http_error(429), http_error(503), urllib.error.URLError("offline"),
    json.JSONDecodeError("invalid JSON", "?", 0),
])
def test_oauth_network_rate_limit_and_decode_errors_do_not_launch(monkeypatch, tmp_path, error):
    write_auth(tmp_path)

    def reject(*args):
        raise error

    monkeypatch.setattr(codex, "http_get_json", reject)
    with pytest.raises(type(error)) as excinfo:
        codex.fetch(NOW)
    assert excinfo.value is error


def test_malformed_auth_does_not_launch(tmp_path):
    (tmp_path / "auth.json").write_text("[invalid", encoding="utf-8")
    with pytest.raises(codex.CredentialError):
        codex.fetch(NOW)


@pytest.mark.parametrize("base, expected", [
    ("https://chatgpt.com/backend-api/", codex.CODEX_USAGE_URL),
    ("https://chat.openai.com/", "https://chat.openai.com/backend-api/wham/usage"),
    ("https://chatgpt.com@proxy.example.test", codex.CODEX_USAGE_URL),
])
def test_oauth_first_honors_codex_home_and_parses_extras(monkeypatch, tmp_path, base, expected):
    write_auth(tmp_path)
    (tmp_path / "config.toml").write_text(
        f'# chatgpt_base_url = "https://ignored.example.test"\nchatgpt_base_url = "{base}"',
        encoding="utf-8",
    )
    calls = []

    def oauth(url, headers):
        calls.append(url)
        assert headers["Authorization"] == f"Bearer {DUMMY_TOKEN}"
        assert headers["ChatGPT-Account-Id"] == "dummy-account"
        if url.endswith("rate-limit-reset-credits"):
            return {"credits": []}
        return {
            **CODEX,
            "additional_rate_limits": [
                None,
                {"limit_name": "Broken test", "rate_limit": {
                    "primary_window": {"limit_window_seconds": 18000},
                }},
                {"metered_feature": "Test_Model", "limit_name": "Test model",
                 "rate_limit": CODEX["rate_limit"]},
            ],
            "credits": {"has_credits": False, "balance": 0},
            "spend_control": {"individual_limit": {"limit": "100", "used": 30}},
        }

    monkeypatch.setattr(codex, "http_get_json", oauth)
    usage = codex.fetch(NOW)
    assert calls == [expected, expected.removesuffix("usage") + "rate-limit-reset-credits"]
    assert [w.key for w in usage.windows] == ["5h", "test-model_5h"]
    assert [b.amount for b in usage.balances] == [0.0, 70.0]
