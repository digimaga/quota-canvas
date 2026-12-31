"""Codex usage via the OAuth API and the local Codex app-server.

In run mode, token_refresh = "cli" uses app-server for missing OAuth
credentials or HTTP 401/403. "exec" explicitly selects the legacy background
refresh, which makes a model call and has a 30-minute cooldown. "off" and an
unset mode use OAuth alone. Codex owns any writes to auth.json.
"""

from __future__ import annotations

import atexit
import base64
import json
import logging
import os
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from ..account_scope import account_scope, capture_account_scope, note_account_scope
from ..platform_support import process
from ..platform_support.process import kill_group as _kill_process_group
from ..i18n import t
from ..models import Balance, ProviderUsage, ResetCredit, Window
from ._base import (
    READ_CHUNK, USER_AGENT, CredentialError, Detection, Provider,
    _from_epoch, _parse_iso, _short_reason, _window_identity,
    finite_number, http_get_json,
)
from ._codex_rpc import CodexRPC, CodexRPCError
from ._codex_weekly import WeeklyResetGuard

log = logging.getLogger("quotacanvas.codex")

CODEX_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
# リセット権 (週間枠を即リセットできる権利) の一覧。閲覧 (GET) 専用:
# 同じ系統に権利を消費する API があるが、quota-canvas は URL を定義せず
# 絶対に呼ばない。
CODEX_RESET_CREDITS_URL = "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"

# リセット権一覧の取得はこの間隔までに 1 回 (前回の結果を返す)。
# キャッシュは account_id ごとに有効 (アカウントが変わったら取り直す)。
RESET_CREDITS_TTL = timedelta(minutes=15)
_RESET_CACHE: Dict[str, Any] = {"at": None, "credits": None, "account_id": None}
_weekly_reset_guard = WeeklyResetGuard()

CLI_REFRESH_TIMEOUT = 120.0        # codex exec 1 回の上限 (秒)
CLI_REFRESH_COOLDOWN = 30 * 60.0   # codex を起動してよい最小間隔 (秒)。codex exec は枠を使うので結果によらず守る
APP_SERVER_INIT_TIMEOUT = 8.0
APP_SERVER_REQUEST_TIMEOUT = 8.0
APP_SERVER_SHUTDOWN_GRACE = 0.5

TOKEN_REFRESH_MODES = ("cli", "off", "exec")  # providers.codex.token_refresh の値

# codex 実行ファイルのフォールバック候補 (which("codex") で見つからないとき)。
# LaunchAgent は PATH が最小限なため ~ 配下も明示する。
_CODEX_FALLBACKS = process.CODEX_PATHS

_refresh_mode: Optional[str] = None        # None = 未設定 (run / doctor で設定)
_cooldown_until: Optional[float] = None    # 次に codex を起動してよい monotonic 時刻
_app_refresh_until: Optional[float] = None # app-server で強制更新してよい次の monotonic 時刻
_last_not_found: Optional[float] = None    # 最後に「CLI が見つからない」警告を出した時刻
_refresh_lock = threading.Lock()           # 同時に走る更新スレッドは 1 本まで
_refresh_thread: Optional[threading.Thread] = None
_refresh_started_at: Optional[float] = None  # 更新スレッドの開始時刻 (反映要求の待ちに使う)
_cli_lock = threading.Lock()               # app-server と exec の並走を防ぐ
_child_lock = threading.Lock()             # off への切替と子の起動・回収を直列化
_child: Optional[subprocess.Popen] = None    # 起動中の子プロセス (終了時に killpg)
_app_child: Optional[subprocess.Popen] = None # stdin 終了から待つ app-server の子


# ----------------------------------------------------------- credentials

class _RetryableCredentials(CredentialError):
    """The credential file may be in the middle of being replaced."""


class _MissingCredentials(_RetryableCredentials):
    """The CLI may have a login in a different credential store."""


def _codex_home() -> Path:
    override = os.environ.get("CODEX_HOME")
    return Path(override).expanduser().absolute() if override else Path.home() / ".codex"


def read_codex_credentials() -> Tuple[str, Optional[str]]:
    """(access_token, account_id) from the Codex home's auth.json."""
    path = _codex_home() / "auth.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise _MissingCredentials(t("providers.no_credentials")) from None
    except OSError:
        raise _RetryableCredentials(t("providers.unreadable")) from None
    except UnicodeDecodeError:
        raise _RetryableCredentials(t("providers.malformed")) from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise _RetryableCredentials(t("providers.malformed")) from None
    if not isinstance(data, dict):
        raise CredentialError(t("providers.malformed"))
    tokens = data.get("tokens")
    if tokens is None:
        raise _MissingCredentials(t("providers.no_credentials"))
    if not isinstance(tokens, dict):
        raise CredentialError(t("providers.malformed"))
    token = tokens.get("access_token")
    if token is None or token == "":
        raise _MissingCredentials(t("providers.no_credentials"))
    account_id = tokens.get("account_id")
    if not isinstance(token, str) or (account_id is not None and not isinstance(account_id, str)):
        raise CredentialError(t("providers.malformed"))
    id_token = tokens.get("id_token")
    note_account_scope("codex", account_id or _jwt_account_id(
        id_token if isinstance(id_token, str) else None) or _jwt_account_id(token))
    return token, account_id


