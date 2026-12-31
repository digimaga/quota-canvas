"""Command Code: API キーで 5 時間・週間・月間 (クレジットのプール) の利用枠を取得する。

キーの探索順: キーチェーン quota-canvas/commandcode → 環境変数 COMMANDCODE_API_KEY
→ 公式 CLI (cmd login) の ~/.commandcode/auth.json の "apiKey"。

取得は公式 CLI の /usage と同じ非公開 API (パスに alpha が付く。変わりうる):
  GET https://api.commandcode.ai/alpha/whoami?limits=1            (org.id。個人は null)
  GET https://api.commandcode.ai/alpha/billing/credits[?orgId=]   (残クレジットと窓の上限)
  GET https://api.commandcode.ai/alpha/billing/subscriptions[?orgId=]  (プランと更新日)
credits の windowLimits.fiveHour / weekly は {used, cap, resetAt} (金額のクレジット)。
resetAt は窓がまだ開いていない (最初のリクエストで開く) ときは 0。
月間は独立した上限ではなく、プランの月間クレジットを課金サイクルで使い切るプールで、
使用率 = (プール - 残り) / プール。プールはプランの月間クレジットと追加分から決める。
プランの月間クレジットは「クレジット」単位で、公式ページの「$100」(GOAT の DeepSeek V4.1
Flash・GLM-5.3 Flash・Ling 3.1 Flash) とは単位が違う: モデルごとの単価で換算した
「使える金額」で、GOAT の 70 クレジットがこの 3 モデルでは約 $100 分になる (5 時間の上限
14 クレジット = 最大 $20、週間 35 = 最大 $50 も同じ換算)。使用率はクレジットの割合なので
換算に関係なく正しい。
whoami と subscriptions は補助なので、失敗しても窓の取得は続ける (月間の窓だけ出ない)。
ただし subscriptions の一時的な失敗で、まだ終わっていない同じ請求期間のプラン
(月間枠) まで消さないよう、最後に取得できた購読をプロセス内に保持して補う
(認証切れでは補わない。詳細は _remember_subscription / _fallback_subscription)。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import math
import os
import threading
import urllib.error
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import keychain
from ..account_scope import note_account_scope
from ..i18n import t
from ..models import Balance, ProviderUsage, Window
from ._base import (
    TIMEOUT, USER_AGENT, CredentialError, Detection, Provider,
    _from_epoch, _from_epoch_millis, _parse_iso, _window_identity,
    as_utc, finite_number, http_get_json, month_length,
    read_account_key,
)

COMMANDCODE_API_URL = "https://api.commandcode.ai"
WHOAMI_PATH = "/alpha/whoami"
CREDITS_PATH = "/alpha/billing/credits"
SUBSCRIPTIONS_PATH = "/alpha/billing/subscriptions"

# 公式 CLI (cmd login) が保存する認証情報。無い・壊れている・apiKey が無いときは
# 「キー無し」として次の探索へ進む。
COMMANDCODE_AUTH_PATH = Path.home() / ".commandcode" / "auth.json"

# プラン ID → 月間クレジット (USD)。公式 CLI の表に合わせる。接頭辞が長い順に
# 照合する ("individual-pro-v1" は "individual-pro" より先)。未知のプランは
# 月間の窓を出さない。
_PLAN_CREDITS = {
    "individual-go": 10,
    "individual-go-v1": 10,
    "individual-goat": 70,
    "individual-pro": 30,
    "individual-pro-v1": 80,
    "individual-provider": 15,
    "individual-max": 150,
    "individual-ultra": 300,
    "teams-pro": 40,
}
_PLAN_NAMES = {
    "individual-go": "Go",
    "individual-go-v1": "Go",
    "individual-goat": "GOAT",
    "individual-pro": "Pro",
    "individual-pro-v1": "Pro",
    "individual-provider": "Provider",
    "individual-max": "Max",
    "individual-ultra": "Ultra",
    "teams-pro": "Teams Pro",
}
_PLAN_PREFIXES = sorted(_PLAN_CREDITS, key=len, reverse=True)

_FIVE_HOURS = 5 * 3600
_WEEK = 7 * 86400
_MONTH = 30 * 86400

log = logging.getLogger("quotacanvas.commandcode")

# 最後に取得できた購読 (subscriptions) の "data"。subscriptions の一時的な失敗で
# 月間枠が消えないよう、同じ API キー・org・まだ終わっていない同じ請求期間の範囲で
# だけ補う。プロセス内だけに持ち、ファイルには保存しない。
_last_subscriptions: Dict[Optional[str], Dict[str, Any]] = {}
_subscription_lock = threading.Lock()

# ----------------------------------------------------------- credentials

def _auth_file() -> Path:
    """cmd の auth.json。テストで差し替えられるよう関数にしている。"""
    return COMMANDCODE_AUTH_PATH


def _key_from_auth_file() -> Optional[str]:
    """auth.json の apiKey。読めなければ None。"""
    try:
        data = json.loads(_auth_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    key = data.get("apiKey") if isinstance(data, dict) else None
    if isinstance(key, str) and key.strip():
        return key.strip()
    return None


def locate_commandcode_key() -> Tuple[str, str]:
    """(API key, 取得元の説明)。どこにも無ければ CredentialError。"""
    keychain_error = None
    try:
        stored = keychain.read_available("commandcode")
    except keychain.KeychainError as exc:
        stored, keychain_error = None, exc
    if stored:
        return stored, t("providers.detect.keychain", provider="commandcode")
    env = os.environ.get("COMMANDCODE_API_KEY")
    if env and env.strip():
        return env.strip(), t("providers.detect.env", variable="COMMANDCODE_API_KEY")
    key = _key_from_auth_file()
    if key:
        return key, t("providers.detect.commandcode_auth")
    if keychain_error is not None:
        raise CredentialError(str(keychain_error))
    raise CredentialError(t("providers.commandcode_login_required"))


def read_commandcode_api_key() -> str:
    return locate_commandcode_key()[0]


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """API キーがあるか。通信しない。"""
    try:
        _, source = locate_commandcode_key()
    except CredentialError as exc:
        return Detection(False, None, str(exc) or t("providers.commandcode_login_required"))
    return Detection(True, t("providers.detect.api_key", name="Command Code", source=source))


# --------------------------------------------------------------- parser

def _reset_at(value: Any) -> Optional[datetime]:
    """resetAt (0 = 窓がまだ開いていない) → 時刻。10^11 以上はミリ秒、未満は秒。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return _from_epoch_millis(value) if value >= 1e11 else _from_epoch(value)


