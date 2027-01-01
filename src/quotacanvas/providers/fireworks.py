"""Fireworks AI の Nexus Plan 利用枠を API キーで取得する。

Nexus の使用量画面と同じ読み取り専用の非公開 API を使う:
  GET https://api.fireworks.ai/v1/accounts?pageSize=2
  GET https://api.fireworks.ai/v1/accounts/<account>/users?pageSize=2
  GET https://api.fireworks.ai/v1/accounts/<account>/users/<user>/nexusPlanUsage

候補が複数・ページが続く・名前の形が不正なときは、勝手に選ばずエラーにする。
発見したアカウント名・ユーザー名はエラー文や公開出力に載せない。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, List, Optional

from ..i18n import t
from ..models import ProviderUsage, Window
from ._base import (
    USER_AGENT, Detection, Provider, _parse_iso, as_utc, detect_api_key,
    finite_number, http_get_json, locate_api_key, read_account_key,
)

ID = "fireworks"
NAME = "Fireworks"
KEY_ENV = "FIREWORKS_API_KEY"
API_ORIGIN = "https://api.fireworks.ai"

_FIVE_HOURS = timedelta(hours=5)
# URI の 1 セグメントとして安全に連結できる文字だけを通す。
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~@+:-]*\Z")


def _valid_segment(value: Any) -> bool:
    return (isinstance(value, str) and value not in (".", "..")
            and _SEGMENT.fullmatch(value) is not None)


def _single_name(data: Any, field: str) -> str:
    """ページングの無い単一候補の name を返す。複数候補・追加ページはエラー。"""
    if not isinstance(data, dict):
        raise ValueError("invalid Fireworks %s response" % field)
    for key in ("nextPageToken", "next_page_token"):
        token = data.get(key)
        if token not in (None, ""):
            raise ValueError("Fireworks %s response has more pages" % field)
    items = data.get(field)
    if not isinstance(items, list) or len(items) != 1:
        raise ValueError("expected exactly one Fireworks %s candidate" % field)
    item = items[0]
    if not isinstance(item, dict):
        raise ValueError("invalid Fireworks %s item" % field)
    name = item.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("invalid Fireworks %s name" % field)
    return name


def parse_accounts(data: Any) -> str:
    """accounts 応答から唯一のアカウント ID を取り出す。"""
    name = _single_name(data, "accounts")
    prefix = "accounts/"
    if not name.startswith(prefix):
        raise ValueError("invalid Fireworks account name")
    account_id = name[len(prefix):]
    if not _valid_segment(account_id):
        raise ValueError("invalid Fireworks account name")
    return account_id


def parse_users(data: Any, account_id: str) -> str:
    """users 応答から、同じアカウントに属する唯一のユーザー ID を取り出す。"""
    if not _valid_segment(account_id):
        raise ValueError("invalid Fireworks account name")
    name = _single_name(data, "users")
    prefix = "accounts/%s/users/" % account_id
    if not name.startswith(prefix):
        raise ValueError("invalid Fireworks user name")
    user_id = name[len(prefix):]
    if not _valid_segment(user_id):
        raise ValueError("invalid Fireworks user name")
    return user_id


def _percent(entry: Any, field: str) -> float:
    if not isinstance(entry, dict):
        raise ValueError("invalid Fireworks %s usage" % field)
    try:
        value = finite_number(entry.get("usedPercent"))
    except (ValueError, OverflowError):
        raise ValueError("invalid Fireworks %s usedPercent" % field) from None
    if value < 0 or value > 100:
        raise ValueError("invalid Fireworks %s usedPercent" % field)
    return value


def _time(value: Any, field: str, *, required: bool) -> Optional[datetime]:
    if value is None:
        if required:
            raise ValueError("invalid Fireworks %s time" % field)
        return None
    parsed = _parse_iso(value)
    if parsed is None:
        raise ValueError("invalid Fireworks %s time" % field)
    return parsed


def parse_plan_usage(data: Any, now: Optional[datetime] = None) -> List[Window]:
    """nexusPlanUsage 応答から月間と 5 時間の窓を作る。"""
    if not isinstance(data, dict):
        raise ValueError("invalid Fireworks Nexus usage response")
    monthly = data.get("monthly")

    monthly_used = _percent(monthly, "monthly")
    start = _time(monthly.get("startTime"), "monthly start", required=True)
    end = _time(monthly.get("endTime"), "monthly end", required=True)
    if end <= start:
        raise ValueError("invalid Fireworks monthly period")
    if now is not None:
        now = as_utc(now)
    if now is not None and end <= now:
        raise ValueError("Fireworks returned an expired monthly allowance")

    if "rollingWindow" not in data:
        raise ValueError("invalid Fireworks rollingWindow usage")
    rolling = data["rollingWindow"]
    if rolling is None:
        rolling_used = 0.0
        rolling_reset = None
    else:
        rolling_used = _percent(rolling, "rollingWindow")
        _time(rolling.get("startTime"), "rollingWindow start", required=False)
        rolling_reset = _time(rolling.get("endTime"), "rollingWindow end", required=False)

    return [
        Window(ID, "30d", t("providers.window.monthly"),
               monthly_used, end, end - start),
        Window(ID, "5h", t("providers.window.five_hours"),
               rolling_used, rolling_reset, _FIVE_HOURS),
    ]


def detect() -> Detection:
    """API キーがあるか。通信しない。"""
    return detect_api_key(ID, NAME, KEY_ENV)


def _headers(key: str) -> dict:
    return {
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }


def fetch(now: datetime, *, account: Optional[str] = None) -> ProviderUsage:
    """Fireworks Nexus の利用枠を取得する。"""
    key = read_account_key(account) if account else locate_api_key(ID, KEY_ENV)[0]
    headers = _headers(key)
    accounts = http_get_json(API_ORIGIN + "/v1/accounts?pageSize=2", headers)
    account_id = parse_accounts(accounts)
    users = http_get_json(
        API_ORIGIN + "/v1/accounts/" + account_id + "/users?pageSize=2",
        headers,
    )
    user_id = parse_users(users, account_id)
    usage = http_get_json(
        API_ORIGIN + "/v1/accounts/" + account_id + "/users/" + user_id +
        "/nexusPlanUsage",
        headers,
    )
    return ProviderUsage(ID, NAME, parse_plan_usage(usage, now), None, now)


PROVIDER = Provider(
    id=ID, name=NAME, needs_key=True, detect=detect, fetch=fetch,
    display_name="Fireworks Nexus",
)