def _read_credentials_for_fetch() -> Tuple[str, Optional[str]]:
    for _ in range(2):
        try:
            return read_codex_credentials()
        except _RetryableCredentials:
            time.sleep(0.05)
    return read_codex_credentials()


# ------------------------------------------------- refresh via Codex CLI

def set_token_refresh(mode: str) -> None:
    """切替を反映し、off のときは起動中の CLI も停止する。"""
    global _refresh_mode
    if mode not in TOKEN_REFRESH_MODES:
        raise ValueError("token_refresh は %s のいずれか" % (TOKEN_REFRESH_MODES,))
    with _child_lock:
        _refresh_mode = mode
    if mode == "off":
        _kill_running_child()


def _kill_running_child() -> None:
    """起動中 (または前回止められなかった) Codex 子プロセスを killpg する。

    終了を確認できたときだけ _child を手放す。確認できないときは残して、
    atexit の次の呼び出しや、次回起動前の _stop_previous_child で再試行する。
    """
    with _child_lock:
        if _child is not None and (_child is _app_child or _child.poll() is None):
            _reap_child(_child)


atexit.register(_kill_running_child)  # 終了時にもみ消し (実行中の codex を残さない)


def _stop_previous_child() -> bool:
    """前回の更新で止められなかった子がまだ生きていれば、もう一度止める。

    終了を確認できたら True。生き残っていれば警告を出して False を返すので、
    呼び出し側は新しい子を起動しない (同じ CLI を並走させない)。
    """
    global _child
    proc = _child
    if proc is None:
        return True
    if proc is not _app_child and proc.poll() is not None:
        _child = None
        return True
    if _reap_child(proc):
        return True
    log.warning("前回の codex CLI (pid=%s) がまだ終了していない。"
                "並走させないため今回の更新を見送る", proc.pid)
    return False


def _reap_child(proc: subprocess.Popen, *, drain_stdout: bool = False) -> bool:
    """Track an unreaped child for the next launch and atexit. Caller holds _child_lock."""
    global _child, _app_child
    if _child is not proc:
        return True  # set_token_refresh("off") may already have reaped it.
    if proc is _app_child:
        if not _stop_app_server(proc, drain_stdout):
            return False
        _app_child = None
    elif not _kill_process_group(proc):
        return False
    _child = None
    return True


def _find_codex_cli(search_path: Optional[str] = None) -> Optional[str]:
    """codex 実行ファイルのパス。見つからなければ None。"""
    return process.find_cli("codex", search_path, _CODEX_FALLBACKS,
                            which=shutil.which)


def _cli_env() -> Dict[str, str]:
    env = process.limited_env()
    if os.environ.get("CODEX_HOME"):
        env["CODEX_HOME"] = str(_codex_home())
    return env


def _include_cli_dir(env: Dict[str, str], codex_cli: str) -> None:
    bindir = os.path.dirname(codex_cli)
    if bindir and bindir not in env["PATH"].split(os.pathsep):
        env["PATH"] += os.pathsep + bindir


def _jwt_account_id(token: Optional[str]) -> Optional[str]:
    """Read the account claim from a token already stored by Codex."""
    parts = token.split(".") if token else []
    if len(parts) != 3 or not all(parts):
        return None
    payload = parts[1]
    try:
        claims = json.loads(base64.b64decode(
            payload + "=" * (-len(payload) % 4), altchars=b"-_", validate=True,
        ))
    except (ValueError, RecursionError):
        return None
    if not isinstance(claims, dict):
        return None
    auth = claims.get("https://api.openai.com/auth")
    for source in (auth, claims):
        account_id = source.get("chatgpt_account_id") if isinstance(source, dict) else None
        if isinstance(account_id, str) and account_id:
            return account_id
    return None


class _AuthSnapshot(NamedTuple):
    access_token: Optional[str]
    last_refresh: Optional[datetime]
    account_id: Optional[str]
    id_token: Optional[str]

    @property
    def resolved_account_id(self) -> Optional[str]:
        return self.account_id or _jwt_account_id(self.id_token) or _jwt_account_id(self.access_token)


