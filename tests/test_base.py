"""共通 HTTP helper のエラー分類 (prefix) と秘密の非包含。通信しない。"""

from __future__ import annotations

import json
import socket
import ssl
import urllib.error

import pytest

from quotacanvas import providers
from quotacanvas.keychain import KeychainError
from quotacanvas.providers import _base


URL = "https://api.example.test/usage"


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "err", None, None)


@pytest.mark.parametrize("exc, kind, text", [
    (_http_error(401), _base.ErrorKind.RELOGIN, "relogin:HTTP 401"),
    (_http_error(403), _base.ErrorKind.RELOGIN, "relogin:HTTP 403"),
    (_http_error(429), _base.ErrorKind.TRANSIENT, "transient:HTTP 429"),
    (_http_error(500), _base.ErrorKind.TRANSIENT, "transient:HTTP 500"),
    (_http_error(503), _base.ErrorKind.TRANSIENT, "transient:HTTP 503"),
    (_http_error(404), _base.ErrorKind.PERMANENT, "permanent:HTTP 404"),
    (TimeoutError("slow"), _base.ErrorKind.TRANSIENT, "transient:timeout"),
    (socket.timeout("slow"), _base.ErrorKind.TRANSIENT, "transient:timeout"),
    (urllib.error.URLError(OSError("refused")), _base.ErrorKind.TRANSIENT,
     "transient:network error"),
    # 再試行の対象になる接続系の失敗は TRANSIENT に揃える
    (ConnectionResetError("reset"), _base.ErrorKind.TRANSIENT,
     "transient:ConnectionResetError"),
    (ConnectionError("broken"), _base.ErrorKind.TRANSIENT,
     "transient:ConnectionError"),
    (urllib.error.URLError(ConnectionResetError("reset")),
     _base.ErrorKind.TRANSIENT, "transient:network error"),
    (socket.gaierror(-2, "Name or service not known"),
     _base.ErrorKind.TRANSIENT, "transient:gaierror"),
    # 証明書の検証失敗は再試行もせず TRANSIENT にしない
    (ssl.SSLCertVerificationError("verify failed"), _base.ErrorKind.PERMANENT,
     "permanent:SSLCertVerificationError"),
    (urllib.error.URLError(ssl.SSLCertVerificationError("verify failed")),
     _base.ErrorKind.PERMANENT, "permanent:network error"),
    (json.JSONDecodeError("x", "y", 0), _base.ErrorKind.PARSE, "parse:invalid JSON"),
    (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), _base.ErrorKind.PARSE,
     "parse:invalid JSON"),
    (ValueError("bad"), _base.ErrorKind.PARSE, "parse:ValueError"),
    (RuntimeError("boom"), _base.ErrorKind.PERMANENT, "permanent:RuntimeError"),
])
def test_describe_error_prefixes_kind(exc, kind, text):
    assert _base._classify(exc) is kind
    assert _base.describe_error(exc) == text


def test_credential_error_is_unconfigured():
    exc = _base.CredentialError("API キーが未設定")
    assert _base._classify(exc) is _base.ErrorKind.UNCONFIGURED
    assert _base.describe_error(exc) == "unconfigured:API キーが未設定"


def test_keychain_error_is_relogin():
    exc = KeychainError("cannot read keychain")
    assert _base._classify(exc) is _base.ErrorKind.RELOGIN


def test_short_reason_keeps_bare_text_for_compatibility():
    """_short_reason は従来どおり prefix を付けない (status.json 互換)。"""
    assert _base._short_reason(_http_error(401)) == "HTTP 401"
    assert _base._short_reason(_http_error(503)) == "HTTP 503"
    assert _base._short_reason(TimeoutError("x")) == "timeout"
    assert _base._short_reason(ValueError("x")) == "ValueError"


@pytest.mark.parametrize("text, expected", [
    ("relogin:HTTP 401", _base.ErrorKind.RELOGIN),
    ("transient:HTTP 503", _base.ErrorKind.TRANSIENT),
    ("parse:invalid JSON", _base.ErrorKind.PARSE),
    ("permanent:HTTP 404", _base.ErrorKind.PERMANENT),
    # prefix の無い従来の短い reason も推定できる
    ("HTTP 401", _base.ErrorKind.RELOGIN),
    ("HTTP 429", _base.ErrorKind.TRANSIENT),
    ("HTTP 500", _base.ErrorKind.TRANSIENT),
    ("HTTP 404", _base.ErrorKind.PERMANENT),
    ("timeout", _base.ErrorKind.TRANSIENT),
    ("network error", _base.ErrorKind.TRANSIENT),
    ("invalid JSON", _base.ErrorKind.PARSE),
    ("ValueError", _base.ErrorKind.PARSE),
])
def test_classify_error_round_trips(text, expected):
    assert _base.classify_error(text) is expected