def _plan_prefix(plan_id: Any) -> Optional[str]:
    if not isinstance(plan_id, str):
        return None
    normalized = plan_id.strip().lower().replace("_", "-")
    for prefix in _PLAN_PREFIXES:
        if normalized.startswith(prefix):
            return prefix
    return None


def _credit(value: Any) -> float:
    """残クレジット。無い・数値化できない・負のときは 0。"""
    try:
        return max(0.0, finite_number(value))
    except ValueError:
        return 0.0


def _window_from_limit(item: Any, seconds: int) -> Optional[Window]:
    """windowLimits の fiveHour / weekly 1 つ → 窓。使えない値なら None。"""
    if not isinstance(item, dict):
        return None
    try:
        used = finite_number(item.get("used"))
        cap = finite_number(item.get("cap"))
    except ValueError:
        return None
    if cap <= 0:
        return None
    value = min(100.0, max(0.0, used / cap * 100.0))
    if item.get("exceeded") is True:
        value = 100.0
    key, label, length = _window_identity(seconds)
    return Window("commandcode", key, label, value,
                  _reset_at(item.get("resetAt")), length)


def parse_commandcode(
    credits_data: Any, subscription_data: Any = None,
    now: Optional[datetime] = None,
) -> Tuple[str, List[Window], List[Balance]]:
    """(name, windows, balances) from the credits + subscription responses.

    5 時間・週間の窓は credits.windowLimits (limited が false の従量課金だけの
    アカウントや、壊れた窓は出さない)。月間の窓は、有効な購読 (status が active)
    の既知のプランがあるときだけ、(プール - 残り) / プール で出し、リセットは
    購読の currentPeriodEnd。プール = max(プランの月間クレジット, 月間残り)
    + 追加購入分 + 無料分。追加購入分と無料分の残りは USD の残高として出す。
    月間残りが欠落・非数値のときは月間の窓を出さない (使い切りと区別できない)。
    窓が 1 つも無いときだけ ValueError。"""
    if not isinstance(credits_data, dict):
        raise ValueError("invalid response")
    if now is not None:
        now = as_utc(now)
    credits = credits_data.get("credits")
    if credits is not None and not isinstance(credits, dict):
        raise ValueError("invalid credits")
    credits = credits or {}

    windows: List[Window] = []
    limits = credits_data.get("windowLimits")
    if isinstance(limits, dict) and limits.get("limited") is not False:
        for field, seconds in (("fiveHour", _FIVE_HOURS), ("weekly", _WEEK)):
            window = _window_from_limit(limits.get(field), seconds)
            if window is not None:
                windows.append(window)

    sub = subscription_data.get("data") if isinstance(subscription_data, dict) else None
    sub = sub if isinstance(sub, dict) else {}
    prefix = _plan_prefix(sub.get("planId"))
    name = "Command Code"
    if prefix is not None:
        name = "Command Code " + _PLAN_NAMES[prefix]

    try:  # 月間残りが無い・数値でないときは、使い切りと区別できないので月間の窓を出さない
        monthly = max(0.0, finite_number(credits.get("monthlyCredits")))
    except ValueError:
        monthly = None
    purchased = _credit(credits.get("purchasedCredits"))
    free = _credit(credits.get("freeCredits"))
    if prefix is not None and sub.get("status") == "active" and monthly is not None:
        pool = max(float(_PLAN_CREDITS[prefix]), monthly) + purchased + free
        remaining = monthly + purchased + free
        if pool > 0:
            value = min(100.0, max(0.0, (pool - remaining) / pool * 100.0))
            key, label, length = _window_identity(_MONTH)
            resets_at = _parse_iso(sub.get("currentPeriodEnd"))
            if resets_at is not None:
                period_start = _parse_iso(sub.get("currentPeriodStart"))
                period = (resets_at - period_start
                          if period_start is not None else None)
                if period is not None and (timedelta(days=28) <= period
                                           <= timedelta(days=32)):
                    length = period
                else:
                    length = month_length(resets_at, now)
            windows.append(Window(
                "commandcode", key, label, value, resets_at, length))
    if not windows:
        raise ValueError("no usage windows")

    balances: List[Balance] = []
    extra = purchased + free
    if extra > 0:
        balances.append(Balance("USD", extra))
    return name, windows, balances


