"""provider モジュール共通の部品: HTTP、認証エラー、窓 ID、Provider/Detection 型。

サービスを追加する (例 grok.py) ときは、このモジュールの部品を使って
`PROVIDER = Provider(id, name, needs_key, detect, fetch)` を 1 つ定義すればよい。
"""

from __future__ import annotations

import calendar
import http.client
import json
import math
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import keychain
from ..account_scope import note_account_scope
from ..i18n import t, translations
from ..keychain import KeychainError
from ..models import ProviderUsage

TIMEOUT = 15.0
USER_AGENT = "quota-canvas"
# 応答本文の読み取り上限と 1 回に読む塊の大きさ、読み取り開始からの総時間上限。
# ソケットのタイムアウト未満の間隔で少しずつ届き続けても、全体の時間を
# 無制限にしない (muse.py の READ_LIMIT / READ_CHUNK と同じ考え方)。
# リダイレクト途中の応答の読み捨てにも同じ上限を使う (時間はリダイレクト
# 全体で共有、サイズは応答ごと。 _BoundedDiscardFP)。
READ_LIMIT = 5 * 1024 * 1024
READ_CHUNK = 64 * 1024
READ_BUDGET = 30.0


class CredentialError(Exception):
    """認証情報が無い・読めない。メッセージは秘密情報を含まない。"""


class _ReadTimeout(TimeoutError):
    """応答本文の読み取りが総時間の上限で打ち切られた。

    TimeoutError の一種だが、接続は確立していてやり直しても直りにくいので
    共通の再試行 (_is_retryable) の対象外にする。既存の呼び出し側は
    TimeoutError として受け取れる (isinstance で互換)。"""


# ------------------------------------------------------------------- types

@dataclass(frozen=True)
class Detection:
    """detect() の戻り値: 認証情報の有無と、あるときはその取得元の説明 (日本語)。"""

    detected: bool
    source: Optional[str] = None  # 取得元の説明 (例 "Claude Code のログイン（キーチェーン）")
    error: Optional[str] = None   # 未検出の理由 (例 "API キーが未設定")。秘密を含まない


@dataclass(frozen=True)
class Provider:
    """1 サービスぶんの処理。各サービスモジュールが PROVIDER という名前で定義する。

    display_name はメニューバーアプリ向け (detect --json) の長い名前。
    name はカードやエラー表示用の短い名前。
    """

    id: str                                     # "claude" | "codex" | "glm" | ...
    name: str                                   # 短い表示名 (例 "GLM")
    needs_key: bool                             # set-key でキーを登録するサービスか
    detect: Callable[[], Detection]             # 認証情報の有無 (通信しない)
    fetch: Callable[[datetime], ProviderUsage]  # 利用枠の取得
    display_name: str = ""                      # 例 "GLM (Z.ai)"。空なら name
    # 「今使う先」(recommend) の候補にするか。コーディングの作業に使えない
    # サービス (Muse など) は False にして、ヘッダの「〜を使う」に出さない。
    recommendable: bool = True

    @property
    def shown_name(self) -> str:
        return self.display_name or self.name


