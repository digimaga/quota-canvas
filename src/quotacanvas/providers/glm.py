"""GLM (Z.ai): API キーで利用枠を取得する。

キーの探索順: キーチェーン quota-canvas/glm → 環境変数 ZAI_API_KEY

リセット権 (Z.ai の Reset Card: 5 時間枠 / 週間枠を即座に満タンへ戻す権利) も
同じキーで一覧だけ読む。使う (消費する) 要求は一切送らない。
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from .. import keychain
from ..account_scope import note_account_scope
from ..i18n import t
from ..models import Balance, ProviderUsage, ResetCredit, Window
from ._base import (
    USER_AGENT, CredentialError, Detection, Provider,
    _from_epoch_millis, _short_reason, _window_identity, http_get_json,
    read_account_key,
)

GLM_USAGE_URL = "https://api.z.ai/api/monitor/usage/quota/limit"
# z.ai の Coding Plan 使用量画面 (Reset Quota) が読む一覧。個人プランは PERSONAL。
GLM_RESET_CREDITS_URL = ("https://api.z.ai/api/biz/customer-package-reset/list"
                         "?targetType=PERSONAL")
RESET_CREDITS_TTL = timedelta(minutes=15)
# 応答の日時 ("2026-12-22 23:59:59") はタイムゾーン無しの中国標準時 (UTC+8)。
# 使用量 API の nextResetTime (epoch) と lastFiveHourResetTime の突き合わせで確認。
_GLM_TZ = timezone(timedelta(hours=8))

log = logging.getLogger("quotacanvas.glm")

# ----------------------------------------------------------- credentials

def locate_glm_key() -> Tuple[str, str]:
    """(API key, 取得元の説明)。どこにも無ければ CredentialError。"""
    keychain_error = None
    try:
        stored = keychain.read_available("glm")
    except keychain.KeychainError as exc:
        stored, keychain_error = None, exc
    if stored:
        return stored, t("providers.detect.glm_keychain")
    env = os.environ.get("ZAI_API_KEY")
    if env and env.strip():
        return env.strip(), t("providers.detect.glm_env")
    if keychain_error is not None:
        raise CredentialError(str(keychain_error))
    raise CredentialError(t("providers.api_key_not_set"))


def read_glm_api_key() -> str:
    """Z.ai API key. キーの探索順はモジュール docstring 参照。"""
    return locate_glm_key()[0]


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """API キーがあるか。通信しない。"""
    try:
        _, source = locate_glm_key()
    except CredentialError as exc:
        return Detection(False, None, str(exc) or t("providers.api_key_not_set"))
    return Detection(True, t("providers.detect.glm", source=source))


# --------------------------------------------------------------- parser

# 応答の unit: 1=日, 3=時間, 5=30日 (この API の従来の対応)。CodexBar の zai.js は
# 6=週も扱うため、そちらも読む (9 は未知のまま捨てる)。
_GLM_UNIT_SECONDS = {3: 3600, 1: 86400, 5: 30 * 86400, 6: 7 * 86400}
# MCP (TIME_LIMIT) の月次マーカー: unit 5 (= 30 日) を number 1 で使う。
_GLM_MCP_MARKER = (5, 1)
_GLM_MCP_SECONDS = 30 * 86400
# Coding Plan の窓になる limit の種類 (zai.js の tokenLimits と同じ)。
_GLM_PLAN_KINDS = ("TOKENS_LIMIT", "CREDIT_LIMIT")


def _glm_number(value: Any) -> Optional[float]:
    """応答の個数 (usage / remaining / currentValue) を有限の float にする。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _glm_int(value: Any) -> Optional[int]:
    """応答の整数 (unit / number) を int にする。bool と端数は受けない。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _glm_percentage_field(value: Any) -> Optional[float]:
    """percentage を float にする。None か読めない値は None (捨てる)。

    数値として読めるのに非有限 (nan / inf / 1e999) のときは、応答が壊れている
    ので ValueError にして取得全体を失敗させる (このモジュールの従来の扱い)。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None      # 数値でない文字列: 不確かなので窓ごと捨てる
    elif isinstance(value, (int, float)):
        number = float(value)
    else:
        return None
    if not math.isfinite(number):
        raise ValueError("invalid numeric value")
    return number


