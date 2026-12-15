import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError

import pytest

from quotacanvas import cli, providers, status
from quotacanvas.config import load_config
from quotacanvas.history import History
from quotacanvas.i18n import t, translations
from quotacanvas.keychain import KeychainError
from quotacanvas.models import ProviderUsage


NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz)


def _unexpected(*args, **kwargs):
    pytest.fail("doctor must not fetch or write engine state")


@pytest.fixture
def local_state(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('[display]\nlanguage = "en"\n[providers.grok]\nenabled = false\n', encoding="utf-8")
    monkeypatch.setattr(cli, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(cli, "datetime", FrozenDatetime)
    monkeypatch.setattr(cli, "_open_screen", _unexpected)
    monkeypatch.setattr(cli, "_update_detect_cache", _unexpected)
    monkeypatch.setattr(providers, "detect_all", _unexpected)
    monkeypatch.setattr(providers.codex, "_refresh_mode", None)
    monkeypatch.setattr(providers.codex, "_child", None)
    monkeypatch.setattr(providers.local, "fetch_all", _unexpected)
    monkeypatch.setattr(providers.local.keychain, "read_available", _unexpected)
    monkeypatch.setattr(providers, "REGISTRY", {
        pid: replace(provider, detect=lambda: providers.Detection(
            False, None, t("providers.no_credentials")), fetch=_unexpected)
        for pid, provider in providers.REGISTRY.items()
    })
    return config


def _run_doctor(config, capsys, *args):
    assert cli.main(["doctor", "--config", str(config), "--json", *args]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    return report, {entry["provider"]: entry for entry in report["providers"]}


def test_doctor_old_status_and_missing_credentials(local_state, tmp_path, capsys):
    old = (NOW - timedelta(hours=2)).isoformat()
    status.write_status({"updated_at": old, "windows": [
        {"provider": "codex", "fetched_at": old},
        {"provider": "claude", "fetched_at": old, "stale_error": "HTTP 429"},
        {"provider": "glm", "error": "API キーが未設定"},
    ], "errors": [
        {"provider": "openrouter", "error": "parse:invalid JSON"},
        {"provider": "grok", "error": "HTTP 404"},
    ]}, cli.STATUS_PATH)
    last_good = tmp_path / "last-good.json"
    last_good.write_text(json.dumps({"claude": {"fetched_at": old}}))
    rate_limit = tmp_path / "rate-limit.json"
    rate_limit.write_text(json.dumps({
        "claude": {"until": (NOW + timedelta(seconds=90)).isoformat()},
        "glm": {"until": old},
    }))
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    report, rows = _run_doctor(local_state, capsys)

    assert report["status"] == {"updated_at": old, "age_seconds": 7200,
                                "stale": True, "reason": "old", "paused": False}
    assert rows["codex"]["fetch_state"] == "ok"
    assert rows["codex"]["age_seconds"] == 7200
    assert rows["claude"]["stale_error"] == "HTTP 429"
    assert rows["claude"]["error_kind"] == "transient"
    assert rows["claude"]["using_last_good"] is True
    assert rows["claude"]["last_good_age_seconds"] == 7200
    assert rows["claude"]["backoff_seconds"] == 90
    assert rows["claude"]["retry_after"] is None
    assert rows["glm"]["error_kind"] == "unconfigured"
    assert rows["glm"]["backoff_seconds"] is None
    assert rows["glm"]["credentials_detected"] is False
    assert rows["glm"]["source"] is None
    assert rows["openrouter"]["error_kind"] == "parse"
    assert rows["grok"]["error_kind"] == "permanent"
    assert rows["grok"]["enabled"] is False
    assert rows["kimi"]["fetch_state"] == "unknown"
    assert rows["kimi"]["using_last_good"] is None
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir()}


@pytest.mark.parametrize("pid, key, kind", [
    ("gemini", "providers.gemini.agy_timeout", "transient"),
    ("gemini", "providers.gemini.agy_invalid", "parse"),
    ("gemini", "providers.gemini.no_quota", "parse"),
    ("gemini", "providers.gemini.agy_missing", "permanent"),
    ("gemini", "providers.gemini.agy_version_old", "permanent"),
    ("gemini", "providers.gemini.agy_failed", "permanent"),
    ("muse", "providers.muse_resolve_unavailable", "transient"),
    ("muse", "providers.muse.app_stale", "transient"),
    ("muse", "providers.muse.logged_out", "relogin"),
    ("muse", "providers.muse.login_required", "unconfigured"),
    ("opendesign", "providers.opendesign_bad_api_url", "permanent"),
    ("claude", "providers.security_unavailable", "permanent"),
    ("claude", "providers.token_expired_refreshing", "transient"),
    ("codex", "providers.token_expired_refreshing", "transient"),
    ("claude", "timeout", "transient"),
    ("glm", "cli.keychain.timeout", "transient"),
    ("glm", "cli.keychain.cannot_run", "permanent"),
])
def test_fixed_failures_classify_in_status_and_doctor(local_state, capsys, pid, key, kind):
    cfg = load_config(local_state)
    reason = key if key == "timeout" else t(key)

    def fetch(at):
        if key == "providers.gemini.no_quota":
            return ProviderUsage(pid, "Gemini", error=reason, fetched_at=at)
        error_type = KeychainError if pid == "glm" else providers.CredentialError
        raise error_type(reason)

    providers.REGISTRY[pid] = replace(providers.REGISTRY[pid], fetch=fetch)
    usages = providers.fetch_all(NOW, enabled={pid})
    if key != "providers.gemini.no_quota":
        assert usages[0].error_kind == kind
    payload = status.build_status(cfg, [], usages, NOW)
    saved = payload["provider_fetches"][pid]
    assert saved["error"] == reason
    assert saved["error_kind"] == kind
    # Older status snapshots can include a classification based on the exception type.
    saved["error_kind"] = "permanent" if kind == "parse" else "relogin"
    status.write_status(payload, cli.STATUS_PATH)
    _, rows = _run_doctor(local_state, capsys)
    assert rows[pid]["error"] == reason
    assert rows[pid]["error_kind"] == kind


@pytest.mark.parametrize("key, key_env, expected, auth", [
    (None, False, None, "unverified"),
    (None, True, False, "missing"),
    ("DUMMY_KEYCHAIN_VALUE", False, True, "found"),
])
def test_doctor_local_keys_are_optional(local_state, capsys, monkeypatch,
                                        key, key_env, expected, auth):
    with local_state.open("a", encoding="utf-8") as handle:
        handle.write('\n[providers.local.dummy]\n'
                     'base_url = "http://example.test"\ncapacity = 2\n')
        if key_env:
            handle.write('api_key_env = "DUMMY_LOCAL_SERVER_KEY"\n')
    monkeypatch.delenv("DUMMY_LOCAL_SERVER_KEY", raising=False)
    monkeypatch.setattr(providers.local.keychain, "read_available", lambda account: key)

    _, rows = _run_doctor(local_state, capsys)
    row = rows["local:1"]
    assert row["credentials_detected"] is expected
    assert row["source"] == ("keychain" if key else None)
    assert rows["gemini"]["credentials_detected"] is None
    assert rows["muse"]["credentials_detected"] is None
    assert cli.main(["doctor", "--config", str(local_state)]) == 0
    line = next(line for line in capsys.readouterr().out.splitlines()
                if line.startswith("local:1"))
    assert f"credentials {auth}" in line


def test_doctor_reports_unavailable_local_keychain(local_state, capsys, monkeypatch):
    with local_state.open("a", encoding="utf-8") as handle:
        handle.write('\n[providers.local.dummy]\n'
                     'base_url = "http://example.test"\ncapacity = 2\n'
                     'api_key_env = "DUMMY_LOCAL_SERVER_KEY"\n')
    monkeypatch.delenv("DUMMY_LOCAL_SERVER_KEY", raising=False)

    def unavailable(account):
        raise KeychainError(t("providers.keychain_unavailable"))

    monkeypatch.setattr(providers.local.keychain, "read_available", unavailable)
    _, rows = _run_doctor(local_state, capsys)
    assert rows["local:1"]["credentials_detected"] is None
    assert rows["local:1"]["detection_error"] == t("providers.keychain_unavailable")


@pytest.mark.parametrize("reason", ["metric not found", "invalid metrics"])
def test_doctor_shows_fixed_local_metrics_errors(local_state, capsys, monkeypatch, reason):
    with local_state.open("a", encoding="utf-8") as handle:
        handle.write('\n[providers.local.dummy]\n'
                     'base_url = "http://example.test"\ncapacity = 2\n')
    monkeypatch.setattr(providers.local.keychain, "read_available", lambda account: None)
    status.write_status({"updated_at": NOW.isoformat(), "windows": [
        {"provider": "local:dummy", "error": reason},
    ]}, cli.STATUS_PATH)
    _, rows = _run_doctor(local_state, capsys)
    assert rows["local:1"]["error"] == reason
    assert rows["local:1"]["error_kind"] == "parse"


@pytest.mark.parametrize("code, kind, detail", [
    (429, "transient", "HTTP 429"),
    (503, "transient", "HTTP 503"),
    (404, "permanent", "HTTP 404"),
    (200, "parse", "invalid response"),
])
def test_doctor_classifies_muse_ingest_failures(local_state, tmp_path, capsys, monkeypatch,
                                               code, kind, detail):
    dummy_private = "DUMMY_COOKIE https://example.test/private"
    cache = tmp_path / "muse-usage.json"
    cache.write_text(json.dumps({"status": code, "result": "error", "detail": dummy_private}))
    monkeypatch.setattr(providers.muse, "_usage_file", lambda: cache)
    cfg = load_config(local_state)
    providers.REGISTRY["muse"] = replace(providers.REGISTRY["muse"], fetch=providers.muse.fetch)

    usages = providers.fetch_all(NOW, enabled={"muse"})
    assert usages[0].error_kind == kind
    assert dummy_private not in usages[0].error
    payload = status.build_status(cfg, [], usages, NOW)
    saved = payload["provider_fetches"]["muse"]
    expected = t("providers.muse.ingest_error", detail=detail)
    assert saved["error"] == expected
    assert saved["error_kind"] == kind

    # A legacy status can contain the detailed message and the wrong kind.
    saved["error"] = t("providers.muse.ingest_error", detail=detail if code != 200 else dummy_private)
    saved["error_kind"] = "relogin"
    status.write_status(payload, cli.STATUS_PATH)
    report, rows = _run_doctor(local_state, capsys)
    assert rows["muse"]["error"] == expected
    assert rows["muse"]["error_kind"] == kind
    assert dummy_private not in json.dumps(report)


@pytest.mark.parametrize("stage", ["page_load", "timeout"])
def test_doctor_classifies_muse_failure_stage(local_state, tmp_path, capsys,
                                             monkeypatch, stage):
    cache = tmp_path / "muse-usage.json"
    monkeypatch.setattr(providers.muse, "_usage_file", lambda: cache)
    providers.muse.ingest_failure(stage, now=NOW.timestamp())
    cfg = load_config(local_state)
    providers.REGISTRY["muse"] = replace(providers.REGISTRY["muse"],
                                         fetch=providers.muse.fetch)
    usages = providers.fetch_all(NOW, enabled={"muse"})
    assert usages[0].error_kind == "transient"
    payload = status.build_status(cfg, [], usages, NOW)
    saved = payload["provider_fetches"]["muse"]
    expected = t("providers.muse.failure", stage=stage)
    assert saved["error"] == expected
    assert saved["error_kind"] == "transient"
    # Legacy status with an untrusted stage must be sanitized and classified.
    secret = "DUMMY_SECRET https://example.test/private"
    saved["error"] = t("providers.muse.failure", stage=secret)
    saved["error_kind"] = "permanent"
    status.write_status(payload, cli.STATUS_PATH)
    report, rows = _run_doctor(local_state, capsys)
    expected_unknown = {tpl.format(stage="unknown")
                        for tpl in translations("providers.muse.failure")}
    assert rows["muse"]["error"] in expected_unknown
    assert rows["muse"]["error_kind"] == "transient"
    assert "DUMMY_SECRET" not in json.dumps(report)


@pytest.mark.parametrize("mode, cli_found, expected_source", [
    ("cli", True, "codex_app_server"),
    ("cli", False, None),
    ("exec", True, None),
    ("off", True, None),
])
def test_doctor_checks_codex_app_server_in_configured_mode(
        local_state, tmp_path, capsys, monkeypatch, mode, cli_found, expected_source):
    codex = providers.codex
    with local_state.open("a", encoding="utf-8") as handle:
        handle.write(f'\n[providers.codex]\ntoken_refresh = "{mode}"\n')
    (tmp_path / "auth.json").write_text('{}', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex, "_refresh_mode", None if mode == "cli" else "cli")
    searches = []

    def find_cli(path):
        searches.append(path)
        return "/example/bin/codex" if cli_found else None

    monkeypatch.setattr(codex, "_find_codex_cli", find_cli)
    monkeypatch.setattr(codex.process, "start", _unexpected)
    providers.REGISTRY["codex"] = replace(providers.REGISTRY["codex"], detect=codex.detect)

    _, rows = _run_doctor(local_state, capsys)
    row = rows["codex"]
    assert len(searches) == (1 if mode == "cli" else 0)
    assert row["detected"] is (expected_source is not None)
    assert row["source"] == expected_source
    if expected_source is not None:
        assert row["credentials_detected"] is None
        assert row["detection_error"] is None
    else:
        assert row["credentials_detected"] is False
        assert row["detection_error"] == t("providers.no_credentials")


def test_doctor_preserves_429_metadata_through_poller_redraws(local_state, tmp_path, capsys):
    fetched = NOW - timedelta(hours=1)
    limited_at = NOW - timedelta(minutes=1)
    cfg = load_config(local_state)

    def fetch(at):
        if at == fetched:
            return ProviderUsage("claude", "Claude", fetched_at=at)
        if at == limited_at:
            raise HTTPError("https://example.test/usage", 429, "dummy", {"Retry-After": "180"}, None)
        return _unexpected()

    providers.REGISTRY["claude"] = replace(providers.REGISTRY["claude"], fetch=fetch)
    history = History(tmp_path / "history.jsonl")
    poller = cli.Poller(history, enabled={"claude"})
    poller.fetch(fetched)
    first_failure = poller.fetch(limited_at)
    deferred = poller.fetch(NOW)
    for usages in (first_failure, deferred):
        status.write_status(status.build_status(cfg, [], usages, NOW), cli.STATUS_PATH)
        _, rows = _run_doctor(local_state, capsys)
        row = rows["claude"]
        assert row["fetched_at"] == fetched.astimezone().isoformat()
        assert row["age_seconds"] == 3600
        assert row["last_attempt_age_seconds"] == 60
        assert row["retry_after"] == 180
        assert row["backoff_seconds"] == 120
        assert row["error_kind"] == "transient"
        assert row["fetch_state"] == "stale"
        assert row["using_last_good"] is True

    restarted = cli.Poller(history, enabled={"claude"})
    status.write_status(status.build_status(cfg, [], restarted.fetch(NOW), NOW), cli.STATUS_PATH)
    _, rows = _run_doctor(local_state, capsys)
    assert rows["claude"]["retry_after"] is None
    assert rows["claude"]["last_attempt_at"] is None
    assert rows["claude"]["backoff_seconds"] == 120


def test_doctor_redacts_saved_errors_sources_and_local_names(local_state, tmp_path, capsys, monkeypatch):
    secrets = ["DUMMY_BEARER", "DUMMY_COOKIE", "DUMMY_API_KEY", "dummy-private-host"]
    private_path = str(tmp_path / "private" / "config.json")
    raw = f"Bearer {secrets[0]} Cookie={secrets[1]} key={secrets[2]} file={private_path}"
    with local_state.open("a", encoding="utf-8") as handle:
        handle.write('\n[providers.local.dummy-private-host]\n'
                     'base_url = "http://dummy-private-host.example.test"\n'
                     'capacity = 2\napi_key_env = "DUMMY_API_KEY"\n')
    monkeypatch.setenv("DUMMY_API_KEY", secrets[2])
    monkeypatch.setattr(providers.local.keychain, "read_available", lambda *args: None)
    for pid, detect in {
        "opendesign": lambda: providers.Detection(True, t("providers.detect.opendesign_config", path=private_path)),
        "glm": lambda: providers.Detection(True, t("providers.detect.glm", source=t("providers.detect.glm_env"))),
        "codex": lambda: providers.Detection(True, "Codex app-server"),
        "gemini": lambda: providers.Detection(True, t("providers.detect.gemini")),
        "grok": lambda: providers.Detection(False, None, raw),
    }.items():
        providers.REGISTRY[pid] = replace(providers.REGISTRY[pid], detect=detect)
    usages = [ProviderUsage("opendesign", "OpenDesign", error=raw,
                            error_kind="permanent", fetched_at=NOW),
              ProviderUsage("grok", "Grok", error=raw, error_kind=raw, fetched_at=NOW)]
    payload = status.build_status(load_config(local_state), [], usages, NOW)
    assert raw not in json.dumps(payload["provider_fetches"])
    status.write_status(payload, cli.STATUS_PATH)
    # Malformed quota rows can carry arbitrary values. The report reads only metadata.
    (tmp_path / "last-good.json").write_text(json.dumps({"opendesign": {
        "fetched_at": NOW.isoformat(), "windows": [{"used_percent": raw}], "name": raw,
    }}))

    report, rows = _run_doctor(local_state, capsys)
    assert rows["opendesign"]["source"] == "cli_login"
    assert rows["opendesign"]["error_kind"] == "permanent"
    assert rows["opendesign"]["error"] == "Failure details withheld"
    assert rows["glm"]["source"] == "environment"
    assert rows["codex"]["credentials_detected"] is None
    assert rows["gemini"]["credentials_detected"] is None
    assert rows["grok"]["error_kind"] is None
    assert rows["local:1"]["source"] == "environment"
    assert rows["local:1"]["credentials_detected"] is True
    assert cli.main(["doctor", "--config", str(local_state)]) == 0
    text = capsys.readouterr().out
    assert "permanent" in text
    assert "credentials missing" in text
    report_path = tmp_path / "diagnostics.json"
    assert cli.main(["doctor", "--config", str(local_state), "--output", str(report_path)]) == 0
    assert json.loads(report_path.read_text()) == report
    for value in [*secrets, private_path]:
        assert value not in text
        assert value not in report_path.read_text()
    assert cli.main(["doctor", "--config", str(local_state), "--output", str(report_path)]) == 1
    assert str(report_path) not in capsys.readouterr().err
    assert json.loads(report_path.read_text()) == report


def test_doctor_missing_status_reports_saved_last_good_only(local_state, tmp_path, capsys):
    (tmp_path / "last-good.json").write_text(json.dumps({"claude": {"fetched_at": NOW.isoformat()}}))
    report, rows = _run_doctor(local_state, capsys)
    assert report["status"]["reason"] == "missing"
    assert rows["claude"]["using_last_good"] is None
    assert rows["claude"]["last_good_available"] is True
    assert rows["claude"]["last_good_age_seconds"] == 0


def test_doctor_reports_backoff_without_status(local_state, tmp_path, capsys):
    (tmp_path / "rate-limit.json").write_text(json.dumps({
        "claude": {"until": (NOW + timedelta(minutes=2)).isoformat()},
    }))
    _, rows = _run_doctor(local_state, capsys)
    assert rows["claude"]["error"] == "HTTP 429"
    assert rows["claude"]["error_kind"] == "transient"
    assert rows["claude"]["backoff_seconds"] == 120
    assert rows["claude"]["using_last_good"] is None


def test_doctor_invalid_config_has_safe_json_error(local_state, capsys, monkeypatch):
    monkeypatch.setattr(cli, "set_language", lambda choice: "en")
    local_state.write_text('[providers.local.dummy]\nbase_url = "DUMMY_PRIVATE_VALUE"\n')
    assert cli.main(["doctor", "--config", str(local_state), "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {"error": "Invalid configuration", "error_kind": "permanent"}