# ----------------------------------------------------------------- helpers

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: Any) -> Optional[datetime]:
    """ISO8601 string -> timezone-aware UTC datetime, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _from_epoch(seconds: Any) -> Optional[datetime]:
    """Epoch seconds -> timezone-aware UTC datetime, or None."""
    try:
        return datetime.fromtimestamp(float(seconds), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _from_epoch_millis(millis: Any) -> Optional[datetime]:
    """Epoch milliseconds -> timezone-aware UTC datetime, or None."""
    try:
        return _from_epoch(float(millis) / 1000.0)
    except (TypeError, ValueError):
        return None


def _window_identity(seconds: int) -> Tuple[str, str, timedelta]:
    """(key, label, length) for a window length in seconds. label は表示言語由来。"""
    if seconds == 7 * 86400:
        return "weekly", t("providers.window.weekly"), timedelta(days=7)
    if seconds == 5 * 3600:
        return "5h", t("providers.window.five_hours"), timedelta(hours=5)
    if seconds % 86400 == 0:
        days = seconds // 86400
        return "%dd" % days, t("providers.window.days", n=days), timedelta(days=days)
    hours = seconds / 3600.0
    if hours.is_integer():
        n = int(hours)
        return "%dh" % n, t("providers.window.hours", n=n), timedelta(hours=n)
    hours = round(hours, 2)
    key = ("%gh" % hours)
    return key, t("providers.window.hours", n="%g" % hours), timedelta(seconds=seconds)


def as_utc(dt: datetime) -> datetime:
    """naive datetime は UTC とみなし、aware datetime は UTC にそろえる。"""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def month_length(reset: datetime, now: Optional[datetime] = None) -> timedelta:
    """月間窓の長さ。リセット時刻から暦の 1 か月前を開始とみなす。

    月末リセットのときは前月末を開始にするが、その開始が now 以降になる場合
    (28 日基準の 2 月末リセット序盤など) は、開始が未来や経過 0 にならない
    よう reset.day に合わせた日付を使う。naive datetime は UTC とみなす。"""
    reset = as_utc(reset)
    if now is not None:
        now = as_utc(now)
    last = reset.replace(day=1) - timedelta(days=1)
    start = last.replace(day=min(reset.day, last.day))
    month_end = reset.day == calendar.monthrange(reset.year, reset.month)[1]
    if month_end and (now is None or last < now):
        start = last
    return reset - start


# ------------------------------------------------------------------- HTTP

def _origin(url: str) -> Tuple[str, Optional[str], Optional[int]]:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, parts.hostname, port


# リダイレクト途中の読み捨ての総時間の元締め (READ_BUDGET 秒)。1 つの要求の
# リダイレクト全体で共有し、残り時間を要求オブジェクトのこの属性で引き継ぐ。
_REDIRECT_DEADLINE_ATTR = "_redirect_discard_deadline"


class _BoundedDiscardFP:
    """リダイレクト元 (途中の応答) の本文を読み捨てるときの fp の proxy。

    HTTPRedirectHandler.http_error_302 は次の要求を送る前に、元の応答の本文を
    fp.read() (上限なし) で読み捨てる。途中の応答にも最終応答と同じ
    READ_LIMIT / 残り時間の上限を適用するため、本物の fp をこれに差し替える。"""

    def __init__(self, fp: Any, timeout: float, deadline: float) -> None:
        self._fp = fp
        self._timeout = timeout
        self._deadline = deadline

    def read(self, amt: Optional[int] = None) -> Any:
        if amt:  # amt 指定の読み出しはそのまま渡す (fp.read(0) など)
            return self._fp.read(amt)
        return _read_bounded(self._fp, self._timeout,
                             max(self._deadline - time.monotonic(), 0.0))

    def close(self) -> None:
        self._fp.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fp, name)


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """認証ヘッダーを別 origin へ引き継ぐリダイレクトを拒否する。

    あわせて、リダイレクト元 (途中の応答) の本文の読み捨てにも最終応答と
    同じ上限 (READ_LIMIT / READ_BUDGET) を適用する。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(req.full_url) != _origin(newurl):
            raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        # 読み捨ての残り時間はリダイレクト全体で共有するため、次の要求に引き継ぐ
        deadline = getattr(req, _REDIRECT_DEADLINE_ATTR, None)
        if new is not None and deadline is not None:
            setattr(new, _REDIRECT_DEADLINE_ATTR, deadline)
        return new

    def _discard_fp(self, req, fp):
        """途中の応答の fp を、上限付きの読み捨てのできるものに差し替える。"""
        timeout = req.timeout if isinstance(req.timeout, (int, float)) else TIMEOUT
        deadline = getattr(req, _REDIRECT_DEADLINE_ATTR, None)
        if deadline is None:
            deadline = time.monotonic() + READ_BUDGET
            setattr(req, _REDIRECT_DEADLINE_ATTR, deadline)
        return _BoundedDiscardFP(fp, timeout, deadline)

    # 301 / 303 は 302 の別名、307 / 308 も同じ形で本文を読み捨てるので、
    # どの経路でも途中の応答の fp を上限付きに差し替えてから任せる。
    def http_error_301(self, req, fp, code, msg, headers):
        return super().http_error_301(req, self._discard_fp(req, fp), code, msg, headers)

    def http_error_302(self, req, fp, code, msg, headers):
        return super().http_error_302(req, self._discard_fp(req, fp), code, msg, headers)

    def http_error_303(self, req, fp, code, msg, headers):
        return super().http_error_303(req, self._discard_fp(req, fp), code, msg, headers)

    def http_error_307(self, req, fp, code, msg, headers):
        return super().http_error_307(req, self._discard_fp(req, fp), code, msg, headers)

    def http_error_308(self, req, fp, code, msg, headers):
        return super().http_error_308(req, self._discard_fp(req, fp), code, msg, headers)