# ---------------------------------------------------------------- fetch

def _get(path: str, key: str, org_id: Optional[str], timeout: float) -> Any:
    url = COMMANDCODE_API_URL + path
    if org_id:
        url += "?" + urllib.parse.urlencode({"orgId": org_id})
    return http_get_json(url, {
        "Authorization": "Bearer " + key,
        "Accept": "application/json",
        "User-Agent": USER_AGENT,  # Python-urllib の既定 UA は Cloudflare に 403 される
    }, timeout=timeout)


def _org_id(data: Any) -> Optional[str]:
    org = data.get("org") if isinstance(data, dict) else None
    org_id = org.get("id") if isinstance(org, dict) else None
    if isinstance(org_id, str) and org_id.strip():
        return org_id.strip()
    return None


def _optional(path: str, key: str, org_id: Optional[str]) -> Any:
    """補助の取得。認証切れ (401/403) 以外の失敗は None (その分の情報を出さない)。"""
    try:
        return _get(path, key, org_id, TIMEOUT / 2)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise
        return None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
        return None


# ------------------------------------------------ subscription fallback

def _subscription_identity(key: str, org_id: Optional[str]) -> str:
    """キャッシュの持ち主 (API キーと org) を表す文字列。キー自体は保存しない。"""
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return digest + "|" + (org_id or "")


