"""無料枠の期限ファイルを扱う各プロバイダーの共通契約。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Callable

import pytest
import test_devin
import test_opencode

from quotacanvas.models import ProviderUsage, Window
from quotacanvas.providers import devin, opencode


@dataclass(frozen=True)
class FreeLimitCase:
    provider: ModuleType
    provider_id: str
    display_name: str
    now: datetime
    reset_at: datetime
    write_file: Callable[[pytest.MonkeyPatch, Path, str], Path]

    @property
    def epoch_text(self) -> str:
        return str(int(self.reset_at.timestamp()))


@pytest.fixture(params=[
    pytest.param(FreeLimitCase(
        opencode, "opencode", "OpenCode Go", test_opencode.NOW,
        test_opencode.FREE_RESET, test_opencode._free_file,
    ), id="opencode"),
    pytest.param(FreeLimitCase(
        devin, "devin", "Devin", test_devin.FREE_NOW,
        test_devin.FREE_RESET, test_devin._free_file,
    ), id="devin"),
])
def free_limit(request):
    return request.param


def test_free_limit_window_while_limited(free_limit, monkeypatch, tmp_path):
    free_limit.write_file(monkeypatch, tmp_path, free_limit.epoch_text + "\n")
    window = free_limit.provider.free_limit_window(free_limit.now)
    assert window.id == f"{free_limit.provider_id}:free"
    assert window.used_percent == 100.0
    assert window.resets_at == free_limit.reset_at
    assert window.length == free_limit.reset_at - free_limit.now


@pytest.mark.parametrize("text", ["", "abc", "-5", "1794549690x", "²", "9" * 5000])
def test_free_limit_window_broken_file_is_zero(free_limit, monkeypatch, tmp_path, text):
    free_limit.write_file(monkeypatch, tmp_path, text)
    window = free_limit.provider.free_limit_window(free_limit.now)
    assert window.id == f"{free_limit.provider_id}:free"
    assert window.used_percent == 0.0
    assert window.resets_at is None
    assert window.length == free_limit.provider.FREE_WINDOW_LENGTH


def test_free_limit_window_reset_exactly_now_is_zero(free_limit, monkeypatch, tmp_path):
    free_limit.write_file(monkeypatch, tmp_path, free_limit.epoch_text)
    window = free_limit.provider.free_limit_window(free_limit.reset_at)
    assert window.used_percent == 0.0 and window.resets_at is None
    window = free_limit.provider.free_limit_window(free_limit.reset_at - timedelta(seconds=1))
    assert window.used_percent == 100.0 and window.resets_at == free_limit.reset_at


def test_free_limit_window_missing_file_or_past_is_zero(free_limit, monkeypatch, tmp_path):
    monkeypatch.setenv(free_limit.provider.FREE_LIMIT_ENV, str(tmp_path / "none"))
    window = free_limit.provider.free_limit_window(free_limit.now)
    assert window.used_percent == 0.0 and window.resets_at is None
    free_limit.write_file(monkeypatch, tmp_path, free_limit.epoch_text)
    window = free_limit.provider.free_limit_window(free_limit.reset_at + timedelta(seconds=1))
    assert window.used_percent == 0.0 and window.resets_at is None


def test_with_free_limit_leaves_error_card_alone(free_limit, monkeypatch, tmp_path):
    free_limit.write_file(monkeypatch, tmp_path, free_limit.epoch_text)
    err = ProviderUsage(free_limit.provider_id, free_limit.display_name, [],
                        "HTTP 500", free_limit.now)
    assert free_limit.provider.with_free_limit(err, free_limit.now) is err
    other = ProviderUsage("glm", "GLM", [], None, free_limit.now)
    assert free_limit.provider.with_free_limit(other, free_limit.now) is other
    other.windows.append(Window("glm", "5h", "5h", 10.0, None, timedelta(hours=5)))
    assert free_limit.provider.with_free_limit(other, free_limit.now) is other