def _glm_percent(limit: Dict[str, Any]) -> Optional[float]:
    """limit 1 件の使用率 (0-100)。読めなければ None。

    percentage が使える値ならそれを土台にし、usage > 0 で currentValue / remaining が
    あるときは個数のほうを優先する (CodexBar の zai.js と同じ)。数から出せない
    percentage も、値が無い (None) なら個数だけで決める。どちらも無ければ None。
    不確かな値を 0% と偽らないため、ここで None を返した limit は窓ごと捨てる。
    """
    percentage = _glm_percentage_field(limit.get("percentage"))
    usage = _glm_number(limit.get("usage"))
    if usage is not None and usage <= 0:
        usage = None
    current = _glm_number(limit.get("currentValue"))
    remaining = _glm_number(limit.get("remaining"))
    if usage is not None:
        if remaining is not None:
            # 使った数 = 上限 - 残り。currentValue があれば「実際に使った数」を優先
            # (Z.ai の画面の数字と揃う)。
            used = usage - remaining if current is None else max(usage - remaining, current)
        elif current is not None:
            used = current
        else:
            used = None
        if used is not None:
            return max(0.0, min(100.0, used / usage * 100.0))
    if percentage is None:
        return None
    return max(0.0, min(100.0, percentage))


def _glm_window(limit: Dict[str, Any], kind: str, now: datetime) -> Optional[Window]:
    """TOKENS_LIMIT / CREDIT_LIMIT / TIME_LIMIT の 1 件を Window にする。

    長さが引けない (unit が未知など) か使用率が読めない limit は None。
    TIME_LIMIT (MCP) は key の接頭辞と label を MCP と分けて、既存の窓と
    混ざらないようにする。
    """
    count = _glm_int(limit.get("number"))
    if count is None or count <= 0:
        return None
    if kind == "TIME_LIMIT" and (limit.get("unit"), count) == _GLM_MCP_MARKER:
        seconds = _GLM_MCP_SECONDS
    else:
        unit_seconds = _GLM_UNIT_SECONDS.get(limit.get("unit"))
        if unit_seconds is None:
            return None
        seconds = unit_seconds * count
    used = _glm_percent(limit)
    if used is None:
        return None
    key, label, length = _window_identity(seconds)
    if kind == "TIME_LIMIT":
        key, label = "mcp_" + key, "MCP " + label
    raw_reset = limit.get("nextResetTime")
    try:
        reset = _from_epoch_millis(raw_reset) if not isinstance(raw_reset, bool) and float(raw_reset) > 0 else None
    except (TypeError, ValueError, OverflowError):
        reset = None
    if length == timedelta(hours=5) and reset is not None and reset - now > timedelta(hours=5, minutes=1):
        reset = None
    return Window("glm", key, label, used, reset, length)


def _glm_windows(data: Dict[str, Any], kinds: Tuple[str, ...], now: datetime) -> List[Window]:
    """``kinds`` の limit を窓にする (同じ key は使用率の高いほうを残す)。"""
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        return []
    windows: List[Window] = []
    for limit in payload.get("limits") or []:
        if not isinstance(limit, dict) or limit.get("type") not in kinds:
            continue  # 未知の type は読まない
        window = _glm_window(limit, limit["type"], now)
        if window is None:
            continue
        # 同じ長さの窓が複数 (トークン枠とクレジット枠など) 来たら 1 つにまとめる。
        # 使用率は高いほうを残し、枠を実際より余っているように見せない。
        same = next((w for w in windows if w.key == window.key), None)
        if same is None:
            windows.append(window)
        elif window.used_percent > same.used_percent:
            windows[windows.index(same)] = window
    return windows