def _subscription_state(subscription: Any) -> str:
    """subscriptions の応答を ok / none / transient に分ける。

    ok: data が中身のある辞書 (プラン・請求期間が読める)
    none: data が空 (「購読が無い」という正常な答え)
    transient: 応答が無い・形が壊れている・success が false (前回値で補ってよい)
    """
    if not isinstance(subscription, dict):
        return "transient"
    data = subscription.get("data")
    if isinstance(data, dict) and data:
        return "ok"
    if data is None or data == {}:
        return "none" if subscription.get("success") is not False else "transient"
    return "transient"


def _remember_subscription(subscription: Any, key: str, org_id: Optional[str],
                           account: Optional[str]) -> None:
    """取得できた購読を次の一時的な失敗のためにプロセス内へ控える。"""
    data = subscription.get("data") if isinstance(subscription, dict) else None
    if not isinstance(data, dict) or not data:
        return
    entry = {
        "identity": _subscription_identity(key, org_id),
        "data": data,
        "period_start": _parse_iso(data.get("currentPeriodStart")),
        "period_end": _parse_iso(data.get("currentPeriodEnd")),
    }
    with _subscription_lock:
        _last_subscriptions[account] = entry


def _clear_subscription(account: Optional[str] = None) -> None:
    with _subscription_lock:
        _last_subscriptions.pop(account, None)


def _fallback_subscription(
    now: datetime, key: str, org_id: Optional[str], account: Optional[str],
) -> Optional[Dict[str, Any]]:
    """前回の購読。同じ API キー・org で、まだ終わっていない同じ請求期間のときだけ。

    請求期間の終わりが読めない・過ぎているときは使わない (次の期間の情報は
    持っていないし、過去の reset 時刻を未来のリセットとして見せない)。
    請求期間の始まりが未来のとき (時計ずれ・壊れた値) も使わない。
    """
    now = as_utc(now)
    with _subscription_lock:
        cached = _last_subscriptions.get(account)
    if not cached:
        return None
    if cached.get("identity") != _subscription_identity(key, org_id):
        return None  # 別のアカウント・org の前回値を混ぜない
    end = cached.get("period_end")
    if end is None or end <= now:
        return None
    start = cached.get("period_start")
    if start is not None and start > now:
        return None
    log.info("Command Code: subscriptions の取得に失敗したため、同じ請求期間の前回の購読を使う")
    return {"success": True, "data": cached["data"]}


def fetch(now: datetime, *, account: Optional[str] = None) -> ProviderUsage:
    key = read_account_key(account) if account else read_commandcode_api_key()
    if not account:
        note_account_scope("commandcode", key)
    try:
        org_id = _org_id(_optional(WHOAMI_PATH + "?limits=1", key, None))
        credits = _get(CREDITS_PATH, key, org_id, TIMEOUT)
        subscription = _optional(SUBSCRIPTIONS_PATH, key, org_id)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            # 認証切れ: 前回の購読も使わない (別のログインや古いプランを出さない)
            _clear_subscription(account)
            raise CredentialError(t("providers.commandcode_login_expired")) from None
        raise
    state = "transient" if subscription is None else _subscription_state(subscription)
    if state == "ok":
        _remember_subscription(subscription, key, org_id, account)
    elif state == "none":
        _clear_subscription(account)  # 解約など: 古い月間枠を出し続けない
    else:
        # 一時的な失敗 (取得できなかった・success が false) だけ前回の購読で補う
        subscription = _fallback_subscription(now, key, org_id, account)
    name, windows, balances = parse_commandcode(credits, subscription, now)
    return ProviderUsage("commandcode", name, windows, None, now, balances=balances)


PROVIDER = Provider(
    id="commandcode", name="Command Code", needs_key=True, detect=detect,
    fetch=fetch,
)