_OPENER: Optional[urllib.request.OpenerDirector] = None
_OPENER_LOCK = threading.Lock()


def _opener() -> urllib.request.OpenerDirector:
    global _OPENER
    if _OPENER is None:
        with _OPENER_LOCK:
            if _OPENER is None:
                _OPENER = urllib.request.build_opener(_SameOriginRedirectHandler())
    return _OPENER


def _open(request: urllib.request.Request, timeout: float) -> Any:
    return _opener().open(request, timeout=timeout)


# ------------------------------------------------------------ HTTP retry
# 一時的な失敗 (HTTP 502/503/504 と接続のタイムアウト・一時的な接続断) だけを、
# API 呼出し 1 回につき最大 1 回、短く待ってやり直す。429 とその他の 4xx は
# 対象外 (429 は provider ごとのバックオフが受け持つので、ここで待つと二重になる)。
# 応答本文の読み取り途中の打ち切り (_read_bounded の TimeoutError など) も
# 対象外で、接続の確立・応答ヘッダ待ちの失敗だけをやり直す。
#
# 呼出しをまたぐ記録は持たない。以前は (method, url) の再試行記録で外側の層との
# 二重再試行を避けていたが、別のジョブ (同じ URL への独立した取得や、別々の
# 本文を持つ POST) の再試行まで抑止してしまうため、やり直すかどうかは
# その呼出し自身の失敗だけで決める。
RETRY_DELAY = 1.0         # Retry-After が無いときの待ち秒
RETRY_AFTER_MAX = 10.0    # Retry-After を尊重する上限 (長時間は待たない)
_RETRY_CODES = (502, 503, 504)


def _sleep(seconds: float) -> None:
    """待つ (テストの差し替えポイント)。"""
    time.sleep(seconds)


def _is_connection_reason(exc: BaseException) -> bool:
    """URLError.reason など、包まれた接続系の失敗がやり直す価値があるか。

    接続のタイムアウト・接続拒否を含む接続断 (ConnectionError 系)・DNS の
    失敗はやり直す。応答本文の読み取り打ち切り (_ReadTimeout)・証明書の
    検証失敗・その他の OSError (設定違い) は、やり直しても直らないので対象外。"""
    if isinstance(exc, (_ReadTimeout, ssl.SSLError)):
        return False  # 読み取り打ち切り・証明書の失敗はやり直しても直らない
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, socket.gaierror):  # DNS の失敗 (恒久・一時を区別できない)
        return True
    return False


