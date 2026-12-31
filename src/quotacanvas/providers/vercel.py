"""Vercel AI Gateway の token pass 利用枠を API キーで取得する。

GET https://ai-gateway.vercel.sh/v1/credits の token_pass だけを使う。
標準の AI Gateway balance は表示しない。

- 月間: token_pass.granted / remaining / resets_at。使用率は
  100 * (granted - remaining) / granted。Vercel は開始時刻を返さないので
  長さはリセット時刻から暦の 1 か月前まで (28〜31 日) として扱う。
  窓のキーは履歴・設定・routing との互換のため "30d" のまま。
- 短期 (5 時間): token_pass.window があるときだけ。使用率は used / limit。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, List, Optional

from ..i18n import t
from ..models import ProviderUsage, Window
from ._base import (
    USER_AGENT, Detection, Provider, _parse_iso, as_utc, detect_api_key,
    finite_number, http_get_json, locate_api_key, month_length,
    read_account_key,
)

ID = "vercel"
NAME = "Vercel"
KEY_ENV = "AI_GATEWAY_API_KEY"
CREDITS_URL = "https://ai-gateway.vercel.sh/v1/credits"

_MONTH = timedelta(days=30)
_FIVE_HOURS = timedelta(hours=5)


def detect() -> Detection:
    """API キーがあるか。通信しない。"""
    return detect_api_key(ID, NAME, KEY_ENV)


def _amount(value: Any, field: str) -> float:
    """非負の有限数として読む。欠落・壊れた値は 0 にせずエラー。"""
    try:
        number = finite_number(value)
    except (ValueError, OverflowError):
        raise ValueError("invalid Vercel %s" % field) from None
    if number < 0:
        raise ValueError("invalid Vercel %s" % field)
    return number


def _optional_time(value: Any, field: str) -> Optional[datetime]:
    """null/欠落は None、非 null なら ISO として読めない値をエラーにする。"""
    if value is None:
        return None
    parsed = _parse_iso(value)
    if parsed is None:
        raise ValueError("invalid Vercel %s" % field)
    return parsed


def parse_credits(data: Any, now: Optional[datetime] = None) -> List[Window]:
    """token_pass から月間と (あれば) 5 時間の窓を作る。"""
    if not isinstance(data, dict):
        raise ValueError("invalid Vercel credits response")
    token_pass = data.get("token_pass")
    if not isinstance(token_pass, dict):
        raise ValueError("Vercel token pass is not available")

    granted = _amount(token_pass.get("granted"), "granted")
    remaining = _amount(token_pass.get("remaining"), "remaining")
    if granted <= 0:
        raise ValueError("invalid Vercel granted")
    monthly_used = min(100.0, max(0.0, (granted - remaining) / granted * 100.0))
    monthly_reset = _optional_time(token_pass.get("resets_at"), "resets_at")
    if now is not None:
        now = as_utc(now)
    if now is not None and monthly_reset is not None and monthly_reset <= now:
        raise ValueError("Vercel returned an expired monthly allowance")
    monthly_length = (
        month_length(monthly_reset, now) if monthly_reset is not None else _MONTH
    )
    windows = [Window(
        ID, "30d", t("providers.window.monthly"), monthly_used,
        monthly_reset, monthly_length,
    )]

    window = token_pass.get("window")
    if window is not None:
        if not isinstance(window, dict):
            raise ValueError("invalid Vercel token pass window")
        limit = _amount(window.get("limit"), "window limit")
        used = _amount(window.get("used"), "window used")
        if limit <= 0:
            raise ValueError("invalid Vercel window limit")
        # 開始時刻は値としては使わないが、壊れた応答を黙って通さない
        _optional_time(window.get("started_at"), "started_at")
        short_reset = _optional_time(window.get("resets_at"), "window resets_at")
        short_used = min(100.0, max(0.0, used / limit * 100.0))
        windows.append(Window(
            ID, "5h", t("providers.window.five_hours"), short_used,
            short_reset, _FIVE_HOURS,
        ))
    return windows


def fetch(now: datetime, *, account: Optional[str] = None) -> ProviderUsage:
    """token pass の利用枠を取得する。"""
    key = read_account_key(account) if account else locate_api_key(ID, KEY_ENV)[0]
    headers = {
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    data = http_get_json(CREDITS_URL, headers)
    return ProviderUsage(ID, NAME, parse_credits(data, now), None, now)


PROVIDER = Provider(
    id=ID, name=NAME, needs_key=True, detect=detect, fetch=fetch,
    display_name="Vercel AI Gateway",
)
