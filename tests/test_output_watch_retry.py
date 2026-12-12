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
    retry = cli._SleepWatchRetry(lambda: None, lambda: None)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            retry.check()
    messages = [record.message for record in caplog.records]
    assert len(messages) == 3
    assert messages[1] == t("cli.daemon_failure.watch_recovered")