def _is_retryable(exc: BaseException) -> bool:
    """やり直す価値がある失敗 (HTTP 502/503/504、接続のタイムアウト・接続断) か。"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in _RETRY_CODES
    if isinstance(exc, urllib.error.URLError):
        return _is_connection_reason(exc.reason)
    return _is_connection_reason(exc)


def _retry_wait(exc: BaseException) -> float:
    """やり直す前の待ち秒。Retry-After があれば優先し、RETRY_AFTER_MAX で頭打ち。"""
    headers = getattr(exc, "headers", None)
    raw = headers.get("Retry-After") if headers is not None else None
    seconds: Optional[float] = None
    if raw:
        text = str(raw).strip()
        try:
            value = float(text)
        except ValueError:
            value = None
            try:
                when = parsedate_to_datetime(text)
            except (TypeError, ValueError, OverflowError):
                when = None
            if when is not None:
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                value = (when - _utc_now()).total_seconds()
        if value is not None and math.isfinite(value):
            seconds = max(0.0, min(value, RETRY_AFTER_MAX))
    return RETRY_DELAY if seconds is None else seconds


def _discard_body(exc: BaseException) -> None:
    """HTTPError などの応答本体を閉じる (閉じられなくても失敗にしない)。"""
    close = getattr(exc, "close", None)
    if close is not None:
        try:
            close()
        except (AttributeError, OSError):
            pass


def _open_with_retry(request: urllib.request.Request, timeout: float) -> Any:
    """_open に、一時的な失敗の 1 回だけのやり直しを付ける。

    やり直すかどうかは、この呼出し自身の失敗だけで決める (呼出しをまたぐ
    記録は持たないので、別のジョブの再試行を抑止しない)。"""
    try:
        return _open(request, timeout)
    except Exception as exc:  # noqa: BLE001 - 一時的な失敗だけを選んでやり直す
        if not _is_retryable(exc):
            raise
        _discard_body(exc)
        _sleep(_retry_wait(exc))
        # 2 回目も失敗したらそのまま上げる (ここでさらにやり直すことはしない)。
        return _open(request, timeout)


def _set_sock_timeout(response: Any, seconds: float) -> None:
    """可能なら下の socket の受信タイムアウトを seconds にする。

    http.client の応答は fp.raw._sock に生 socket を持つが、取れない実装
    (テストの fake など) でも落ちないよう全部握りつぶす。"""
    try:
        sock = getattr(getattr(getattr(response, "fp", None), "raw", None),
                       "_sock", None)
        if sock is not None:
            sock.settimeout(seconds)
    except (AttributeError, OSError):
        pass


class _DeadlineSocket:
    """受信のたびに socket のタイムアウトを期限までの残り時間に縮める proxy。

    HTTPResponse.read1() は chunked のサイズ行や trailer の処理で内部の recv を
    複数回呼ぶ。外側のループでタイムアウトを設定するだけでは、1 回の read1()
    の途中で総時間上限を超えうるため、生 socket を差し替えて各 recv の前に
    残り時間を反映する。"""

    def __init__(self, sock: Any, deadline: float, io_timeout: float) -> None:
        self._sock = sock
        self._deadline = deadline
        self._io_timeout = io_timeout

    def _arm(self) -> None:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise _ReadTimeout("response read timed out")
        self._sock.settimeout(min(self._io_timeout, remaining))

    def recv_into(self, *args: Any, **kwargs: Any) -> Any:
        self._arm()
        return self._sock.recv_into(*args, **kwargs)

    def recv(self, *args: Any, **kwargs: Any) -> Any:
        self._arm()
        return self._sock.recv(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


class ResponseTooLarge(ValueError):
    """The response body exceeded its configured limit."""


def read_body(response: Any, limit: int, deadline: float,
              timeout: float = TIMEOUT, *, check_length: bool = True,
              read_once_without_read1: bool = False) -> bytes:
    """Read at most limit bytes before a monotonic deadline.

    When the underlying socket cannot be wrapped to set the remaining time
    before each receive, a blocking read can exceed the total deadline.
    """
    raw = getattr(getattr(response, "fp", None), "raw", None)
    original_sock = getattr(raw, "_sock", None)
    wrapped = False
    if original_sock is not None:
        try:
            raw._sock = _DeadlineSocket(original_sock, deadline, timeout)
            wrapped = True
        except (AttributeError, OSError):
            pass
    chunks: List[bytes] = []
    total = 0
    read1 = getattr(response, "read1", None)
    read = read1 or response.read
    single_read = read_once_without_read1 and not read1
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _ReadTimeout("response read timed out")
            _set_sock_timeout(response, min(timeout, remaining))
            try:
                chunk = read(limit + 1 if single_read else READ_CHUNK)
            except socket.timeout as exc:
                raise _ReadTimeout("response read timed out") from exc
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ResponseTooLarge("response too large")
            chunks.append(chunk)
            if single_read:
                break
        # chunked の応答は length が None。Content-Length があるのに宣言長へ
        # 届かず EOF になったら、途中までの JSON を成功にしない。
        expected = getattr(response, "length", None)
        if check_length and isinstance(expected, int) and expected > 0:
            raise http.client.IncompleteRead(b"", expected)
        return b"".join(chunks)
    finally:
        # 読み終わりで接続が閉じられると raw._sock は None になっている
        if wrapped and getattr(raw, "_sock", None) is not None:
            try:
                raw._sock = original_sock
            except (AttributeError, OSError):
                pass


def _read_bounded(response: Any, timeout: float = TIMEOUT,
                  budget: float = READ_BUDGET) -> bytes:
    return read_body(response, READ_LIMIT, time.monotonic() + budget, timeout)


def _json_body(response: Any, timeout: float) -> Any:
    return json.loads(_read_bounded(response, timeout).decode("utf-8"))


def http_get_json(url: str, headers: Dict[str, str], timeout: float = TIMEOUT) -> Any:
    """GET url and return the decoded JSON body (一時的な失敗は 1 回だけやり直す)。"""
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    with _open_with_retry(request, timeout) as response:
        return _json_body(response, timeout)


def http_post_json(url: str, headers: Dict[str, str], body: Dict[str, Any],
                   timeout: float = TIMEOUT) -> Any:
    """POST url with a JSON body and return the decoded JSON response
    (一時的な失敗は 1 回だけやり直す)。"""
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=dict(headers), method="POST")
    with _open_with_retry(request, timeout) as response:
        return _json_body(response, timeout)


# ------------------------------------------------------------ error summary

class ErrorKind(str, Enum):
    """取得失敗の種類。"""

    RELOGIN = "relogin"     # 再ログインが必要 (設定済み認証情報の期限切れ・401/403)
    UNCONFIGURED = "unconfigured"  # 未設定・未ログイン (認証切れではない)
    TRANSIENT = "transient"  # 一時障害 (5xx・接続断・レート制限)。時間をおいて再試行
    PARSE = "parse"         # 応答の解析失敗 (壊れた JSON・想定外の形)
    PERMANENT = "permanent"  # その他の失敗 (設定違い・想定外の例外)


#: error 文字列に付ける短い prefix (英語・空白なし)。status.json を見る側が
#: 文字列の前方一致で種類を判別できるようにする。
ERROR_PREFIX = {
    ErrorKind.RELOGIN: "relogin:",
    ErrorKind.UNCONFIGURED: "unconfigured:",
    ErrorKind.TRANSIENT: "transient:",
    ErrorKind.PARSE: "parse:",
    ErrorKind.PERMANENT: "permanent:",
}


def _classify(exc: BaseException) -> ErrorKind:
    """例外の型と既知の固定文から種類を決める。

    再試行 (_is_retryable) の対象になる一時的な失敗は TRANSIENT に揃える
    (接続のタイムアウト・一時的な接続断・DNS の一時的な失敗)。証明書の
    検証失敗は、やり直しても直らない設定側の問題なので PERMANENT。"""
    if isinstance(exc, (CredentialError, KeychainError)):
        _, kind = _public_diagnostic(str(exc))
        return kind or ErrorKind.RELOGIN
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return ErrorKind.RELOGIN
        if exc.code == 429 or exc.code >= 500:
            return ErrorKind.TRANSIENT
        return ErrorKind.PERMANENT
    if isinstance(exc, urllib.error.URLError):
        # URL 層の失敗は基本もう一度で直る可能性がある (接続拒否・切断・DNS)。
        # ただし証明書・TLS は設定側の問題なので PERMANENT。
        return (ErrorKind.PERMANENT if isinstance(exc.reason, ssl.SSLError)
                else ErrorKind.TRANSIENT)
    # SSLCertVerificationError は OSError と ValueError の両方を継承するので、
    # ValueError (PARSE) より先に判定する。
    if isinstance(exc, ssl.SSLError):
        return ErrorKind.PERMANENT
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError,
                        http.client.IncompleteRead)):
        return ErrorKind.PARSE
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return ErrorKind.PARSE
    return _classify_reason(exc)


def _classify_reason(exc: BaseException) -> ErrorKind:
    """URLError.reason や裸の例外から、接続系の種類を決める。"""
    if isinstance(exc, ssl.SSLError):
        return ErrorKind.PERMANENT  # 証明書・プロトコルの失敗は設定側の問題
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionError)):
        return ErrorKind.TRANSIENT
    if isinstance(exc, socket.gaierror):
        return ErrorKind.TRANSIENT
    return ErrorKind.PERMANENT


#: _short_reason が返す例外クラス名のうち、接続系 (再試行対象) と TLS 系のもの。
#: prefix の無い error 文字列から種類を戻すための表。
_CONNECTION_ERROR_NAMES = (
    "ConnectionResetError", "ConnectionError", "ConnectionRefusedError",
    "ConnectionAbortedError", "BrokenPipeError", "gaierror",
)
_TLS_ERROR_NAMES = ("SSLError", "SSLCertVerificationError")


def classify_error(value: str) -> Optional[ErrorKind]:
    """error 文字列から種類を戻す。

    prefix 付き (describe_error の出力) ならそれを、prefix の無い従来の短い
    reason ("HTTP 401" など) なら内容から推定する。判別できなければ None。
    """
    if not isinstance(value, str):
        return None
    for kind, prefix in ERROR_PREFIX.items():
        if value.startswith(prefix):
            return kind
    head = value.split(" ", 1)[0].upper()
    if head.startswith("HTTP"):
        try:
            code = int(value.split(" ", 1)[1].strip())
        except (IndexError, ValueError):
            return None
        if code in (401, 403):
            return ErrorKind.RELOGIN
        if code == 429 or code >= 500:
            return ErrorKind.TRANSIENT
        return ErrorKind.PERMANENT
    if value in ("timeout", "network error"):
        return ErrorKind.TRANSIENT
    if value in _CONNECTION_ERROR_NAMES:
        return ErrorKind.TRANSIENT
    if value in _TLS_ERROR_NAMES:
        return ErrorKind.PERMANENT
    if value in ("invalid JSON", "IncompleteRead", "ValueError", "KeyError",
                 "TypeError", "UnicodeDecodeError", "JSONDecodeError"):
        return ErrorKind.PARSE
    return None


# 固定の診断文だけを外部向けに再利用する。プロバイダーの例外文や任意の
# 認証エラー文は URL・パス・応答本文を含みうるため、そのまま公開しない。
_PUBLIC_REASONS = {
    ErrorKind.RELOGIN: (
        "providers.unreadable", "providers.malformed",
        "providers.token_expired_run_claude",
        "providers.login_expired_run_grok",
        "providers.opendesign_login_expired",
        "providers.commandcode_login_expired",
        "providers.muse.logged_out",
    ),
    ErrorKind.UNCONFIGURED: (
        "providers.no_credentials", "providers.api_key_not_set",
        "providers.opendesign_login_required", "providers.commandcode_login_required",
        "providers.muse.login_required",
    ),
    ErrorKind.TRANSIENT: (
        "providers.muse_resolve_unavailable", "providers.muse.app_stale",
        "providers.muse.failure",
        "providers.token_expired_refreshing", "providers.login_expired_refreshing",
        "providers.gemini.agy_timeout", "cli.keychain.timeout", "providers.keychain_unavailable",
        "cli.keychain.disabled", "cli.keychain.paused",
    ),
    ErrorKind.PARSE: ("providers.gemini.agy_invalid", "providers.gemini.no_quota"),
    ErrorKind.PERMANENT: (
        "providers.security_unavailable", "cli.keychain.cannot_run",
        "providers.opendesign_bad_api_url", "providers.gemini.agy_missing",
        "providers.gemini.agy_version_old", "providers.gemini.agy_failed",
    ),
}


#: Muse の失敗段階として外部向け診断に載せてよい固定語 (providers/muse.py の
#: FAILURE_STAGES と同じもの + 不明扱いの "unknown")。任意の文字列は秘密を
#: 含みうるので公開せず "unknown" に置き換える。
_MUSE_FAILURE_STAGES = frozenset((
    "page_load", "chunk_probe", "action_id", "fetch_failed", "timeout", "unknown",
))


def _public_diagnostic(value: str) -> Tuple[str, Optional[ErrorKind]]:
    if value == "timeout":
        return value, ErrorKind.TRANSIENT
    for template in translations("cli.keychain.read_failed"):
        before, _, after = template.partition("{rc}")
        if re.fullmatch(re.escape(before) + r"-?[0-9]+" + re.escape(after), value):
            return value, ErrorKind.TRANSIENT
    if value in ("metric not found", "invalid metrics"):  # local /metrics fixed reasons
        return value, ErrorKind.PARSE
    for category, keys in _PUBLIC_REASONS.items():
        if any(value in translations(key) for key in keys):
            return value, category
    # Muse の旧 status にも詳細付き文言が入る。HTTP コードだけを再利用する。
    for template in translations("providers.muse.ingest_error"):
        before, _, after = template.partition("{detail}")
        if value.startswith(before) and value.endswith(after):
            detail = value.removeprefix(before).removesuffix(after)
            if re.fullmatch(r"HTTP [1-5][0-9]{2}", detail):
                return value, classify_error(detail)
            return template.format(detail="invalid response"), ErrorKind.PARSE
    # Muse の取得失敗 (アプリが失敗段階を記録したもの)。固定語の段階だけを
    # 再利用し、それ以外は "unknown" に置き換えて秘密を公開しない。
    for template in translations("providers.muse.failure"):
        before, _, after = template.partition("{stage}")
        if value.startswith(before) and value.endswith(after):
            stage = value.removeprefix(before).removesuffix(after)
            if stage not in _MUSE_FAILURE_STAGES:
                stage = "unknown"
            return template.format(stage=stage), ErrorKind.TRANSIENT
    return value, None


def public_error(value: Any, kind: Any = None) -> Tuple[Optional[str], Optional[str]]:
    """診断用の固定文と失敗種別。旧 status の短い理由も判別する。"""
    if not isinstance(value, str) or not value:
        return None, None
    inferred = classify_error(value)
    if inferred is not None:
        value = value.removeprefix(ERROR_PREFIX[inferred]).strip()
    # 固定文や安全に抽出した HTTP コードを、過去に付けた分類より優先する。
    reason, fixed_kind = _public_diagnostic(value)
    if fixed_kind is not None:
        return reason, fixed_kind.value
    # 一般的な理由では、例外から付けた分類 (TLS を含む network error など) を使う。
    reason = None
    if value in ("network error", "invalid JSON"):
        reason = value
    elif re.fullmatch(r"HTTP [1-5][0-9]{2}", value):
        reason = value
    categories = {entry.value for entry in ErrorKind}
    if not isinstance(kind, str) or kind not in categories:
        kind = inferred.value if inferred is not None else None
    return reason or "Failure details withheld", kind


def _short_reason(exc: BaseException) -> str:
    """Short, secret-free description of a fetch failure.

    従来どおり prefix は付けない (status.json と既存テストの互換のため)。
    種類も一緒に出したいときは describe_error を使う。"""
    if isinstance(exc, (CredentialError, KeychainError)):
        return str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %s" % exc.code
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, urllib.error.URLError):
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            return "timeout"
        return "network error"
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return "invalid JSON"
    if isinstance(exc, ResponseTooLarge):
        return "ValueError"
    return type(exc).__name__  # never embed exception text (may contain secrets)


def describe_error(exc: BaseException) -> str:
    """例外を「種類の prefix + 短い理由」の文字列にする。秘密は含めない。

    例: "transient:HTTP 503", "relogin:HTTP 401", "parse:invalid JSON"。
    _short_reason の出力の前に ERROR_PREFIX を足した形なので、前方一致で
    種類を判別できる。"""
    return ERROR_PREFIX[_classify(exc)] + _short_reason(exc)


def locate_api_key(provider: str, variable: str) -> Tuple[str, str]:
    """Read a provider key without making a network request."""
    keychain_error = None
    try:
        stored = keychain.read_available(provider)
    except keychain.KeychainError as exc:
        stored, keychain_error = None, exc
    if stored:
        note_account_scope(provider, stored)
        return stored, t("providers.detect.keychain", provider=provider)
    value = os.environ.get(variable)
    if value and value.strip():
        value = value.strip()
        note_account_scope(provider, value)
        return value, t("providers.detect.env", variable=variable)
    if keychain_error is not None:
        raise CredentialError(str(keychain_error))
    raise CredentialError(t("providers.api_key_not_set"))


def read_account_key(account: str) -> str:
    """Extra accounts read only their own Keychain item."""
    key = keychain.read_available(account)
    if not key:
        raise CredentialError(t("providers.api_key_not_set"))
    note_account_scope(account, key)
    return key


def detect_api_key(provider: str, name: str, variable: str) -> Detection:
    """Describe whether the provider has a locally available API key."""
    try:
        _, source = locate_api_key(provider, variable)
    except CredentialError as exc:
        return Detection(False, None, str(exc))
    return Detection(True, t("providers.detect.api_key", name=name, source=source))


def finite_number(value: Any) -> float:
    """Parse an API monetary value and reject non-finite or boolean values."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("invalid numeric value")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("invalid numeric value")
    return result
