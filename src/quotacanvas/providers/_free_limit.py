"""CLI ラッパーが期限ファイルで通知する無料枠の利用制限。"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from ..i18n import t
from ..models import ProviderUsage, Window
from ._base import _from_epoch


def limit_file(env: str, default: Path) -> Path:
    override = os.environ.get(env)
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return default


def limit_window(
    provider: str, key: str, idle_length: timedelta, now: datetime,
    limit_path: Callable[[], Path],
) -> Window:
    """未来の期限があれば使用 100%、期限を読めないか満了済みなら使用 0%。"""
    try:
        raw = limit_path().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raw = ""
    reset_at = None
    if raw.isdigit():
        # isdigit は "²" のような非 ASCII 数字や 4300 桁超の値も真にする。
        try:
            reset_at = _from_epoch(int(raw))
        except ValueError:
            pass
    if reset_at is not None and reset_at > now:
        length = max(reset_at - now, timedelta(minutes=1))
        return Window(provider, key, t("providers.window.free_limit"), 100.0, reset_at, length)
    return Window(provider, key, t("providers.window.free_limit"), 0.0, None, idle_length)


def with_limit_window(
    usage: ProviderUsage, now: datetime, provider: str, key: str,
    make_window: Callable[[datetime], Window],
) -> ProviderUsage:
    """該当 provider の窓だけを更新し、窓の無いエラーカードはそのまま返す。"""
    if usage.provider != provider or not usage.windows:
        return usage
    windows = [w for w in usage.windows if w.key != key]
    windows.append(make_window(now))
    if windows == list(usage.windows):
        return usage
    return replace(usage, windows=windows)
