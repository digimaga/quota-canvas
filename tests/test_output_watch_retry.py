import logging

import pytest
from PIL import Image

from quotacanvas import cli, macpower
from quotacanvas.i18n import t


def test_daemon_image_save_failure_still_sends(monkeypatch, tmp_path, caplog):
    sent = []
    screen = object()
    monkeypatch.setattr(cli, "_send", lambda img, target: sent.append(target) or True)
    with caplog.at_level(logging.WARNING):
        assert cli._output_daemon(Image.new("RGB", (2, 2)), screen, tmp_path / "missing" / "x.png") is screen
    assert sent == [screen]
    assert "x.png" in caplog.text


def test_single_image_save_failure_is_raised(tmp_path):
    with pytest.raises(OSError):
        cli._output(Image.new("RGB", (2, 2)), None, tmp_path / "missing" / "x.png")


def test_watch_retry_logs_only_transitions(monkeypatch, caplog):
    results = iter([False, False, True, True, False])
    monkeypatch.setattr(macpower, "start_watch", lambda *args: next(results))
    monkeypatch.setattr(cli, "_watch_retry_delay", lambda _: 0)
    retry = cli._SleepWatchRetry(lambda: None, lambda: None)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            retry.check()
    messages = [record.message for record in caplog.records]
    assert len(messages) == 3
    assert messages[1] == t("cli.daemon_failure.watch_recovered")


def test_watch_retry_uses_bounded_exponential_backoff(monkeypatch):
    now = [0.0]
    calls = []
    monkeypatch.setattr(cli.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(macpower, "start_watch", lambda *args: calls.append(now[0]) or False)
    retry = cli._SleepWatchRetry(lambda: None, lambda: None)
    for moment in (0, 1, 9, 10, 11, 29, 30, 69, 70):
        now[0] = moment
        retry.check()
    assert calls == [0, 10, 30, 70]
    assert cli._watch_retry_delay(100) == 1800


def test_daemon_image_save_logs_only_failures_and_recovery(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(cli, "_send", lambda *args: True)
    screen = object()
    output = cli._DaemonOutput()
    path = tmp_path / "missing" / "image.png"
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            assert output.send(Image.new("RGB", (2, 2)), screen, path) is screen
        path.parent.mkdir()
        for _ in range(2):
            assert output.send(Image.new("RGB", (2, 2)), screen, path) is screen
    assert len(caplog.records) == 2
    assert caplog.records[1].message == t("cli.daemon_failure.image_recovered", path=path)