def _read_auth_snapshot(home: Path) -> _AuthSnapshot:
    """Read the refresh state and account information in one auth.json read."""
    path = home / "auth.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _AuthSnapshot(None, None, None, None)
    tokens = data.get("tokens") if isinstance(data, dict) else None
    token = tokens.get("access_token") if isinstance(tokens, dict) else None
    account_id = tokens.get("account_id") if isinstance(tokens, dict) else None
    id_token = tokens.get("id_token") if isinstance(tokens, dict) else None
    raw = data.get("last_refresh") if isinstance(data, dict) else None
    last = _parse_iso(raw) if isinstance(raw, str) else _from_epoch(raw)
    return _AuthSnapshot(
        token if isinstance(token, str) and token else None,
        last,
        account_id if isinstance(account_id, str) and account_id else None,
        id_token if isinstance(id_token, str) and id_token else None,
    )


def _read_auth_state() -> Tuple[Optional[str], Optional[datetime]]:
    snapshot = _read_auth_snapshot(_codex_home())
    return snapshot.access_token, snapshot.last_refresh


def _advanced(before: Tuple[Optional[str], Optional[datetime]],
              after: Tuple[Optional[str], Optional[datetime]]) -> bool:
    """認証情報が更新された (access_token が変わったか last_refresh が進んだ) か。"""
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
    """Run the legacy refresh only when the CLI is idle."""
    if not _cli_lock.acquire(blocking=False):
        return False
    try:
        return _run_exec_refresh()
    finally:
        _cli_lock.release()


def _run_exec_refresh() -> bool:
    """Success requires exit 0 and auth.json advancement. A launch uses the cooldown."""
    global _cooldown_until, _child, _last_not_found
    with _child_lock:
        if _refresh_mode != "exec" or not _stop_previous_child():
            return False
    now = time.monotonic()
    if _cooldown_until is not None and now < _cooldown_until:
        log.debug("codex CLI でのトークン更新はクールダウン中")
        return False
    env = _cli_env()
    codex_cli = _find_codex_cli(env["PATH"])
    if not codex_cli:
        if _last_not_found is None or now - _last_not_found >= CLI_REFRESH_COOLDOWN:
            log.warning("codex CLI が見つからないためトークンを自動更新できない")
            _last_not_found = now
        return False
    _include_cli_dir(env, codex_cli)
    before = _read_auth_state()
    with _child_lock:
        if _refresh_mode != "exec":
            return False
        try:
            proc = process.start(subprocess.Popen,
                [codex_cli, "exec", "--skip-git-repo-check", "--sandbox", "read-only",
                 "--ephemeral", "-C", tempfile.gettempdir(), "ok"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, cwd=tempfile.gettempdir(),
                env=env,
            )
        except OSError:
            log.warning("codex CLI を起動できなかった")  # 起動失敗はクールダウンに入れない
            return False
        _child = proc
    _cooldown_until = now + CLI_REFRESH_COOLDOWN
    try:
        returncode = proc.wait(timeout=CLI_REFRESH_TIMEOUT)
    except subprocess.TimeoutExpired:
        with _child_lock:
            reaped = _reap_child(proc)
        if reaped:
            log.warning("codex CLI が %s 秒で終わらないため強制終了した", CLI_REFRESH_TIMEOUT)
        else:
            # 終了を確認できない子は _child に残す (atexit / off / 次回起動前の再試行で止める)
            log.warning("codex CLI が %s 秒で終わらない。強制終了を確認できないため追跡を続ける",
                        CLI_REFRESH_TIMEOUT)
        return False
    with _child_lock:
        if _child is proc:
            _child = None
    if returncode != 0:
        log.warning("codex CLI によるトークン更新に失敗した (exit %s)", returncode)
        return False
    if not _advanced(before, _read_auth_state()):
        log.warning("codex CLI は終了したが auth.json のトークンは更新されなかった")
        return False
    log.info("codex CLI を実行して OAuth トークンを更新した")
    return True


def _wait_for_refresh_gap(min_gap: float) -> None:
    """run ループの反映要求チェック (REFRESH_MIN_GAP) で捨てられないよう、更新
    スレッドの開始から min_gap + 1 秒経つまで待ってから request_refresh する。
    (time.sleep はテストで差し替え可能なように codex.time 経由で呼ぶ)"""
    started = _refresh_started_at if _refresh_started_at is not None else time.monotonic()
    rest = started + min_gap + 1.0 - time.monotonic()
    if rest > 0:
        time.sleep(rest)


def _refresh_worker() -> None:
    """更新スレッドの本体。fetch をブロックしないよう別スレッドで動く。"""
    if _refresh_mode != "exec":
        return
    try:
        ok = _refresh_via_cli()
    except Exception as exc:  # スレッドの外へ出さない。メッセージは型名だけ (秘密を含みうるため)
        log.warning("codex CLI によるトークン更新でエラー (%s)", type(exc).__name__)
        return
    if not ok or _refresh_mode != "exec":  # 子が終わったあとに off になっていたら黙る
        return
    try:
        from .. import refresh as refresh_mod  # 循環 import を避けるため関数内で
        _wait_for_refresh_gap(refresh_mod.REFRESH_MIN_GAP)
        if _refresh_mode != "exec":
            return
        refresh_mod.request_refresh()
        log.info("トークンが更新されたので利用量を取り直させる")
    except OSError as exc:
        log.warning("反映要求ファイルを作成できません (%s)", exc)


def _spawn_refresh_thread() -> bool:
    """トークン更新を daemon スレッドで開始する。既に走っていれば何もしない。"""
    global _refresh_thread, _refresh_started_at
    if _refresh_mode != "exec":
        return False
    with _refresh_lock:
        thread = _refresh_thread
        if thread is not None and thread.is_alive():
            return False  # 同時に 1 本だけ
        _refresh_started_at = time.monotonic()
        thread = threading.Thread(target=_refresh_worker,
                                  name="codex-token-refresh", daemon=True)
        _refresh_thread = thread
        thread.start()
        return True


# ------------------------------------------------------- app-server probe

def _wait_app_server(proc: subprocess.Popen, timeout: float, drain_stdout: bool) -> bool:
    deadline = time.monotonic() + timeout
    try:
        if drain_stdout and not proc.stdout.closed:
            # EOF 処理で通知を出しても、stdout の書き込み待ちで停止しないようにする。
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while (remaining := deadline - time.monotonic()) > 0:
                    if not selector.select(remaining):
                        return False
                    if not os.read(proc.stdout.fileno(), READ_CHUNK):
                        break
                else:
                    return False
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        # A helper may have closed stdout while remaining in the child's process group.
        while True:
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.05, remaining))
    except subprocess.TimeoutExpired:
        return False
    except OSError as exc:
        log.warning("Codex app-server shutdown wait failed (%s)", type(exc).__name__)
        return False


