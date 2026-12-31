"""Grok: Grok CLI のログイン (~/.grok/auth.json) で週間の利用枠を取得する。

取得先は Grok CLI の `/usage`（Usage limit タブ）が使っているのと同じ
`cli-chat-proxy.grok.com/v1/billing?format=credits`。非公開の API なので形が変わりうる。

トークンの更新は Grok CLI に任せる (自分ではリフレッシュしない):
- providers.grok.token_refresh = "cli": ログイン切れ (`expires_at` 経過) か
  HTTP 401/403 のとき `grok models` を裏で 1 回実行する。モデルは呼ばない
  (枠を消費しない) のに認証付き API を叩くので、期限切れなら CLI 自身が
  auth.json のトークンを更新してリトライする。`run` のあいだだけ有効で、
  30 分に 1 回まで (ただし exit 0 でも auth.json が進まなかったときは
  5 分後に再試行)。成功したら run ループに反映要求を出して取り直させる。
  fetch はブロックしない。
- "off": CLI は呼ばない。期限切れは「grok を一度起動してください」、401/403 は
  従来どおり HTTP エラー。
- 未設定 (None): run 以外 (once / detect など)。CLI は起動せず "off" と同じ。

billing API の応答を使えないときの代替 (_grok_usage.py):
- 設定ファイルに token_refresh = "cli" と書いてあるときだけ、`grok usage --json`
  (Grok CLI 2.x) を 1 回試す。省略 (既定の "cli") では `grok models` の更新だけを行う。
- 対象: 本文を JSON として読めない・大きすぎる、形が違う、窓を 1 つも作れない、
  HTTP 404 / 410 / 426。401 / 403 / 429 / 5xx / 通信エラーでは使わない。
- 代替でも値を得られなければ、元の失敗 (例外・エラー表示) をそのまま返す。

応答の使い方:
- 使用率 (`creditUsagePercent`) や内訳 (`productUsage[].usagePercent`) が欠けた
  応答は、本当の 0% (proto3 が 0 の項目を省く) と区別する。内訳が使用量を報告
  しているのに本体が欠けているときは、0% の窓を作らず取得失敗にする。
- 応答には onDemandCap / onDemandUsed / prepaidBalance (`{"val": 数値}`) と
  `?format=full` の monthlyLimit / used / history もあるが、単位 (金額か
  クレジットか) を確認できていないので表示には使わない。リセット権に当たる
  項目はこの API には無い。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..platform_support import process
from ..platform_support.process import kill_group as _kill_process_group
from ..i18n import t
from ..models import ProviderUsage, Window
from . import _grok_usage
from ._base import (
    USER_AGENT, CredentialError, Detection, Provider, ResponseTooLarge,
    _parse_iso, _utc_now, _window_identity, finite_number, http_get_json,
)

log = logging.getLogger("quotacanvas.grok")

GROK_USAGE_URL = "https://cli-chat-proxy.grok.com/v1/billing?format=credits"
_FALLBACK_CLIENT_VERSION = "1.0.70"

CLI_REFRESH_TIMEOUT = 120.0        # grok models 1 回の上限 (秒)
CLI_REFRESH_COOLDOWN = 30 * 60.0   # grok を起動してよい最小間隔 (秒)
CLI_RETRY_SOON = 5 * 60.0          # exit 0 でも auth.json が進まなかったときの再試行間隔
CLI_RETRY_SOON_MAX = 3             # 5 分での再試行が続いてよい回数。超えたら 30 分あける

TOKEN_REFRESH_MODES = ("cli", "off")  # providers.grok.token_refresh の値

_INCOMPATIBLE_STATUS = (404, 410, 426)
_UNREADABLE_BODY = (json.JSONDecodeError, UnicodeDecodeError, ResponseTooLarge)
_BAD_SHAPE = (ValueError, TypeError, AttributeError, OverflowError)

# grok 実行ファイルのフォールバック候補 (which("grok") で見つからないとき)。
# LaunchAgent は PATH が最小限なため ~ 配下も明示する。
_GROK_FALLBACKS = process.GROK_PATHS

_refresh_mode: Optional[str] = None        # None = 未設定 (run 以外は触らない)
_usage_opted_in = False                    # token_refresh が設定ファイルに書かれているか
_cooldown_until: Optional[float] = None    # 次に grok を起動してよい monotonic 時刻
_last_not_found: Optional[float] = None    # 最後に「CLI が見つからない」警告を出した時刻
_soon_retries = 0                          # 続けて 5 分再試行にした回数
_refresh_lock = threading.Lock()           # 同時に走る更新スレッドは 1 本まで
_refresh_thread: Optional[threading.Thread] = None
_refresh_started_at: Optional[float] = None  # 更新スレッドの開始時刻 (反映要求の待ちに使う)
_child: Optional[subprocess.Popen] = None    # 起動中の子プロセス (終了時に killpg)


def _grok_home() -> Path:
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")


def _client_version() -> str:
    """Installed CLI version from the ~/.grok/bin/grok -> grok-X.Y.Z symlink."""
    try:
        target = os.readlink(_grok_home() / "bin" / "grok")
    except OSError:
        return _FALLBACK_CLIENT_VERSION
    name = Path(target).name
    return name[len("grok-"):] if name.startswith("grok-") else _FALLBACK_CLIENT_VERSION


# ----------------------------------------------------------- credentials

def _read_entry(now: Optional[datetime] = None) -> Tuple[str, Optional[datetime]]:
    """(access token, expires_at) of the first login entry in ~/.grok/auth.json.

    期限切れでも値はそのまま返す (fetch が CLI 更新の要否を判断するため)。
    ファイルが無い・読めない・有効なエントリが無いときだけ CredentialError。
    """
    path = _grok_home() / "auth.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CredentialError(t("providers.no_credentials")) from None
    except (OSError, json.JSONDecodeError):
        raise CredentialError(t("providers.unreadable")) from None
    entry = next((v for v in data.values() if isinstance(v, dict) and v.get("key")), None) \
        if isinstance(data, dict) else None
    if entry is None:
        raise CredentialError(t("providers.no_credentials"))
    return entry["key"], _parse_iso(entry.get("expires_at"))


def read_grok_credentials(now: Optional[datetime] = None) -> str:
    """Access token of the first login entry in ~/.grok/auth.json."""
    token, expires = _read_entry(now)
    if expires is not None and expires <= (now or _utc_now()):
        # The CLI refreshes the token itself; we only read it.
        raise CredentialError(t("providers.login_expired_run_grok"))
    return token


# ---------------------------------------------- refresh via Grok CLI

def set_token_refresh(mode: str, *, explicit: bool = False) -> None:
    """トークン自動更新の設定を反映する ("cli" = CLI に更新させる / "off" = しない)。

    "off" への切り替えのとき、走っている grok 子プロセスがいれば kill して
    更新スレッドの待ちを解く。explicit は利用者が設定ファイルに値を書いたか。
    `grok usage --json` は explicit な "cli" のときだけ使う。
    """
    global _refresh_mode, _usage_opted_in
    if mode not in TOKEN_REFRESH_MODES:
        raise ValueError("token_refresh は %s のいずれか" % (TOKEN_REFRESH_MODES,))
    _refresh_mode = mode
    _usage_opted_in = explicit
    if mode == "off":
        _kill_running_child()


def _kill_running_child() -> None:
    """起動中 (または前回止められなかった) 子プロセス (grok models / usage) を killpg する。

    終了を確認できたときだけ _child を手放す。確認できないときは残して、
    atexit の次の呼び出しや、次回起動前の _stop_previous_child で再試行する。
    """
    global _child
    _grok_usage.stop_child()
    proc = _child
    if proc is not None and proc.poll() is None and _kill_process_group(proc):
        _child = None


atexit.register(_kill_running_child)  # 終了時にもみ消し (実行中の grok を残さない)


def _stop_previous_child() -> bool:
    """前回の更新で止められなかった子がまだ生きていれば、もう一度止める。

    終了を確認できたら True。生き残っていれば警告を出して False を返すので、
    呼び出し側は新しい子を起動しない (同じ CLI を並走させない)。
    """
    global _child
    proc = _child
    if proc is None:
        return True
    if proc.poll() is not None:
        _child = None
        return True
    if _kill_process_group(proc):
        _child = None
        return True
    log.warning("前回の grok CLI (pid=%s) がまだ終了していない。"
                "並走させないため今回の更新を見送る", proc.pid)
    return False


def _find_grok_cli(search_path: Optional[str] = None) -> Optional[str]:
    """grok 実行ファイルのパス。見つからなければ None。"""
    return process.find_cli("grok", search_path, _GROK_FALLBACKS,
                            which=shutil.which)


def _current_state() -> Tuple[Optional[str], Optional[datetime]]:
    """auth.json の (key, expires_at)。読めなければ (None, None)。"""
    try:
        return _read_entry()
    except CredentialError:
        return (None, None)


def _advanced(before: Tuple[Optional[str], Optional[datetime]],
              after: Tuple[Optional[str], Optional[datetime]]) -> bool:
    """認証情報が更新された (key が変わったか expires_at が進んだ) か。"""
    bkey, bexp = before
    akey, aexp = after
    if not akey:
        return False  # 読めなくなっているのは失敗扱い
    if akey != bkey:
        return True
    if bexp is None:
        return aexp is not None
    return aexp is not None and aexp > bexp


def _refresh_via_cli() -> bool:
    """(ブロッキング本体) `grok models` を起動し、CLI 自身にトークンを更新させる。

    grok models はモデルを呼ばない (枠を消費しない) 代わりに認証付き API を
    叩くので、トークンが期限切れなら CLI が更新してリトライする。成功 = exit 0
    かつ、auth.json を読み直した (key, expires_at) が起動前より進んでいる。
    クールダウンは「起動できたとき」だけ記録する (見つからない・起動失敗は
    記録しない。ただし「見つからない」警告は 30 分に 1 回)。exit 0 でも
    auth.json が進まなかったときだけ 5 分にする (期限切れ後すぐ再試行できるように)。
    """
    global _cooldown_until, _child, _last_not_found, _soon_retries
    now = time.monotonic()
    if not _stop_previous_child():  # 前回止められなかった子と並走させない
        return False
    if _cooldown_until is not None and now < _cooldown_until:
        log.debug("grok CLI でのトークン更新はクールダウン中")
        return False
    env = process.limited_env(grok_home=True)
    grok_cli = _find_grok_cli(env["PATH"])
    if not grok_cli:
        if _last_not_found is None or now - _last_not_found >= CLI_REFRESH_COOLDOWN:
            log.warning("grok CLI が見つからないためトークンを自動更新できない")
            _last_not_found = now
        return False
    if _refresh_mode != "cli":  # 待っているあいだに off / 未設定になった
        return False
    bindir = os.path.dirname(grok_cli)
    if bindir and bindir not in env["PATH"].split(os.pathsep):
        env["PATH"] = env["PATH"] + os.pathsep + bindir  # 見つけたバイナリの仲間も使えるように
    before = _current_state()
    try:
        proc = process.start(subprocess.Popen,
            [grok_cli, "models"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, cwd=tempfile.gettempdir(),
            env=env,
        )
    except OSError:
        log.warning("grok CLI を起動できなかった")  # 起動失敗はクールダウンに入れない
        return False
    _child = proc
    _cooldown_until = now + CLI_REFRESH_COOLDOWN
    try:
        returncode = proc.wait(timeout=CLI_REFRESH_TIMEOUT)
    except subprocess.TimeoutExpired:
        if _kill_process_group(proc):
            _child = None
            log.warning("grok CLI が %s 秒で終わらないため強制終了した", CLI_REFRESH_TIMEOUT)
        else:
            # 終了を確認できない子は _child に残す (atexit / off / 次回起動前の再試行で止める)
            log.warning("grok CLI が %s 秒で終わらない。強制終了を確認できないため追跡を続ける",
                        CLI_REFRESH_TIMEOUT)
        return False
    _child = None
    if returncode != 0:
        log.warning("grok CLI によるトークン更新に失敗した (exit %s)", returncode)
        return False
    if not _advanced(before, _current_state()):
        # exit 0 でも更新されていない: 期限が切れたあとすぐ再試行できるよう 5 分だけ空ける
        # (grok models は枠を使わないが、続くようなら CLI_RETRY_SOON_MAX 回で 30 分に戻す)
        if _soon_retries < CLI_RETRY_SOON_MAX:
            _soon_retries += 1
            _cooldown_until = now + CLI_RETRY_SOON
        log.warning("grok CLI は終了したが auth.json のトークンは更新されなかった")
        return False
    _soon_retries = 0
    log.info("grok CLI を実行してログイン トークンを更新した")
    return True


def _wait_for_refresh_gap(min_gap: float) -> None:
    """run ループの反映要求チェック (REFRESH_MIN_GAP) で捨てられないよう、更新
    スレッドの開始から min_gap + 1 秒経つまで待ってから request_refresh する。
    (time.sleep はテストで差し替え可能なように grok.time 経由で呼ぶ)"""
    started = _refresh_started_at if _refresh_started_at is not None else time.monotonic()
    rest = started + min_gap + 1.0 - time.monotonic()
    if rest > 0:
        time.sleep(rest)


def _refresh_worker() -> None:
    """更新スレッドの本体。fetch をブロックしないよう別スレッドで動く。"""
    if _refresh_mode != "cli":
        return
    try:
        with _grok_usage.CLI_LOCK:
            if not _grok_usage.stop_child():
                return
            ok = _refresh_via_cli()
    except Exception as exc:  # スレッドの外へ出さない。メッセージは型名だけ (秘密を含みうるため)
        log.warning("grok CLI によるトークン更新でエラー (%s)", type(exc).__name__)
        return
    if not ok or _refresh_mode != "cli":  # 子が終わったあとに off になっていたら黙る
        return
    try:
        from .. import refresh as refresh_mod  # 循環 import を避けるため関数内で
        _wait_for_refresh_gap(refresh_mod.REFRESH_MIN_GAP)
        refresh_mod.request_refresh()
        log.info("トークンが更新されたので利用量を取り直させる")
    except OSError as exc:
        log.warning("反映要求ファイルを作成できません (%s)", exc)


def _spawn_refresh_thread() -> bool:
    """トークン更新を daemon スレッドで開始する。既に走っていれば何もしない。"""
    global _refresh_thread, _refresh_started_at
    if _refresh_mode != "cli":
        return False
    with _refresh_lock:
        thread = _refresh_thread
        if thread is not None and thread.is_alive():
            return False  # 同時に 1 本だけ
        _refresh_started_at = time.monotonic()
        thread = threading.Thread(target=_refresh_worker,
                                  name="grok-token-refresh", daemon=True)
        _refresh_thread = thread
        thread.start()
        return True


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """Grok CLI のログイン情報があるか。通信しない。"""
    path = _grok_home() / "auth.json"
    if not path.exists():
        return Detection(False, None, t("providers.no_credentials"))
    try:
        read_grok_credentials()
    except CredentialError as exc:
        return Detection(False, None, str(exc))
    return Detection(True, t("providers.detect.grok"))


# --------------------------------------------------------------- parser

def _split_grok_prefix(product: str) -> str:
    """先頭の "Grok" を外した名前 ("GrokBuild" -> "Build")。外した結果が
    空なら元の名前をそのまま返す。"""
    body = product[len("Grok"):] if product.startswith("Grok") else product
    return body or product


def _product_usage(products: Any) -> List[Tuple[str, float]]:
    """config.productUsage → [(product, usagePercent)]。

    usagePercent が無い・数値でない製品は値を作らずに飛ばす (0% とみなさない。
    proto3 の省略は 0 とも限らないため、不明な内訳を作らない)。
    NaN / inf は壊れた応答として ValueError にする (呼び出し側で fetch 失敗)。
    """
    out: List[Tuple[str, float]] = []
    if not isinstance(products, list):
        return out
    for item in products:
        if not isinstance(item, dict):
            continue
        product = item.get("product")
        usage = item.get("usagePercent")
        if not isinstance(product, str) or not product:
            continue
        if isinstance(usage, bool) or not isinstance(usage, (int, float)):
            continue
        out.append((product, finite_number(usage)))
    return out


def parse_grok(data: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[str, List[Window]]:
    """(name, windows) from the billing?format=credits response.

    config.productUsage があれば各製品 (GrokBuild / GrokTasks / ...) を
    メイン窓の内訳として part_of 付きの Window にする。形が違う・壊れて
    いる応答では内訳を諦めてメイン窓だけ返す。proto3 の JSON は 0 の項目を
    省くため、期間が分かるのに creditUsagePercent が無いときは 0% とみなす
    (リセット直後の正常な 0%)。ただし内訳に使った量 (> 0) があるのに本体の
    使用率が無い応答は、0% ではなく「不明」として窓を出さない (誤って 0% の
    窓を振り分けの材料にしない。fetch 側で取得失敗と同じ扱いになる)。
    """
    config = data.get("config") or {}
    period = config.get("currentPeriod") or {}
    start = _parse_iso(period.get("start") or config.get("billingPeriodStart"))
    end = _parse_iso(period.get("end") or config.get("billingPeriodEnd"))
    products = _product_usage(config.get("productUsage"))
    used = config.get("creditUsagePercent")
    if used is None:
        # リセット直後 (使用率 0%) は creditUsagePercent が来ないので、
        # 期間があれば 0% とみなす。ただし内訳が使った量を報告しているなら、
        # 本体の欠落は「0%」ではなく「読めなかった」とみなす。
        used = None if any(value > 0 for _, value in products) else 0.0
    windows: List[Window] = []
    if used is not None and start and end and end > start:
        used = finite_number(used)
        key, label, length = _window_identity(int((end - start).total_seconds()))
        main = Window("grok", key, label, used, end, length)
        windows.append(main)
        seen = set()            # 正規化後の key (重複は後のものを捨てる)
        budget = used           # 内訳の累計はメイン窓の使用率を超えない
        for product, usage in products:
            if usage <= 0:
                continue  # 0 / 負の値の製品は内訳にしない
            name = _split_grok_prefix(product)
            key = f"{main.key}_{name.lower()}"
            if key in seen:
                continue
            seen.add(key)
            seg = min(usage, budget)  # メイン窓を超える分は切り詰める
            if seg <= 0.0:                  # 切り詰めて 0 になった分は捨てる
                continue
            budget -= seg
            windows.append(Window(
                "grok", key, f"{main.label} {name}",
                seg, main.resets_at, main.length, part_of=main.key))
    return "Grok", windows


# ---------------------------------------------------------------- fetch

def _usage_from_cli(token: str, now: datetime) -> Optional[ProviderUsage]:
    """`grok usage --json` の値。使えなければ None (呼び出し側は元の失敗を返す)。"""
    try:
        window = _grok_usage.read_usage(
            _grok_home(), token, _find_grok_cli,
            lambda: _refresh_mode == "cli" and _usage_opted_in, _stop_previous_child)
    except Exception as exc:  # 元の失敗を隠さない。型名だけ記録する (秘密を含みうるため)
        log.warning("grok CLI からの利用枠の取得でエラー (%s)", type(exc).__name__)
        return None
    if window is None:
        return None
    log.info("billing API の応答を使えないため grok usage --json の値を使う")
    return ProviderUsage("grok", "Grok", [window], None, now)


def fetch(now: datetime) -> ProviderUsage:
    try:
        token, expires = _read_entry(now)
    except CredentialError:
        raise  # ファイル / エントリ自体が無い場合は更新しても始まらない
    if expires is not None and expires <= now:
        # ログイン切れ: token_refresh = "cli" なら裏で grok を起動して更新させる
        if _refresh_mode == "cli":
            _spawn_refresh_thread()  # 更新はバックグラウンドで。成功したら取り直される
            raise CredentialError(t("providers.login_expired_refreshing")) from None
        raise CredentialError(t("providers.login_expired_run_grok"))
    try:
        data = http_get_json(GROK_USAGE_URL, {
            "Authorization": "Bearer " + token,
            "x-grok-client-version": _client_version(),
            "x-grok-client-mode": "billing",
            "User-Agent": USER_AGENT,
        })
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403) and _refresh_mode == "cli":
            _spawn_refresh_thread()
            raise CredentialError(t("providers.login_expired_refreshing")) from None
        usage = (_usage_from_cli(token, now)
                 if exc.code in _INCOMPATIBLE_STATUS else None)
        if usage is None:
            raise  # "off" と未設定 (run 以外) の 401 / 403 も従来どおり HTTP エラー
        return usage
    except _UNREADABLE_BODY:
        usage = _usage_from_cli(token, now)
        if usage is None:
            raise
        return usage
    try:
        name, windows = parse_grok(data, now)
    except _BAD_SHAPE:
        usage = _usage_from_cli(token, now)
        if usage is None:
            raise
        return usage
    if not windows:
        # 識別できる窓が 1 つも無い 200 応答: 成功 (窓 0 個) にせず取得失敗にする
        # (呼び出し側が前回の正常値を空で上書きしないように)。
        return (_usage_from_cli(token, now)
                or ProviderUsage("grok", name, [], t("providers.gemini.no_quota"), now))
    return ProviderUsage("grok", name, windows, None, now)


PROVIDER = Provider(
    id="grok", name="Grok", needs_key=False, detect=detect, fetch=fetch,
)