def parse_glm(data: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[str, List[Window]]:
    """(name, windows) from the Z.ai monitor usage response.

    TOKENS_LIMIT と CREDIT_LIMIT はどちらも Coding Plan の窓として読む
    (CodexBar の zai.js と同じ)。TIME_LIMIT (MCP) はここでは出さず、
    ``parse_glm_mcp`` で別に読む (パネルとペースの窓キーを従来どおりに保つ)。
    使用率を読めない limit は 0% と偽らずに捨てる。
    """
    payload = data.get("data") if isinstance(data, dict) else None
    level = str(payload.get("level") or "").strip().capitalize() \
        if isinstance(payload, dict) else ""
    return ("GLM " + level).strip(), _glm_windows(data, _GLM_PLAN_KINDS, now or datetime.now(timezone.utc))


def parse_glm_mcp(data: Dict[str, Any], now: Optional[datetime] = None) -> Optional[Window]:
    """TIME_LIMIT (MCP の時間ベース利用) 1 件を窓にする。無ければ None。

    zai.js と同じく、複数あるときは最後の 1 件を使う。
    """
    windows = _glm_windows(data, ("TIME_LIMIT",), now or datetime.now(timezone.utc))
    return windows[-1] if windows else None


def _attach_mcp(windows: List[Window], data: Dict[str, Any], now: datetime) -> List[Window]:
    """MCP の窓を、Coding Plan のいちばん長い窓 (メイン窓) の内訳として足す。

    MCP は Coding Plan のトークン枠とは別の上限なので独立した窓にはせず、
    内訳 (part_of) にする。これで窓ピッカー・ルーティング・履歴・メイン窓の
    選び方 (いちばん長い窓) は従来どおりで、GLM のカードにだけ MCP の行が
    増える。Coding Plan の窓が無いときは MCP をそのまま独立した窓にする
    (内訳にする親が無いため)。
    """
    mcp = parse_glm_mcp(data, now)
    if mcp is None:
        return windows
    if not windows:
        return [mcp]
    parent = max(windows, key=lambda w: w.length)
    return windows + [replace(mcp, part_of=parent.key)]


def parse_glm_credit_balance(data: Dict[str, Any]) -> Optional[Balance]:
    """CREDIT_LIMIT の残りクレジット数を残高 1 行にする。無ければ None。

    usage (上限) と remaining (残り) が読めるときだけ作る。数が読めない
    limit は 0 と偽らずに出さない (zai.js の points 残数の扱いと同じ)。
    """
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        return None
    usage = remaining = None
    for limit in payload.get("limits") or []:
        if not isinstance(limit, dict) or limit.get("type") != "CREDIT_LIMIT":
            continue
        total = limit.get("usage")
        left = limit.get("remaining")
        if _glm_number(total) is None or _glm_number(left) is None:
            continue
        usage, remaining = total, left
    if usage is None or remaining is None:
        return None
    # クレジット数は通貨ではない。amount は残りの数そのもの (0 にはしない)、
    # 表示は text で「残り / 上限」にする。
    return Balance("CREDITS", float(remaining), t("providers.balance"),
                   text="%.0f / %.0f" % (remaining, usage))


# -------------------------------------------------------- reset credits

_RESET_KINDS = (("fiveHourResets", "glm_reset_5h"), ("weekResets", "glm_reset_week"))


def _parse_glm_time(value: Any) -> Optional[datetime]:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").replace(tzinfo=_GLM_TZ)
    except (TypeError, ValueError):
        return None


def parse_glm_reset_credits(data: Dict[str, Any], now: datetime) -> List[ResetCredit]:
    """customer-package-reset/list の応答 -> 使えるリセット権 (期限の早い順)。

    available が明示的に False のもの・期限切れ (expireTime <= now) は除く。
    title は種類 (5 時間枠 / 週間枠) を表す。
    """
    payload = data.get("data") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        return []
    credits: List[ResetCredit] = []
    for field_name, title_key in _RESET_KINDS:
        for entry in payload.get(field_name) or []:
            if not isinstance(entry, dict) or entry.get("available") is False:
                continue
            expires_at = _parse_glm_time(entry.get("expireTime"))
            if expires_at is not None and expires_at <= now:
                continue
            credits.append(ResetCredit(t("providers." + title_key), None, expires_at))
    far = datetime.max.replace(tzinfo=timezone.utc)
    credits.sort(key=lambda c: c.expires_at or far)
    return credits


_RESET_CACHE: Dict[str, Any] = {"at": None, "credits": [], "key_id": None}
_ACCOUNT_RESET_CACHES: Dict[str, Dict[str, Any]] = {}


def _unexpired(credits: List[ResetCredit], now: datetime) -> List[ResetCredit]:
    return [c for c in credits if c.expires_at is None or c.expires_at > now]


def fetch_reset_credits(now: datetime, key: str, *, account: Optional[str] = None) -> List[ResetCredit]:
    """リセット権の一覧を GET する (15 分に 1 回まで)。失敗しても例外は出さず、
    同じキーの前回結果 (無ければ空) を返す。キーそのものは保持・ログ出力しない。"""
    key_id = hashlib.sha256(key.encode("utf-8")).hexdigest()
    cache = _RESET_CACHE if account is None else _ACCOUNT_RESET_CACHES.setdefault(
        account, {"at": None, "credits": [], "key_id": None})
    same_key = cache.get("key_id") == key_id
    cached_at = cache["at"]
    if same_key and cached_at is not None and now - cached_at < RESET_CREDITS_TTL:
        return _unexpired(list(cache["credits"]), now)
    try:
        data = http_get_json(GLM_RESET_CREDITS_URL, _headers(key))
        if (not isinstance(data, dict) or data.get("success") is False
                or data.get("code", 200) != 200):
            raise ValueError("code=%s" % (data.get("code") if isinstance(data, dict) else "?"))
        credits = parse_glm_reset_credits(data, now)
    except Exception as exc:  # noqa: BLE001 - 利用量の取得を壊さない
        log.warning("GLM のリセット権一覧を取得できません: %s", _short_reason(exc))
        return _unexpired(list(cache["credits"]), now) if same_key else []
    cache.update(at=now, credits=credits, key_id=key_id)
    return _unexpired(list(credits), now)


# ---------------------------------------------------------------- fetch

def _headers(key: str) -> Dict[str, str]:
    return {
        "Authorization": key,  # Bearer なし
        "Accept-Language": "en-US,en",
        "User-Agent": USER_AGENT,
    }


def fetch(now: datetime, *, account: Optional[str] = None) -> ProviderUsage:
    key = read_account_key(account) if account else read_glm_api_key()
    if not account:
        note_account_scope("glm", key)
    data = http_get_json(GLM_USAGE_URL, _headers(key))
    if (isinstance(data, dict) and
            (data.get("success") is False or data.get("code", 200) != 200)):
        return ProviderUsage("glm", "GLM", [], t("providers.gemini.no_quota"), now)
    name, windows = parse_glm(data, now)
    windows = _attach_mcp(windows, data, now)
    balance = parse_glm_credit_balance(data)
    usage = ProviderUsage("glm", name, windows, None, now,
                          balances=[balance] if balance is not None else [])
    # リセット権は付随情報。失敗しても利用量には影響しない (内部で警告だけ)。
    usage.reset_credits = fetch_reset_credits(now, key, account=account)
    if not usage.windows and not usage.balances and not usage.reset_credits:
        # 窓も残高もリセット権も読めない 200 応答だけを取得失敗にする。
        # CREDIT_LIMIT で残高だけ読める (window は unit 未知などで作れない)
        # 応答や、Reset Card だけ読める応答は成功として残す (codex /
        # openrouter と同じ扱い)。呼び出し側が前回の正常値を空で上書き
        # しないよう、何も無いときだけ error にする。
        usage.error = t("providers.gemini.no_quota")
    return usage


PROVIDER = Provider(
    id="glm", name="GLM", needs_key=True, detect=detect, fetch=fetch,
    display_name="GLM (Z.ai)",
)
