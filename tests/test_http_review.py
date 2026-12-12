"""Regression tests for bounded HTTP reads and status failures; no network."""
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quotacanvas import service_status
from quotacanvas.config import LocalProvider
from quotacanvas.providers import _base, local

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize("raise_on_fetch", [False, True])
def test_missing_status_is_failed_and_preserves_previous_value(raise_on_fetch):
    monitor = service_status.ServiceStatusMonitor(fetch=lambda now: {})
    monitor._run(NOW)
    assert monitor.entries() == []
    source = service_status.SOURCES[0]
    monitor._fetch = lambda now: {source.provider: service_status._Result(
        True, entry=service_status.unknown_entry(source))}
    monitor._run(NOW)
    def missing_or_error(now):
        if raise_on_fetch:
            raise RuntimeError("dummy failure")
        return {}
    monitor._fetch = missing_or_error
    monitor._run(NOW)
    assert monitor.entries()[0]['stale'] is True
    assert len(monitor.entries()) == 1


@pytest.mark.parametrize('url, key, warn', [
    ('http://example.test', 'dummy-key', True),
    ('http://user:pass@example.test', 'dummy-key', True),
    ('http://localhost', 'dummy-key', False),
    ('http://127.10.20.30', 'dummy-key', False),
    ('http://[::1]', 'dummy-key', False),
    ('http://localhost.example.test', 'dummy-key', True),
    ('https://example.test', 'dummy-key', False),
    ('http://example.test', None, False),
])
def test_key_warning(monkeypatch, caplog, url, key, warn):
    monkeypatch.setattr(local, '_warned_origins', set())
    monkeypatch.setattr(local, 'locate_local_key_with_status', lambda *args: (key, '', None))
    monkeypatch.setattr(local, '_http_get_text', lambda *args: 'tensorfold:num_requests_running 0\ntensorfold:num_requests_waiting 0\n')
    entry = LocalProvider(name='test', base_url=url, capacity=1)
    with caplog.at_level(logging.WARNING, logger='quotacanvas'):
        local.fetch_one('test', entry, NOW)
        local.fetch_one('test', entry, NOW)
    assert len(caplog.records) == int(warn)
    assert 'dummy-key' not in caplog.text
    assert 'user:pass' not in caplog.text


def test_socket_timeout_uses_exact_remaining_budget(monkeypatch):
    class Sock:
        def settimeout(self, value):
            self.timeout = value
        def recv(self):
            return b'x'
    monkeypatch.setattr(_base.time, 'monotonic', lambda: 10.0)
    sock = Sock()
    _base._DeadlineSocket(sock, 10.01, 3).recv()
    assert sock.timeout == pytest.approx(0.01)


def test_read_body_enforces_deadline_inside_chunked_read(monkeypatch):
    clock = [0.0]
    class Sock:
        def settimeout(self, seconds):
            self.timeout = seconds
        def recv_into(self, buf):
            clock[0] += 0.6
            return 1
    sock = Sock()
    raw = SimpleNamespace(_sock=sock)
    class Response:
        fp = SimpleNamespace(raw=raw)
        def read1(self, size):
            self.fp.raw._sock.recv_into(bytearray(1))
            self.fp.raw._sock.recv_into(bytearray(1))
            self.fp.raw._sock.recv_into(bytearray(1))
            return b'x'
    monkeypatch.setattr(_base.time, 'monotonic', lambda: clock[0])
    with pytest.raises(TimeoutError):
        _base.read_body(Response(), 10, 1.0, 2.0)
    assert sock.timeout == pytest.approx(0.4)
    assert raw._sock is sock


@pytest.mark.parametrize('size', [4, 5])
def test_read_body_size_boundary(size):
    import io
    response = io.BytesIO(b'x' * size)
    if size == 4:
        assert _base.read_body(response, 4, _base.time.monotonic() + 1) == b'xxxx'
    else:
        with pytest.raises(_base.ResponseTooLarge):
            _base.read_body(response, 4, _base.time.monotonic() + 1)


def test_chunked_response_and_truncated_length_use_real_http_parser():
    import http.client
    import socket

    def response(data):
        reader, writer = socket.socketpair()
        writer.sendall(data)
        writer.close()
        result = http.client.HTTPResponse(reader)
        result.begin()
        return reader, result

    reader, result = response(b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\n\r\n')
    try:
        assert _base.read_body(result, 2, _base.time.monotonic() + 1) == b'ok'
    finally:
        result.close()
        reader.close()
    reader, result = response(b'HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nok')
    try:
        with pytest.raises(http.client.IncompleteRead):
            _base.read_body(result, 4, _base.time.monotonic() + 1)
    finally:
        result.close()
        reader.close()


@pytest.mark.parametrize('kind', ['local', 'muse', 'status'])
def test_http_entrypoints_keep_body_limits(monkeypatch, kind):
    import io
    from quotacanvas.providers import muse

    class Response(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.close()

    if kind == 'local':
        monkeypatch.setattr(local, 'MAX_METRICS_BYTES', 4)
        monkeypatch.setattr(_base, '_open', lambda *args: Response(b'xxxxx'))
        with pytest.raises(local.MetricsError):
            local._http_get_text('http://example.test', {}, 1)
    elif kind == 'muse':
        monkeypatch.setattr(muse, 'READ_LIMIT', 4)
        monkeypatch.setattr(muse, '_open', lambda *args: Response(b'xxxxx'))
        with pytest.raises(ValueError):
            muse._get_text('https://example.test', {})
    else:
        monkeypatch.setattr(service_status, 'MAX_BODY', 4)
        monkeypatch.setattr(service_status, '_open', lambda *args: Response(b'xxxxx'))
        with pytest.raises(ValueError):
            service_status._get_json('https://example.test')


def test_read_timeout_during_redirect_discard_is_not_retryable():
    import socket
    class Response:
        def read(self, size):
            raise socket.timeout("dummy timeout")
    with pytest.raises(_base._ReadTimeout) as raised:
        _base.read_body(Response(), 4, _base.time.monotonic() + 1)
    assert not _base._is_retryable(raised.value)
    assert _base._short_reason(raised.value) == "timeout"


def test_body_limit_error_keeps_existing_display_and_classification():
    error = _base.ResponseTooLarge("response too large")
    assert _base._short_reason(error) == "ValueError"
    assert _base._classify(error) == _base._classify(ValueError())
