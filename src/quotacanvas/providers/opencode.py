"""OpenCode Go: API キーで 5 時間・週間・月間の利用枠を取得する。

キーの探索順: キーチェーン quota-canvas/opencode → 環境変数 OPENCODE_API_KEY
→ opencode CLI の ~/.local/share/opencode/auth.json の "opencode-go" エントリの "key"。

無料枠の利用制限の戻る時刻 (epoch 秒) を opencode-run が
~/.claude/run/opencode-free-exhausted に書いていれば、その時刻までのあいだ
"opencode:free" の窓 (使用 100%・リセット = 戻る時刻) を足す。制限が無いときも
使用 0%・リセットなしの窓を出し、routing のワーカーが unknown/missing に
ならないようにする (制限中は stop)。場所は環境変数
QUOTA_CANVAS_OPENCODE_FREE_EXHAUSTED_FILE で差し替えられる。
"""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import keychain
from ..account_scope import note_account_scope
from ..i18n import t
from ..models import ProviderUsage, Window
from . import _free_limit
from ._base import (
    USER_AGENT, CredentialError, Detection, Provider,
    _parse_iso, _window_identity, http_get_json, month_length,
    read_account_key,
)

OPENCODE_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"

# opencode CLI が保存する認証情報。このファイルが無い・壊れている・
# "opencode-go" エントリが無いときは「キー無し」として次の探索へ進む。
OPENCODE_AUTH_PATH = Path.home() / ".local" / "share" / "opencode" / "auth.json"
OPENCODE_AUTH_ENTRY = "opencode-go"

# 無料枠の利用制限の戻る時刻 (epoch 秒の 1 行) を opencode-run が書くファイル。
FREE_LIMIT_FILE = Path.home() / ".claude" / "run" / "opencode-free-exhausted"
FREE_LIMIT_ENV = "QUOTA_CANVAS_OPENCODE_FREE_EXHAUSTED_FILE"
FREE_WINDOW_KEY = "free"
# 制限が無いときの窓の長さ。リセット時刻が無いので判定には使われない。
FREE_WINDOW_LENGTH = timedelta(hours=5)

# ----------------------------------------------------------- credentials

def _auth_file() -> Path:
    """opencode CLI の auth.json。テストで差し替えられるよう関数にしている。"""
    return OPENCODE_AUTH_PATH


def _key_from_auth_file() -> Optional[str]:
    """auth.json の "opencode-go" エントリの key。読めなければ None。"""
    try:
        data = json.loads(_auth_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = data.get(OPENCODE_AUTH_ENTRY) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        return None
    key = entry.get("key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    return None


def locate_opencode_key() -> Tuple[str, str]:
    """(API key, 取得元の説明)。どこにも無ければ CredentialError。"""
    keychain_error = None
    try:
        stored = keychain.read_available("opencode")
    except keychain.KeychainError as exc:
        stored, keychain_error = None, exc
    if stored:
        return stored, t("providers.detect.keychain", provider="opencode")
    env = os.environ.get("OPENCODE_API_KEY")
    if env and env.strip():
        return env.strip(), t("providers.detect.env", variable="OPENCODE_API_KEY")
    key = _key_from_auth_file()
    if key:
        return key, t("providers.detect.opencode_auth")
    if keychain_error is not None:
        raise CredentialError(str(keychain_error))
    raise CredentialError(t("providers.api_key_not_set"))


def read_opencode_api_key() -> str:
    """OpenCode Go API key. キーの探索順はモジュール docstring 参照。"""
    return locate_opencode_key()[0]


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """API キーがあるか。通信しない。"""
    try:
        _, source = locate_opencode_key()
    except CredentialError as exc:
        return Detection(False, None, str(exc) or t("providers.api_key_not_set"))
    return Detection(True, t("providers.detect.api_key", name="OpenCode Go", source=source))


# ------------------------------------------------------ free-model limit

def _free_limit_file() -> Path:
    """無料枠の利用制限の戻る時刻のファイル。環境変数で差し替えられる。"""
    return _free_limit.limit_file(FREE_LIMIT_ENV, FREE_LIMIT_FILE)


def free_limit_window(now: datetime) -> Window:
    """opencode:free の窓を現在の期限ファイルから作る。"""
    return _free_limit.limit_window(
        "opencode", FREE_WINDOW_KEY, FREE_WINDOW_LENGTH, now, _free_limit_file,
    )


def with_free_limit(usage: ProviderUsage, now: datetime) -> ProviderUsage:
    """OpenCode の opencode:free を現在の期限ファイルで更新する。"""
    return _free_limit.with_limit_window(
        usage, now, "opencode", FREE_WINDOW_KEY, free_limit_window,
    )


# --------------------------------------------------------------- parser

# 応答の meter 名 → 窓の長さ (秒)。rolling は 5 時間、weekly は 7 日、
# monthly は 30 日として扱う。
_OPENCODE_WINDOWS = (
    ("rolling", 5 * 3600),
    ("weekly", 7 * 86400),
    ("monthly", 30 * 86400),
)


def parse_opencode(data: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[str, List[Window]]:
    """(name, windows) from the OpenCode Go usage response.

    status が "ok" 以外の文字列 (rate_limited など) の meter は使用率 100% と
    みなす。status が無い・null なら percent をそのまま使う。"""
    if not isinstance(data, dict):
        raise ValueError("invalid response")
    payload = data.get("usage")
    if payload is None:
        raise ValueError("no usage meters")
    if not isinstance(payload, dict):
        raise ValueError("invalid usage")
    windows: List[Window] = []
    for meter, seconds in _OPENCODE_WINDOWS:
        item = payload.get(meter)
        if item is None:
            continue  # その meter が無い応答では、その窓を出さない
        if not isinstance(item, dict):
            raise ValueError("invalid meter")
        percent = item.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            raise ValueError("invalid percent")
        value = float(percent)
        if not math.isfinite(value):
            raise ValueError("invalid percent")
        status = item.get("status")
        if isinstance(status, str) and status.strip().lower() != "ok":
            value = 100.0
        value = min(100.0, max(0.0, value))
        key, label, length = _window_identity(seconds)
        resets_at = _parse_iso(item.get("resetsAt"))
        if meter == "monthly" and resets_at is not None:
            length = month_length(resets_at, now)
        windows.append(Window(
            "opencode", key, label, value, resets_at, length,
        ))
    if not windows:
        raise ValueError("no usage meters")
    return "OpenCode Go", windows


# ---------------------------------------------------------------- fetch

def fetch(now: datetime, *, account: Optional[str] = None) -> ProviderUsage:
    key = read_account_key(account) if account else read_opencode_api_key()
    if not account:
        note_account_scope("opencode", key)
    data = http_get_json(OPENCODE_USAGE_URL, {
        "Authorization": "Bearer " + key,
        "User-Agent": USER_AGENT,
    })
    name, windows = parse_opencode(data, now)
    if account is None:
        windows.append(free_limit_window(now))
    return ProviderUsage("opencode", name, windows, None, now)


PROVIDER = Provider(
    id="opencode", name="OpenCode", needs_key=True, detect=detect, fetch=fetch,
    display_name="OpenCode Go",
)