@pytest.mark.parametrize("text", ["", "weird thing", "HTTP abc", None])
def test_classify_error_unknown_is_none(text):
    assert _base.classify_error(text) is None


def test_classified_error_is_transported_in_provider_usage(monkeypatch):
    """fetch_all が ProviderUsage.error に入れた文字列を種類で判別できる。"""
    import dataclasses
    from datetime import datetime, timezone
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    boom = dataclasses.replace(
        providers.REGISTRY["glm"],
        fetch=lambda moment: (_ for _ in ()).throw(_http_error(503)))
    monkeypatch.setattr(providers, "REGISTRY", {"glm": boom})
    usage = providers.fetch_all(now, enabled={"glm"})[0]
    assert usage.error == "HTTP 503"       # status.json の形は変えない
    assert _base.classify_error(usage.error) is _base.ErrorKind.TRANSIENT
    assert usage.error_kind == "transient"  # 構造化した分類も下流へ渡る


def test_fetch_all_sets_error_kind_for_each_failure(monkeypatch):
    """fetch_all は例外の種類を error_kind に入れ、error は短い理由のまま。"""
    import dataclasses
    from datetime import datetime, timezone
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)

    def _boom(exc):
        def fetch(moment):
            raise exc
        return dataclasses.replace(providers.REGISTRY["glm"], fetch=fetch)

    cases = [
        (_http_error(401), "HTTP 401", "relogin"),
        (_http_error(429), "HTTP 429", "transient"),
        (ConnectionResetError("reset"), "ConnectionResetError", "transient"),
        (ValueError("bad"), "ValueError", "parse"),
    ]
    for exc, text, kind in cases:
        monkeypatch.setattr(providers, "REGISTRY", {"glm": _boom(exc)})
        usage = providers.fetch_all(now, enabled={"glm"})[0]
        assert usage.error == text
        assert usage.error_kind == kind


def test_second_connection_reset_failure_is_transient(monkeypatch):
    """2 回目も ConnectionResetError で失敗した呼出しの分類が transient 系になる。"""
    from datetime import datetime, timezone
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(_base, "_sleep", lambda seconds: None)

    calls = []

    def fake_open(request, timeout):
        calls.append(request.full_url)
        raise ConnectionResetError("reset")

    monkeypatch.setattr(_base, "_open", fake_open)

    def fetch(moment):
        return _base.http_get_json(URL, {})

    import dataclasses
    provider = dataclasses.replace(providers.REGISTRY["glm"], fetch=fetch)
    monkeypatch.setattr(providers, "REGISTRY", {"glm": provider})
    usage = providers.fetch_all(now, enabled={"glm"})[0]

    assert len(calls) == 2                      # 1 回やり直してから失敗
    assert usage.error == "ConnectionResetError"
    assert usage.error_kind == _base.ErrorKind.TRANSIENT.value
    assert _base.classify_error(usage.error) is _base.ErrorKind.TRANSIENT


def test_provider_usage_error_kind_is_additive_in_status(tmp_path):
    """診断用の分類を追加しても、既存の errors と last-good の形式は保つ。"""
    from datetime import datetime, timezone
    from quotacanvas import lastgood, status
    from quotacanvas.config import load_config
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    usage = providers.ProviderUsage(
        "glm", "GLM", [], "HTTP 503", now, error_kind="transient")

    assert "error_kind" not in lastgood._encode_usage(usage)

    cfg = load_config(tmp_path / "config.toml")
    payload = status.build_status(cfg, [], [usage], now)
    assert payload["errors"] == [{"provider": "glm", "name": "GLM", "error": "HTTP 503"}]
    assert payload["provider_fetches"]["glm"]["error_kind"] == "transient"


def test_provider_usage_keeps_positional_arguments():
    """error_kind は末尾の任意フィールドで、既存の位置引数を壊さない。"""
    import dataclasses
    from datetime import datetime, timezone
    now = datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    usage = providers.ProviderUsage("glm", "GLM", [], "HTTP 429", now, [], 5.0,
                                    "stale", [], None)
    assert usage.retry_after == 5.0
    assert usage.stale_error == "stale"
    assert usage.error_kind is None
    assert [f.name for f in dataclasses.fields(usage)][-1] == "error_kind"


def test_describe_error_never_leaks_headers_or_tokens():
    """Authorization や秘密の値を含む例外文でも、出力に値を出さない。"""
    secret = "Bearer sk-super-secret-token"
    exc = urllib.error.HTTPError(URL, 401, "Unauthorized " + secret,
                                 {"Authorization": secret}, None)
    text = _base.describe_error(exc)
    assert "sk-super-secret-token" not in text
    assert text == "relogin:HTTP 401"


def test_network_error_text_does_not_leak_reason_detail():
    exc = urllib.error.URLError(OSError("connect to token=abc123 failed"))
    text = _base.describe_error(exc)
    assert "abc123" not in text
    assert text == "transient:network error"
