"""共通 HTTP helper の一時障害の 1 回再試行。実ネットワークには触れない。

_base._open を差し替え、_base._sleep を記録だけにする。やり直すかどうかは
呼出し自身の失敗だけで決まり、呼出しをまたぐ記録は持たない。
"""

from __future__ import annotations

import socket
import urllib.error

import pytest

from quotacanvas.providers import _base

URL = "https://api.example.test/usage"


class _FakeResponse:
    """_read_bounded が読める最小の応答。"""

    def __init__(self, body: bytes = b'{"ok": true}') -> None:
        self._body = body
        self.length = None
        self.fp = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read1(self, amt=None):
        chunk, self._body = self._body[:amt], self._body[amt:]
        return chunk

    read = read1


@pytest.fixture
def sleeps(monkeypatch):
    """_base._sleep を記録だけにして、実際には待たない。"""
    recorded = []
    monkeypatch.setattr(_base, "_sleep", recorded.append)
    return recorded


def _http_error(code: int, headers=None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(URL, code, "err", headers, None)


def _patch_open(monkeypatch, outcomes):
    """_open を outcomes の順に返す偽物に差し替え、呼び出し回数を返す。"""
    calls = []

    def fake_open(request, timeout):
        calls.append((request.get_method(), timeout))
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(_base, "_open", fake_open)
    return calls


@pytest.mark.parametrize("code", [502, 503, 504])
def test_transient_5xx_is_retried_once_then_succeeds(monkeypatch, sleeps, code):
    calls = _patch_open(monkeypatch, [_http_error(code), _FakeResponse()])
    assert _base.http_get_json(URL, {}) == {"ok": True}
    assert len(calls) == 2
    assert sleeps == [_base.RETRY_DELAY]


@pytest.mark.parametrize("code", [400, 401, 403, 404, 405, 429, 500])
def test_other_statuses_are_not_retried(monkeypatch, sleeps, code):
    calls = _patch_open(monkeypatch, [_http_error(code)])
    with pytest.raises(urllib.error.HTTPError):
        _base.http_get_json(URL, {})
    assert len(calls) == 1
    assert sleeps == []


def test_second_transient_failure_propagates(monkeypatch, sleeps):
    calls = _patch_open(monkeypatch, [_http_error(503), _http_error(503)])
    with pytest.raises(urllib.error.HTTPError) as raised:
        _base.http_get_json(URL, {})
    assert raised.value.code == 503
    assert len(calls) == 2          # 1 回だけやり直す
    assert len(sleeps) == 1         # 待つのは 1 回だけ


@pytest.mark.parametrize("exc", [
    urllib.error.URLError(socket.timeout("timed out")),
    urllib.error.URLError(ConnectionResetError("reset")),
    urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
    socket.timeout("timed out"),
    TimeoutError("timed out"),
    ConnectionResetError("reset"),
])
def test_connection_failures_are_retried_once(monkeypatch, sleeps, exc):
    calls = _patch_open(monkeypatch, [exc, _FakeResponse()])
    assert _base.http_get_json(URL, {}) == {"ok": True}
    assert len(calls) == 2
    assert len(sleeps) == 1


@pytest.mark.parametrize("exc", [
    urllib.error.URLError(OSError("certificate verify failed")),
    OSError("bad file descriptor"),
])
def test_non_connection_errors_are_not_retried(monkeypatch, sleeps, exc):
    calls = _patch_open(monkeypatch, [exc])
    with pytest.raises(BaseException):
        _base.http_get_json(URL, {})
    assert len(calls) == 1
    assert sleeps == []


def test_post_is_retried_too(monkeypatch, sleeps):
    calls = _patch_open(monkeypatch, [_http_error(503), _FakeResponse()])
    assert _base.http_post_json(URL, {}, {"k": "v"}) == {"ok": True}
    assert [method for method, _ in calls] == ["POST", "POST"]
    assert len(sleeps) == 1


def test_body_read_failure_is_not_retried(monkeypatch, sleeps):
    """接続はできて本文の読み取りだけが失敗した場合はやり直さない。"""

    class _BrokenResponse(_FakeResponse):
        def read1(self, amt=None):
            raise TimeoutError("response read timed out")

    calls = _patch_open(monkeypatch, [_BrokenResponse()])
    with pytest.raises(TimeoutError):
        _base.http_get_json(URL, {})
    assert len(calls) == 1
    assert sleeps == []


def test_read_timeout_raised_by_open_is_not_retried(monkeypatch, sleeps):
    """_open から _ReadTimeout が出ても (リダイレクト途中の読み捨ての打ち切り)
    やり直さない。既存の呼び出し側は TimeoutError として受け取れる。"""
    calls = _patch_open(monkeypatch, [_base._ReadTimeout("budget")])
    with pytest.raises(TimeoutError):
        _base.http_get_json(URL, {})
    assert len(calls) == 1
    assert sleeps == []


# ------------------------------------------------------------- Retry-After

def test_retry_after_seconds_is_respected(monkeypatch, sleeps):
    _patch_open(monkeypatch, [_http_error(503, {"Retry-After": "7"}), _FakeResponse()])
    assert _base.http_get_json(URL, {}) == {"ok": True}
    assert sleeps == [7.0]


@pytest.mark.parametrize("raw, expected", [
    ("999", _base.RETRY_AFTER_MAX),   # 長時間は待たずに上限で頭打ち
    ("0", 0.0),
    ("-5", 0.0),
])
def test_retry_after_is_clamped(monkeypatch, sleeps, raw, expected):
    _patch_open(monkeypatch, [_http_error(503, {"Retry-After": raw}), _FakeResponse()])
    _base.http_get_json(URL, {})
    assert sleeps == [expected]


def test_retry_after_http_date_is_parsed(monkeypatch, sleeps):
    future = _base._utc_now() + _base.timedelta(seconds=5)
    raw = future.strftime("%a, %d %b %Y %H:%M:%S GMT")
    _patch_open(monkeypatch, [_http_error(503, {"Retry-After": raw}), _FakeResponse()])
    _base.http_get_json(URL, {})
    assert 4.0 <= sleeps[0] <= 6.0


@pytest.mark.parametrize("raw", ["garbage", "1e309", "nan", ""])
def test_broken_retry_after_falls_back_to_default(monkeypatch, sleeps, raw):
    _patch_open(monkeypatch, [_http_error(503, {"Retry-After": raw}), _FakeResponse()])
    _base.http_get_json(URL, {})
    assert sleeps == [_base.RETRY_DELAY]


# --------------------------------------------- 呼出しごとに 1 回だけ (独立した job)

def test_independent_job_retries_even_after_another_job_retried(monkeypatch, sleeps):
    """別のジョブが同じ URL を直前にやり直していても、独立した呼出しは自分でも
    1 回やり直す (呼出しをまたぐ記録で抑止しない)。

    常駐の取得が 503 でやり直す間に、別の取得 (手動 detect など) が同じ URL で
    503 を受けても、その取得は取り直せる。"""
    calls = _patch_open(monkeypatch, [
        _http_error(503), _FakeResponse(),    # job1: 503 → やり直して成功
        _http_error(503), _FakeResponse(),    # job2: 同じ URL で 503 → やり直して成功
    ])
    assert _base.http_get_json(URL, {}) == {"ok": True}
    assert len(sleeps) == 1
    assert _base.http_get_json(URL, {}) == {"ok": True}
    assert len(calls) == 4
    assert len(sleeps) == 2                   # job2 も自分の分を 1 回だけ待つ


def test_post_with_different_bodies_are_retried_independently(monkeypatch, sleeps):
    """同じ URL への POST でも、本文が違えば別の要求として 1 回ずつやり直す。"""
    seen = []   # 失敗した要求の本文 (やり直しの 1 回目だけ記録)

    def fake_open(request, timeout):
        if request.data not in seen:
            seen.append(request.data)
            raise _http_error(503)   # 各本文で最初の 1 回だけ失敗させる
        return _FakeResponse()

    monkeypatch.setattr(_base, "_open", fake_open)
    assert _base.http_post_json(URL, {}, {"a": 1}) == {"ok": True}
    assert _base.http_post_json(URL, {}, {"a": 2}) == {"ok": True}
    assert seen == [b'{"a": 1}', b'{"a": 2}']   # 本文ごとにやり直した
    assert len(sleeps) == 2                       # 待つのは各 1 回ずつ


def test_plain_success_does_not_sleep(monkeypatch, sleeps):
    calls = _patch_open(monkeypatch, [_FakeResponse()])
    assert _base.http_get_json(URL, {}) == {"ok": True}
    assert len(calls) == 1
    assert sleeps == []