def _signal_app_server(proc: subprocess.Popen, sig: signal.Signals) -> None:
    try:
        # process.start creates a session with the child's PID as its group ID.
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass
    except OSError as exc:
        log.warning("Codex app-server %s failed (%s)", sig.name, type(exc).__name__)


def _stop_app_server(proc: subprocess.Popen, drain_stdout: bool) -> bool:
    try:
        try:
            proc.stdin.close()
        except OSError as exc:
            log.warning("Codex app-server stdin close failed (%s)", type(exc).__name__)
        if _wait_app_server(proc, APP_SERVER_SHUTDOWN_GRACE, drain_stdout):
            return True
        _signal_app_server(proc, signal.SIGTERM)
        if _wait_app_server(proc, APP_SERVER_SHUTDOWN_GRACE, drain_stdout):
            return True
        _signal_app_server(proc, signal.SIGKILL)
        if _wait_app_server(proc, process.KILL_WAIT_TIMEOUT, drain_stdout):
            return True
        log.warning("Codex app-server exit could not be confirmed")
        return False
    finally:
        proc.stdout.close()


def _query_app_server(env: Dict[str, str], refresh_token: bool) -> Tuple[dict, dict]:
    """Run the account-only RPC session. Caller holds _cli_lock."""
    global _child, _app_child, _app_refresh_until
    codex_cli = _find_codex_cli(env["PATH"])
    if codex_cli is None:
        raise CodexRPCError("Codex CLI not found")
    _include_cli_dir(env, codex_cli)
    with _child_lock:
        if _refresh_mode != "cli" or not _stop_previous_child():
            raise CodexRPCError("Codex app-server launch skipped")
        proc = process.start(subprocess.Popen,
            [codex_cli, "-s", "read-only", "-a", "never", "app-server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(), env=env, bufsize=0,
        )
        _child = _app_child = proc
    try:
        with selectors.DefaultSelector() as selector:
            rpc = CodexRPC(proc.stdin, proc.stdout, selector)
            rpc.request("initialize", APP_SERVER_INIT_TIMEOUT, {
                "clientInfo": {"name": "quota-canvas", "version": "1"},
            })
            rpc.notify("initialized")
            now = time.monotonic()
            force_refresh = refresh_token and (_app_refresh_until is None or now >= _app_refresh_until)
            if force_refresh:
                # 403 が権限の不足でも、ポーリングごとに同じトークンを回転させない。
                _app_refresh_until = now + CLI_REFRESH_COOLDOWN
            account = rpc.request("account/read", APP_SERVER_REQUEST_TIMEOUT,
                                  {"refreshToken": True} if force_refresh else None)
            limits = rpc.request("account/rateLimits/read", APP_SERVER_REQUEST_TIMEOUT)
            return account, limits
    finally:
        with _child_lock:
            if not _reap_child(proc, drain_stdout=True):
                raise CodexRPCError("Codex app-server still running after shutdown")


def _app_server_fallback(now: datetime, *, refresh_token: bool,
                         account_id: Optional[str] = None) -> Optional[ProviderUsage]:
    if _refresh_mode != "cli" or not _cli_lock.acquire(blocking=False):
        return None
    try:
        home = _codex_home()
        before = _read_auth_snapshot(home)
        expected_account_id = before.resolved_account_id
        if account_id and expected_account_id != account_id:
            log.debug("Codex account changed before app-server launch")
            return None
        env = _cli_env()
        env["CODEX_HOME"] = str(home)
        account = limits = None
        try:
            account, limits = _query_app_server(env, refresh_token)
        except CodexRPCError as exc:
            log.debug("%s", exc)
        except (OSError, ValueError) as exc:
            log.debug("Codex app-server failed (%s)", type(exc).__name__)
        if _app_child is not None:
            return None
        after = _read_auth_snapshot(home)
        token, fresh_account_id = after.access_token, after.account_id
        if expected_account_id and (after.resolved_account_id != expected_account_id
                                    or (before.account_id and not fresh_account_id)):
            log.debug("Codex app-server account could not be verified")
            return None
        # The RPC schema may omit accountId. A present value must match exactly.
        if limits is not None and "accountId" in limits:
            rpc_account_id = limits["accountId"]
            if not isinstance(rpc_account_id, str) or rpc_account_id != expected_account_id:
                log.debug("Codex app-server account could not be verified")
                return None
        advanced = _advanced(before[:2], after[:2])
        log.debug("Codex app-server auth.json advancement: %s", advanced)
        usage = None
        try:
            if expected_account_id and account is not None and limits is not None:
                usage = _parse_app_server(account, limits, now)
        except (ValueError, OverflowError) as exc:
            log.debug("Codex app-server failed (%s)", type(exc).__name__)
    finally:
        _cli_lock.release()
    if _refresh_mode != "cli":
        return None
    if usage is not None:
        note_account_scope("codex", expected_account_id)
        return _weekly_reset_guard.check(usage, account_scope("codex", expected_account_id))
    if advanced and token is not None:
        resolved_id = after.resolved_account_id
        note_account_scope("codex", resolved_id)
        return _fetch_oauth(now, token, fresh_account_id,
                            weekly_scope=account_scope("codex", resolved_id))
    return None


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """Codex CLI のログイン情報があるか。通信しない。"""
    try:
        read_codex_credentials()
    except _MissingCredentials as exc:
        if _refresh_mode == "cli" and _find_codex_cli(_cli_env()["PATH"]):
            return Detection(True, "Codex app-server")
        return Detection(False, None, str(exc) or t("providers.no_credentials"))
    except CredentialError as exc:
        return Detection(False, None, str(exc) or t("providers.no_credentials"))
    return Detection(True, t("providers.detect.codex"))


# --------------------------------------------------------------- parser

def _with_reset_text(text: str, resets_at: Optional[datetime]) -> str:
    if resets_at is None:
        return text
    return f"{text} · {resets_at.astimezone().isoformat(sep=' ', timespec='seconds')}"


def _parse_windows(rate: dict, *, rpc: bool = False,
                   untimed: Optional[List[Balance]] = None, title: str = "Codex") -> List[Window]:
    window_keys = ("primary", "secondary") if rpc else ("primary_window", "secondary_window")
    windows: List[Window] = []
    for slot, window_key in zip(("primary", "secondary"), window_keys):
        entry = rate.get(window_key)
        if not isinstance(entry, dict):
            continue  # window may be null
        used = entry.get("usedPercent" if rpc else "used_percent")
        duration = entry.get("windowDurationMins" if rpc else "limit_window_seconds")
        resets_at = _from_epoch(entry.get("resetsAt" if rpc else "reset_at"))
        if used is None and duration is None and resets_at is None:
            continue  # 中身の無い窓は null と同じ (その窓は無い)
        if used is not None and duration is None and untimed is not None:
            # Without the full period, neither a rate-limit ID nor a pace can be inferred.
            amount = finite_number(used)
            text = _with_reset_text(f'{t("render.word.used")} {amount:g}%', resets_at)
            untimed.append(Balance("%", amount, f"{title} ({slot})", text))
            continue
        if used is None or duration is None:
            # 使用率か長さの片方だけの窓は応答の欠け。黙って捨てると、振り分けが
            # 「プランにその窓が無い」とみなして残りの窓だけで判定してしまう。
            raise ValueError("codex: incomplete rate-limit window")
        length_units = int(finite_number(duration))
        if length_units < 1:
            raise ValueError("codex: invalid rate-limit duration")
        seconds = length_units * (60 if rpc else 1)
        key, label, length = _window_identity(seconds)
        windows.append(Window(
            "codex", key, label, finite_number(used),
            resets_at, length,
        ))
    return windows


def _extra_windows(entries: Iterable[Tuple[Any, Any, Any]], *, rpc: bool = False,
                   untimed: Optional[List[Balance]] = None) -> List[Window]:
    windows: List[Window] = []
    seen = set()
    for identifier, title, rate in entries:
        if not isinstance(identifier, str) or not isinstance(rate, dict):
            continue
        prefix = re.sub(r"[^a-z0-9]+", "-", identifier.lower()).strip("-")
        if not prefix:
            continue
        label = title.strip() if isinstance(title, str) and title.strip() else identifier
        bucket_untimed: List[Balance] = []
        try:
            extra = _parse_windows(rate, rpc=rpc, untimed=bucket_untimed, title=label)
        except (ValueError, OverflowError):
            log.debug("Codex skipped an invalid additional rate limit")
            continue
        if untimed is not None:
            untimed.extend(bucket_untimed)
        for window in extra:
            window.key = f"{prefix}_{window.key}"
            if window.key not in seen:
                seen.add(window.key)
                window.label = f"{label} {window.label}"
                windows.append(window)
    return windows


def _usage_name(plan: Any) -> str:
    return ("Codex " + str(plan or "").strip().capitalize()).strip()


def parse_codex(data: Dict[str, Any], now: Optional[datetime] = None) -> Tuple[str, List[Window]]:
    """Parse OAuth rate-limit windows with known lengths."""
    return _usage_name(data.get("plan_type")), _parse_oauth_windows(data)


def _parse_oauth_windows(data: dict, main_untimed: Optional[List[Balance]] = None,
                         extra_untimed: Optional[List[Balance]] = None) -> List[Window]:
    windows = _parse_windows(data.get("rate_limit") or {}, untimed=main_untimed)
    additional = data.get("additional_rate_limits")
    if isinstance(additional, list):
        entries = (
            (entry.get("metered_feature") or entry.get("limit_name"),
             entry.get("limit_name"), entry.get("rate_limit"))
            for entry in additional if isinstance(entry, dict)
        )
        windows.extend(_extra_windows(entries, untimed=extra_untimed))
    return windows


def _credit_number(raw: Any) -> Optional[float]:
    try:
        return finite_number(raw)
    except (ValueError, OverflowError):
        return None


def _parse_credits_balance(credits: Any) -> List[Balance]:
    balances: List[Balance] = []
    if isinstance(credits, dict) and credits.get("unlimited") is not True:
        amount = _credit_number(credits.get("balance"))
        if amount is not None:
            balances.append(Balance("credits", amount))
    return balances


def _parse_individual_limit(individual: Any, title: Optional[str] = None) -> Optional[Balance]:
    if not isinstance(individual, dict):
        return None
    label = t("providers.limit_remaining")
    if title:
        label = f"{title} {label}"
    limit = _credit_number(individual.get("limit"))
    used = _credit_number(individual.get("used"))
    percent = _credit_number(individual.get("remainingPercent", individual.get("remaining_percent")))
    resets_at = _from_epoch(individual.get("resetsAt", individual.get("resets_at")))
    remaining = None
    if limit is not None and limit > 0:
        if used is not None:
            remaining = min(limit, max(0.0, limit - used))
        elif percent is not None:
            remaining = limit * (min(100.0, max(0.0, percent)) / 100)
    if remaining is not None:
        text = _with_reset_text(f"credits {remaining:.2f}", resets_at) if resets_at else None
        return Balance("credits", remaining, label, text)
    if percent is not None and 0 <= percent <= 100:
        return Balance("%", percent, label, _with_reset_text(f"{percent:g}%", resets_at))
    return None


def _app_server_balances(rate: dict, buckets: dict, main_id: str) -> List[Balance]:
    primary = _parse_individual_limit(rate.get("individualLimit") or rate.get("individual_limit"))
    additional = []
    for limit_id, bucket in buckets.items():
        if not isinstance(bucket, dict):
            continue
        individual = bucket.get("individualLimit") or bucket.get("individual_limit")
        if limit_id == main_id:
            if primary is None:
                primary = _parse_individual_limit(individual)
        else:
            title = bucket.get("limitName") or bucket.get("limit_name")
            balance = _parse_individual_limit(individual, title if isinstance(title, str) else limit_id)
            if balance is not None:
                additional.append(balance)
    credits = _parse_credits_balance(rate.get("credits"))
    # The panel has room for one balance beside a timed window.
    return credits + [primary] + additional if primary is not None else additional + credits


def _parse_app_server(account: dict, result: dict, now: datetime) -> ProviderUsage:
    rate = result.get("rateLimits")
    if not isinstance(rate, dict):
        raise ValueError("Codex app-server response is missing rateLimits")
    main_untimed: List[Balance] = []
    extra_untimed: List[Balance] = []
    windows = _parse_windows(rate, rpc=True, untimed=main_untimed)
    by_id = result.get("rateLimitsByLimitId", result.get("rate_limits_by_limit_id"))
    buckets = by_id if isinstance(by_id, dict) else {}
    main_id = rate.get("limitId") or rate.get("limit_id") or "codex"
    windows.extend(_extra_windows(
        ((limit_id, bucket.get("limitName") or bucket.get("limit_name"), bucket)
         for limit_id, bucket in buckets.items()
         if limit_id not in (main_id, "codex") and isinstance(bucket, dict)),
        rpc=True, untimed=extra_untimed,
    ))
    details = account.get("account")
    account_plan = details.get("planType") if isinstance(details, dict) else None
    plan = rate.get("planType") or rate.get("plan_type")
    if not isinstance(plan, str) or not plan.strip():
        plan = account_plan
    balances = _app_server_balances(rate, buckets, main_id)
    reset_credits = result.get("rateLimitResetCredits")
    credits = parse_reset_credits(reset_credits, now) if isinstance(reset_credits, dict) else []
    unlimited = isinstance(rate.get("credits"), dict) and rate["credits"].get("unlimited") is True
    if not windows and not balances and not unlimited and not main_untimed and not extra_untimed:
        raise ValueError("Codex app-server returned no quota data")
    return ProviderUsage("codex", _usage_name(plan), windows, fetched_at=now,
                         error="Codex: main rate-limit duration unknown" if main_untimed else None,
                         reset_credits=credits, balances=balances + extra_untimed + main_untimed)


# -------------------------------------------------------- reset credits

def parse_reset_credits(data: Dict[str, Any], now: datetime) -> List[ResetCredit]:
    """wham/rate-limit-reset-credits の応答 -> 使えるリセット権のリスト。

    status が "available" で、is_supported_by_plan が明示的に False でない
    ものだけ。期限切れ (expires_at <= now) は除外する。並びは期限の早い順
    (期限が同じなら granted_at の早い順)。
    """
    credits: List[ResetCredit] = []
    for entry in (data.get("credits") or []):
        if not isinstance(entry, dict):
            continue
        if entry.get("status") != "available":
            continue
        if entry.get("is_supported_by_plan", entry.get("isSupportedByPlan")) is False:
            continue
        expires_at = _parse_iso(entry.get("expires_at")) or _from_epoch(entry.get("expiresAt"))
        if expires_at is not None and expires_at <= now:
            continue  # 期限切れ
        granted_at = _parse_iso(entry.get("granted_at")) or _from_epoch(entry.get("grantedAt"))
        title = str(entry.get("title") or "").strip() or t("providers.reset_credit")
        credits.append(ResetCredit(title, granted_at, expires_at))
    far = datetime.max.replace(tzinfo=timezone.utc)  # 日時なしは最後に並べる
    credits.sort(key=lambda c: (c.expires_at or far, c.granted_at or far))
    return credits


def _unexpired(credits: List[ResetCredit], now: datetime) -> List[ResetCredit]:
    """expires_at が now より後のものだけ残す (日時なしは残す)。"""
    return [c for c in credits if c.expires_at is None or c.expires_at > now]


def fetch_reset_credits(now: datetime, token: Optional[str] = None,
                        account_id: Optional[str] = None) -> List[ResetCredit]:
    """リセット権の一覧を GET する (15 分に 1 回まで、前回の結果を返す)。

    失敗しても例外は出さず、前回の結果 (無ければ空リスト) を返す。どの経路
    でも返す前に期限切れ (expires_at <= now) を除く。キャッシュは account_id
    ごとに有効で、変わっていれば TTL 内でも取り直す (失敗時に前アカウントの
    件を返さない)。ログには短い理由だけを出す (トークンは出さない)。GET 以外
    の要求は一切行わない。
    """
    if token is None or account_id is None:
        try:
            token, account_id = read_codex_credentials()
        except Exception as exc:  # noqa: BLE001 - 利用量の取得を壊さない
            log.warning("Codex の認証情報を読めません: %s", _short_reason(exc))
            # アカウント不明でキャッシュの account_id と比べられないので、
            # 前回値を期限で絞って返す。
            return _unexpired(list(_RESET_CACHE["credits"] or []), now)
    cached_at = _RESET_CACHE["at"]
    if (cached_at is not None and _RESET_CACHE.get("account_id") == account_id
            and now - cached_at < RESET_CREDITS_TTL):
        return _unexpired(list(_RESET_CACHE["credits"] or []), now)
    try:
        data = http_get_json(_oauth_url("rate-limit-reset-credits"), _headers(token, account_id))
        credits = parse_reset_credits(data, now)
    except Exception as exc:  # noqa: BLE001 - 利用量の取得を壊さない
        log.warning("Codex のリセット権一覧を取得できません: %s", _short_reason(exc))
        if _RESET_CACHE.get("account_id") != account_id:
            return []  # 前アカウントの件は返さない
        return _unexpired(list(_RESET_CACHE["credits"] or []), now)
    _RESET_CACHE["at"] = now
    _RESET_CACHE["credits"] = credits
    _RESET_CACHE["account_id"] = account_id
    return _unexpired(list(credits), now)


# ---------------------------------------------------------------- fetch

def _headers(token: str, account_id: Optional[str]) -> Dict[str, str]:
    """wham 系 API 共通のヘッダ (利用量もリセット権一覧も同じ)。"""
    return {
        "Authorization": "Bearer " + token,
        "ChatGPT-Account-Id": account_id or "",
        "User-Agent": USER_AGENT,
    }


def _oauth_url(endpoint: str) -> str:
    """Honor ChatGPT-hosted overrides. Custom proxy routing belongs to the CLI."""
    default = {
        "usage": CODEX_USAGE_URL,
        "rate-limit-reset-credits": CODEX_RESET_CREDITS_URL,
    }[endpoint]
    try:
        with (_codex_home() / "config.toml").open("rb") as config:
            configured = tomllib.load(config).get("chatgpt_base_url")
        if not isinstance(configured, str):
            return default
        parts = urllib.parse.urlsplit(configured.strip())
    except (OSError, ValueError):
        return default
    if (parts.scheme != "https" or parts.netloc.lower() not in ("chatgpt.com", "chat.openai.com")
            or parts.query or parts.fragment):
        return default
    path = parts.path.rstrip("/")
    if not path.endswith("/backend-api"):
        path += "/backend-api"
    return f"https://{parts.netloc.lower()}{path}/wham/{endpoint}"


def _fetch_oauth(now: datetime, token: str, account_id: Optional[str], *,
                 weekly_scope: Optional[str] = None) -> ProviderUsage:
    data = http_get_json(_oauth_url("usage"), _headers(token, account_id))
    main_untimed: List[Balance] = []
    extra_untimed: List[Balance] = []
    windows = _parse_oauth_windows(data, main_untimed, extra_untimed)
    rate = data.get("rate_limit") or {}
    spend_control = data.get("spend_control") or data.get("spendControl")
    individual = (data.get("individual_limit") or data.get("individualLimit")
                  or rate.get("individual_limit") or rate.get("individualLimit"))
    if individual is None and isinstance(spend_control, dict):
        individual = spend_control.get("individual_limit") or spend_control.get("individualLimit")
    balances = _parse_credits_balance(data.get("credits"))
    limit = _parse_individual_limit(individual)
    if limit is not None:
        balances.append(limit)
    credits = data.get("credits")
    unlimited = isinstance(credits, dict) and credits.get("unlimited") is True
    error = "Codex: main rate-limit duration unknown" if main_untimed else None
    if not windows and not balances and not extra_untimed and not main_untimed and not unlimited:
        error = "Codex: no quota data"
    usage = ProviderUsage("codex", _usage_name(data.get("plan_type")), windows, fetched_at=now,
                          error=error,
                          balances=balances + extra_untimed + main_untimed)
    checked = _weekly_reset_guard.check(
        usage, weekly_scope or account_scope("codex", account_id or _jwt_account_id(token)),
    )
    # リセット権は付随情報。失敗しても利用量には影響しない。
    if checked is usage:
        # A credential reread for credits must leave the usage fingerprint intact.
        with capture_account_scope():
            usage.reset_credits = fetch_reset_credits(now, token, account_id)
    return checked


def fetch(now: datetime) -> ProviderUsage:
    try:
        with capture_account_scope(propagate=True) as scopes:
            token, account_id = _read_credentials_for_fetch()
    except _MissingCredentials:
        usage = _app_server_fallback(now, refresh_token=False)
        if usage is not None:
            return usage
        raise
    expected_account_id = account_id
    if _refresh_mode == "cli" and not expected_account_id:
        snapshot = _read_auth_snapshot(_codex_home())
        expected_account_id = (snapshot.resolved_account_id if snapshot.access_token == token
                               else _jwt_account_id(token))
    try:
        return _fetch_oauth(now, token, account_id, weekly_scope=scopes.get("codex"))
    except urllib.error.HTTPError as exc:
        if exc.code not in (401, 403):
            raise
        if _refresh_mode == "exec":
            _spawn_refresh_thread()
            raise CredentialError(t("providers.token_expired_refreshing")) from None
        usage = _app_server_fallback(
            now, refresh_token=True, account_id=expected_account_id,
        )
        if usage is not None:
            return usage
        raise


PROVIDER = Provider(
    id="codex", name="Codex", needs_key=False, detect=detect, fetch=fetch,
)
