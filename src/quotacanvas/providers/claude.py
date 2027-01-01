"""Claude: Claude Code の OAuth トークン (login キーチェーン) で利用枠を取得する。

トークンの更新は Claude Code CLI に任せる (自分で OAuth refresh はしない):
- providers.claude.token_refresh = "cli": 期限切れ間近か HTTP 401/403 のとき
  `claude` の対話画面を PTY で短時間だけ開いて `/status` を送り (モデルは呼ばず
  利用枠を使わない)、CLI 自身にキーチェーンへ書き戻させる。画面は _pty_screen で
  再現し、Enter は直前に出力を読み切ってから、打った文字だけの入力欄が 1 行だけ
  桁位置も確かに見えるときだけ送る (制御列や UTF-8 の読みかけがある・画面のどこかに
  "❯ 1. Yes" のような選択肢があるときは送らない)。PTY を使えない・対話画面が確認 (ワーク
  スペース信頼など) を求める・未対応の端末制御が出た・入力欄を確認できないときは、
  許可は与えずに閉じて更新失敗にする (`claude -p` には切り替えない。ただし /status を打ったあとで
  expiresAt が進んでいれば成功)。`run` のあいだだけ有効で、
  30 分に 1 回まで (ただし正常に終わっても expiresAt が進まなかったときは 5 分後に
  再試行し、それが 3 回続いたら 30 分に戻す)。成功したら run ループに反映要求を
  出して取り直させる。fetch はブロックしない。
- "exec": 従来どおり `claude -p` を軽く 1 回実行する (利用枠をわずかに使う)。
- "off": CLI は呼ばない。401/403 は「claude を一度起動してください」のエラー。
- 未設定 (None): run 以外 (once / detect など)。CLI は起動せず "off" と同じ。

API で利用量を読めないときの予備 (値の条件は _claude_fallback):
1. /usage: API が 404/410/426・応答が JSON の object でない・枠が 1 つも無いときだけ、
   "cli" / "exec" なら /status と同じ PTY の仕組みで開いて読む (別スレッドで 10 分に
   1 回まで。/status の更新と同時には走らない)。読めた直後の取り直しでは、失敗した
   API をもう一度呼ばない。画面に無い 5h / weekly は missing_windows にする (見出しごと
   無い 5h は blank_windows にも入れ、契約に無い窓かは cli が履歴で確かめる)。画面の値を
   読んだあとに、API で分かっている同じログインの reset を過ぎた窓も出さない。
2. 利用者がステータスラインから渡した直近の rate_limits: 直前に成功した API と同じ
   ログイン・同じ reset の窓だけを重ね、stale_error を付けた表示の候補にする
   (振り分けには使わせない。CLI は起動しない)。
ログイン情報を読めない・401/403 では予備を使わない。ほかの失敗 (400・429・5xx・接続
失敗・想定外の例外) では、読み取り済みの 1 か 2 があれば使うだけで CLI は起動しない。
"""

from __future__ import annotations

import atexit
import email.message
import fcntl
import json
import logging
import os
import re
import select
import shutil
import stat
import struct
import subprocess
import termios
import threading
import time
import unicodedata
import urllib.error
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from shutil import rmtree
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from ..platform_support import process, security
from ..platform_support.security import (
    SecurityBlocked, SecurityDisabled,
    blocked_kind as _keychain_failure_kind,
    disabled as _keychain_disabled,
)
from ..i18n import t
from ..models import Balance, ProviderUsage, ResetCredit, Window
from ._base import (
    TIMEOUT, USER_AGENT, CredentialError, Detection, Provider,
    _classify, _from_epoch_millis, _parse_iso, _short_reason, finite_number, http_get_json,
)
from . import _claude_fallback, _pty_screen

log = logging.getLogger("quotacanvas.claude")

CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
_ENDPOINT_GONE = (404, 410, 426)

CLI_REFRESH_TIMEOUT = 120.0        # claude -p 1 回の上限 (秒)
CLI_REFRESH_COOLDOWN = 30 * 60.0   # claude -p を起動してよい最小間隔 (秒)
CLI_RETRY_SOON = 5 * 60.0          # exit 0 でも expiresAt が進まなかったときの再試行間隔
CLI_RETRY_SOON_MAX = 3             # 5 分での再試行が続いてよい回数。超えたら 30 分あける
EXPIRY_MARGIN = timedelta(minutes=5)  # これより先に切れるなら先回りで更新する

# キーチェーン読み出しの停止スイッチと失敗の冷却は platform_support.security が
# 1 か所で面倒を見る (読み出し・書き込み・削除のすべてが対象。keychain.py 経由の
# gemini / local も同じ)。冷却は項目ごとなので、ここでは Claude のログイン項目
# だけの状態を CredentialError に読み替える (別 provider の失敗では止まらない)。
KEYCHAIN_DISABLE_ENV = security.DISABLE_ENV  # "1" などで security を起動しない
# Claude Code のログイン項目: service だけで、account は無い。
KEYCHAIN_ITEM = ("Claude Code-credentials", None)

TOKEN_REFRESH_MODES = ("cli", "off", "exec")  # providers.claude.token_refresh の値
_REFRESH_ENABLED = ("cli", "exec")             # CLI を起動してよいモード

# /status の PTY セッション (秒はすべて monotonic)
STATUS_TIMEOUT = 30.0              # セッション全体の上限
STATUS_STARTUP_QUIET = 1.5         # 起動後、入力欄が出て出力がこれだけ止まったら入力してよい
STATUS_INPUT_QUIET = 0.5           # 入力 1 回ごとの画面の落ち着き待ち
STATUS_QUIET = 3.0                 # /status の出力がこれだけ止まったら終了する
STATUS_MIN_HOLD = 5.0              # /status 送信後、認証処理のために最低限開いておく時間
STATUS_EXIT_GRACE = 5.0            # /exit を送ってから強制終了するまで
STATUS_EXIT_CHECK = 0.5            # 出力が無いとき代表の終了を ps で確かめる間隔
STATUS_MAX_OUTPUT = 1024 * 1024    # 読み取る出力の上限 (バイト)
STATUS_ROWS, STATUS_COLS = 50, 160  # PTY の画面サイズ
_ENTER_CHECKS = 3                  # Enter 直前に新しい出力が届いていたとき、待ち直す回数の上限
_STATUS_DIR_NAME = "claude-status"  # /status 用の固定の空ディレクトリ名
USAGE_ROWS = 200                   # /usage の長いパネルが流れて消えない高さ
USAGE_COOLDOWN = _claude_fallback.MAX_AGE.total_seconds()

_TOUCH_OK = "ok"
_TOUCH_FAILED = "failed"
_TOUCH_BLOCKED = "blocked"  # /status を打ったあとで先へ進めなくなった

# 対話画面が人の確認を求めている目印 (空白と制御文字を除いて小文字にした画面と比べる)
_DIALOG_NEEDLES = (
    "trustthefilesinthisfolder", "quicksafetycheck", "readytocodehere",
    "itrustthisfolder", "projectyoucreatedoroneyoutrust", "pressentertocontinue",
    "entertoconfirm", "selectloginmethod", "choosethetextstyle",
)
_ANSI_ESCAPE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)", re.DOTALL)
_INPUT_PREFIX = r"^\s*(?:[│┃|]\s*)?[>❯]"  # 入力欄の行頭 (枠線は任意)
# 空欄や案内文の入った入力欄。"❯ 1. Yes" のような番号付きの選択肢は含めない
_PROMPT_LINE = re.compile(_INPUT_PREFIX + r"(?!\s*\d+\.)(?:\s|$)")
# 選択肢にカーソルが当たっている行 ("❯ 1. Yes")。画面のどこかにあれば Enter で選んでしまう
_CHOICE_LINE = re.compile(_INPUT_PREFIX + r"\s*\d+[.)](?:\s|$)")

# claude 実行ファイルのフォールバック候補 (which("claude") で見つからないとき)。
# LaunchAgent は PATH が最小限なため ~ 配下も明示する。
_CLAUDE_FALLBACKS = process.CLAUDE_PATHS

_refresh_mode: Optional[str] = None        # None = 未設定 (run 以外は触らない)
_cooldown_until: Optional[float] = None    # 次に claude を起動してよい monotonic 時刻
_last_not_found: Optional[float] = None    # 最後に「CLI が見つからない」警告を出した時刻
_last_expiry: Optional[datetime] = None    # 最後にキーチェーンを読んだときの expiresAt
_soon_retries = 0                          # 続けて 5 分再試行にした回数
_refresh_lock = threading.Lock()           # 同時に走る更新スレッドは 1 本まで
_refresh_thread: Optional[threading.Thread] = None
_refresh_started_at: Optional[float] = None  # 更新スレッドの開始時刻 (反映要求の待ちに使う)
_primary_ok_at: Optional[datetime] = None  # API で最後に読めた時刻 (これ以前の予備は使わない)
_usage_sample: Optional[_claude_fallback.Sample] = None  # /usage で読んだ値
_usage_cooldown_until: Optional[float] = None  # 次に /usage を開いてよい monotonic 時刻
_usage_handoff: Optional[str] = None       # このログインの次の取得は、/usage の値があれば API を省く
_api_reading: Optional[Tuple[str, ProviderUsage]] = None  # 窓を読めた直近の (ログイン, API の値)
_api_resets: Optional[Tuple[str, Dict[str, datetime]]] = None  # 直近に分かった (ログイン, 窓ごとの reset)
_api_hold_until: Optional[float] = None  # 予備を返した 429 のあと API を呼ばない期限
# exec の子と /status の画面の子。どちらも process.stop_group で停止を確認するまで
# 手放さない。終了は process.wait_exit / exit_code で見て、回収は process の関数が
# 「グループに生きた構成員が残っていない」と確かめたときだけ行う (未回収のあいだは
# pid / pgid が再利用されないので、更新スレッドと off / atexit の停止処理が並んでも、
# 後から止め直しても他人を巻き込まない)
_child: Optional[subprocess.Popen] = None
_status_child: Optional[subprocess.Popen] = None
# 子の登録 (_track) と off への切り替え (set_token_refresh) を直列にする。持つのは
# 代入と判定のあいだだけで、子を止める (stop_group) のはロックの外。
_child_lock = threading.Lock()


# ----------------------------------------------------------- credentials

# 2026-10 の改称: Max 5x -> Max、Max 20x -> Ultra (キーチェーンは旧名のまま)
_MAX_TIER_NAMES = {"5x": "max", "20x": "ultra"}


def _plan_label(subscription: Optional[str], tier: Optional[str]) -> Optional[str]:
    """subscriptionType と rateLimitTier からプラン名を作る。max / ultra は倍率で
    新しい名前に読み替え ("max" + "default_claude_max_20x" -> "ultra")、
    それ以外は倍率を足す。倍率が読めなければそのまま。"""
    m = re.search(r"_(\d+x)$", str(tier or ""))
    if subscription and m:
        if subscription in ("max", "ultra") and m.group(1) in _MAX_TIER_NAMES:
            return _MAX_TIER_NAMES[m.group(1)]
        return "%s %s" % (subscription, m.group(1))
    return subscription


def _keychain_error(kind: str, *, cooling: bool = False) -> CredentialError:
    """冷却の原因に対応する、秘密を含まないエラー。"""
    if kind == "timeout":
        return CredentialError("timeout")
    if kind == "unavailable" and not cooling:
        return CredentialError(t("providers.security_unavailable"))
    return CredentialError(t("providers.keychain_unavailable"))


def _keychain_off_limits() -> bool:
    """Keychain を読んではいけない状態か (停止スイッチ中・Claude 項目の冷却中)。

    冷却は項目ごとなので、別 provider の項目の失敗では止まらない。このあいだは
    claude CLI も起動しない (CLI 自身がキーチェーンを読みにいくと、同じプロンプト
    や拒否を繰り返すことになるため)。
    """
    return (_keychain_disabled()
            or _keychain_failure_kind(KEYCHAIN_ITEM) is not None)


def _read_keychain_payload() -> Tuple[str, Optional[str], Optional[datetime]]:
    """(access_token, subscription_type, expires_at) from the login keychain item.

    expires_at は claudeAiOauth.expiresAt (epoch ミリ秒) から。無ければ None。
    読めた値は _last_expiry にも記録する (fetch の期限前更新で使う)。前回見た
    値より新しければ、CLI の外で再ログインされたとみなして 5 分再試行の回数を
    数え直す (ログインし直したのに 30 分待たされるのを防ぐ)。

    QUOTA_CANVAS_DISABLE_KEYCHAIN が立っているときは security を起動せずに
    「キーチェーンを利用できない」で失敗する。timeout・アクセス拒否・security の失敗のあとは
    この項目 (Claude Code-credentials) だけ security.FAILURE_COOLDOWN (6 時間。
    壁時計) は再試行しない。項目が無いだけ (rc 44) は冷却しない (ログインし直せば
    すぐ読めるようにする)。判定と冷却は platform_support.security が項目ごとに
    行い、成功したときの解除もそちらが持つ。
    """
    global _last_expiry, _soon_retries
    if _keychain_disabled():
        raise _keychain_error("disabled")
    blocked = _keychain_failure_kind(KEYCHAIN_ITEM)
    if blocked is not None:
        raise _keychain_error(blocked, cooling=True)
    try:
        proc = security.run(
            ["find-generic-password", "-s", KEYCHAIN_ITEM[0], "-w"],
            timeout=TIMEOUT, item=KEYCHAIN_ITEM,
        )
    except SecurityDisabled:  # 判定のあとにスイッチが入った
        raise _keychain_error("disabled") from None
    except SecurityBlocked as exc:  # 別スレッドの失敗で冷却に入った
        raise _keychain_error(exc.kind, cooling=True) from None
    except subprocess.TimeoutExpired:
        raise _keychain_error("timeout") from None
    except OSError:
        raise _keychain_error("unavailable") from None
    if proc.returncode != 0:
        if proc.returncode != 44:
            raise _keychain_error("failed")
        raise CredentialError(t("providers.no_credentials"))
    try:
        data = json.loads(proc.stdout)
        oauth = data.get("claudeAiOauth") or {}
        token = oauth.get("accessToken") or data.get("accessToken")
        subscription = _plan_label(
            oauth.get("subscriptionType") or data.get("subscriptionType"),
            oauth.get("rateLimitTier") or data.get("rateLimitTier"))
        expires_at = _from_epoch_millis(oauth.get("expiresAt"))
    except (json.JSONDecodeError, AttributeError):
        raise CredentialError(t("providers.malformed")) from None
    if not token:
        raise CredentialError(t("providers.no_credentials"))
    if (expires_at is not None and _last_expiry is not None
            and expires_at > _last_expiry):
        _soon_retries = 0  # 外部でログインし直された (期限が進んだ)
    _last_expiry = expires_at
    return token, subscription, expires_at


def _known_expiry() -> Optional[datetime]:
    """最後にキーチェーンを読んだときの expiresAt (不明なら None)。"""
    return _last_expiry


def read_claude_credentials() -> Tuple[str, Optional[str]]:
    """(access_token, subscription_type) from the login keychain item."""
    token, subscription, _ = _read_keychain_payload()
    return token, subscription


# ------------------------------------------------- refresh via Claude CLI

def set_token_refresh(mode: str) -> None:
    """トークン自動更新の設定を反映する ("cli" = CLI の /status で更新させる /
    "exec" = `claude -p` で更新させる / "off" = しない)。

    "off" への切り替えのとき、走っている claude 子プロセスがいれば kill して
    更新スレッドの待ちを解く。切り替えは子の登録 (_track) と同じロックの中で行う
    ので、起動したばかりでまだ登録されていない子も取りこぼさない (off より先に
    登録された子はここで止め、後に登録された子は更新スレッドがすぐ止める)。
    """
    global _refresh_mode
    if mode not in TOKEN_REFRESH_MODES:
        raise ValueError("token_refresh は %s のいずれか" % (TOKEN_REFRESH_MODES,))
    with _child_lock:
        _refresh_mode = mode
    if mode == "off":
        _kill_running_child()  # ロックの外で止める (止めるのに数秒かかりうる)


def _track(proc: subprocess.Popen, *, status: bool) -> bool:
    """起動した子を追跡に登録し、まだ更新を続けてよいか (off でないか) を返す。

    登録と判定は set_token_refresh の切り替えと同じロックの中で行う。False の
    ときは、呼び出し側が待たずにすぐ止めること (追跡には入っているので、止め
    られなくても atexit / 次回起動前の止め直しで拾える)。
    """
    global _child, _status_child
    with _child_lock:
        if status:
            _status_child = proc
        else:
            _child = proc
        return _refresh_mode in _REFRESH_ENABLED


def _forget(proc: subprocess.Popen) -> None:
    """停止を確かめた子を追跡から外す (別の子に入れ替わっていれば触らない)。"""
    global _child, _status_child
    with _child_lock:
        if _child is proc:
            _child = None
        if _status_child is proc:
            _status_child = None


def _kill_running_child() -> None:
    """起動中 (または前回止められなかった) claude 子プロセスがいれば止める。

    終了を確認できたときだけ手放す。確認できないときは残して、atexit の次の
    呼び出しや、次回起動前の _stop_previous_child で再試行する。
    """
    _stop_exec_child()
    _stop_status_child()


def _stop_exec_child() -> bool:
    """exec の子を、そのプロセスグループに残った孫ごと止める。

    process.stop_group が停止を確かめて回収できたときだけ追跡をやめて True。
    更新スレッドが wait_exit で終了を待っている最中に off / atexit から呼ばれても、
    回収は process の関数が _REAP_LOCK の中でだけ行うので pid を取り違えない。
    """
    proc = _child
    if proc is None:
        return True
    if not process.stop_group(proc):
        return False
    _forget(proc)
    return True


def _stop_status_child() -> bool:
    """/status の画面の子を、そのプロセスグループに残った孫ごと止める。

    process.stop_group が「代表のゾンビ以外に誰も残っていない」と確かめて回収
    できたときだけ追跡をやめて True。確かめられなければ (ps を使えないなど)
    子をゾンビのまま持ち続けて False (pgid が他人に再利用されないので、次回の
    止め直しも自分のグループにしか届かない)。
    """
    proc = _status_child
    if proc is None:
        return True
    if not process.stop_group(proc):
        return False
    _forget(proc)
    return True


atexit.register(_kill_running_child)  # 終了時にもみ消し (実行中の claude を残さない)


def _stop_previous_child() -> bool:
    """前回の更新で止められなかった子がまだ生きていれば、もう一度止める。

    終了を確認できたら True。生き残っていれば警告を出して False を返すので、
    呼び出し側は新しい子を起動しない (同じ CLI を並走させない)。
    """
    proc, status = _child, _status_child
    if _stop_exec_child():
        if _stop_status_child():
            return True
        pid = status.pid if status is not None else None
    else:
        pid = proc.pid if proc is not None else None
    log.warning("前回の claude CLI (pid=%s) がまだ終了していない。"
                "並走させないため今回の更新を見送る", pid)
    return False


def _find_claude_cli(search_path: Optional[str] = None) -> Optional[str]:
    """claude 実行ファイルのパス。見つからなければ None。"""
    return process.find_cli("claude", search_path, _CLAUDE_FALLBACKS,
                            which=shutil.which)


def _current_expiry() -> Optional[datetime]:
    """キーチェーンの expiresAt (読めなければ None)。"""
    try:
        return _read_keychain_payload()[2]
    except CredentialError:
        return None


# ------------------------------------------------- /status touch (PTY)

def _screen_text(raw: bytes) -> str:
    """PTY 出力から端末制御と空白を除いて小文字にする (ダイアログの目印探し用)。"""
    text = _ANSI_ESCAPE.sub("", raw.decode("utf-8", "replace"))
    return _squash(text)


def _squash(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isprintable() and not ch.isspace())


def _input_line(command: str) -> "re.Pattern[str]":
    """入力欄に command だけが表示されている行。"""
    return re.compile(_INPUT_PREFIX + r"\s*" + re.escape(command) + r"\s*(?:[│┃|]\s*)?$")


class _PtySession:
    """PTY の親側の読み書き。出力は STATUS_MAX_OUTPUT まで。

    届いた出力はすべて _pty_screen.Screen に流して画面を再現する。代表 (proc) の
    終了は process.exit_code / wait_exit で見る (どちらもグループに生きた構成員が
    残っていないと確かめてからしか回収しないので、回収前に pgid は再利用されない)。
    """

    def __init__(self, fd: int, proc: subprocess.Popen, rows: int = STATUS_ROWS) -> None:
        self.fd = fd
        self.proc = proc
        self.output = bytearray()
        self.screen = _pty_screen.Screen(rows, STATUS_COLS)
        self.deadline = time.monotonic() + STATUS_TIMEOUT
        self.overflow = False
        self._raw_text: Tuple[int, str] = (0, "")  # (調べた出力の長さ, _screen_text)
        self._exit_checked = time.monotonic()  # 最後に代表の終了を ps で確かめた時刻

    def send(self, data: bytes) -> None:
        try:
            os.write(self.fd, data)  # 非ブロッキング。子が読まなくても止まらない
        except OSError:
            pass  # 子の終了や詰まりは settle の終了確認 / timeout で分かる

    def _take(self, chunk: bytes) -> bool:
        """届いた出力を記録して画面に流す (問い合わせには答える)。上限を超えたら False。"""
        self.output.extend(chunk)
        if len(self.output) > STATUS_MAX_OUTPUT:
            self.overflow = True
            return False
        reply = self.screen.feed(chunk)
        if reply:
            self.send(reply)
        return True

    def raw_text(self) -> str:
        if self._raw_text[0] != len(self.output):
            self._raw_text = (len(self.output), _screen_text(bytes(self.output)))
        return self._raw_text[1]

    def has_dialog(self) -> bool:
        """確認を求める画面の目印が、これまでの出力か、いまの画面にあるか。"""
        screen = _squash("".join(text for text, _certain in self.screen.lines()))
        return any(needle in self.raw_text() or needle in screen
                   for needle in _DIALOG_NEEDLES)

    def has_choice(self) -> bool:
        """いまの画面のどこかに、カーソルの当たった選択肢 ("❯ 1. Yes") があるか。"""
        return any(_CHOICE_LINE.search(text) for text, _certain in self.screen.lines())

    def blocked(self) -> bool:
        """画面を信用して先へ進めない (未対応の制御が出た・確認や選択を求めている)。"""
        return (self.screen.unknown is not None or self.has_dialog()
                or self.has_choice())

    def shows(self, line: "re.Pattern[str]", *, only: bool = False) -> bool:
        """いまの画面に、桁位置が確かで line に一致する行があるか。only なら一致する行が
        ちょうど 1 行で、それが確かなときだけ True。"""
        hits = [certain for text, certain in self.screen.lines() if line.search(text)]
        return (len(hits) == 1 and hits[0]) if only else any(hits)

    def _read(self, wait: float) -> Optional[bytes]:
        """届いた出力。まだ無ければ b""、PTY が閉じていれば None。"""
        if not select.select([self.fd], [], [], wait)[0]:
            return b""
        try:
            return os.read(self.fd, 4096) or None
        except BlockingIOError:
            return b""
        except OSError:  # 子が PTY を閉じた (EIO)
            return None

    def _drain(self) -> Optional[bool]:
        """いま届いている出力を待たずに読み切る。新しい出力があれば True、無ければ
        False、PTY が閉じた・上限を超えたら None。"""
        fresh = False
        while True:
            chunk = self._read(0)
            if chunk is None:
                return None
            if not chunk:
                return fresh
            fresh = True
            if not self._take(chunk):
                return None

    def _leader_exited(self) -> bool:
        """代表が終わって回収できたか。ps を起動するので STATUS_EXIT_CHECK 秒に
        1 回だけ確かめる (残った子孫は wait_exit が止める)。"""
        now = time.monotonic()
        if now - self._exit_checked < STATUS_EXIT_CHECK:
            return False
        self._exit_checked = now
        return process.wait_exit(self.proc, 0) is not None

    def _ended(self) -> str:
        """読めなくなった理由: "overflow" か、PTY が閉じたなら代表の終了を待って
        "exited" (待ちきれなければ "timeout")。"""
        if self.overflow:
            return "overflow"
        remaining = max(0.0, self.deadline - time.monotonic())
        return "exited" if process.wait_exit(self.proc, remaining) is not None else "timeout"

    def settle(self, quiet: float, *, min_wait: float = 0.0,
               ready: Optional[Callable[[], bool]] = None) -> Optional[str]:
        """出力が quiet 秒止まり、読み切っても新しい出力が無く、ready があれば真に
        なるまで読む。そうなれば None、そうでなければ "exited" / "timeout" /
        "overflow"。画面に文字があって止まっているのに ready にならないまま上限に
        達したら "unready"。"""
        started = last = time.monotonic()
        while True:
            now = time.monotonic()
            still = now - last >= quiet
            if now >= self.deadline:
                if ready is not None and still and self.raw_text():
                    return "unready"
                return "timeout"
            if still and now - started >= min_wait:
                fresh = self._drain()
                if fresh is None:
                    return self._ended()
                if fresh:  # 止まったと見えたあとに届いていた: 落ち着くまで待ち直す
                    last = time.monotonic()
                    continue
                if ready is None or ready():
                    return None
            chunk = self._read(0.05)
            if chunk:
                if not self._take(chunk):
                    return "overflow"
                last = time.monotonic()
            elif chunk is None:
                return self._ended()
            elif self._leader_exited():
                return "exited"

    def confirm_enter(self, line: "re.Pattern[str]") -> Optional[bool]:
        """Enter を送る直前の確認。出力を読み切り、新しい出力が届いていたか、制御列や
        UTF-8 の 1 文字を読みかけていれば None (落ち着くのを待ち直す)。確認や選択を
        求める画面でも未対応の制御でもなく、line に一致する行が 1 行だけ確かに見える
        ときだけ True、それ以外 (PTY が閉じた等) は False。"""
        fresh = self._drain()
        if fresh is None:
            return False
        if fresh or self.screen.pending:
            return None
        return not self.blocked() and self.shows(line, only=True)


def _give_up(session: _PtySession, typed: bool) -> str:
    """Escape だけ送って (Enter で許可しない) 諦める。"""
    session.send(b"\x1b")
    if session.screen.unknown is not None:
        log.warning("claude の対話画面に未対応の端末制御 (%s) が出たため閉じる",
                    session.screen.unknown)
    else:
        log.warning("claude の対話画面が確認を求めたか入力欄を確認できないため閉じる "
                    "(~/Library/Caches/quota-canvas/%s で claude を一度起動して"
                    "信頼すると使える)", _STATUS_DIR_NAME)
    return _TOUCH_BLOCKED if typed else _TOUCH_FAILED


def _drive_status(session: _PtySession,
                  capture: Optional[Callable[[tuple], None]] = None) -> str:
    """入力欄を待つ → "/status" を入力 → 表示を確かめて Enter → 落ち着いたら /exit。

    Enter は confirm_enter が通ったとき (読み切った直後の画面で、打った文字だけの
    入力欄が 1 行だけ確かに見える) だけ送る。確認ダイアログ・未対応の端末制御が
    出た・入力欄を確認できないときは Escape だけ送る (Enter で許可しない)。モデル
    への質問は送らない。止めるのが "/status" を打つ前なら _TOUCH_FAILED、打った
    あとなら _TOUCH_BLOCKED。

    capture があれば "/status" の代わりに "/usage" を送り、使用率が読める画面で
    落ち着いたら、閉じる前にその値を capture へ渡す。
    """
    command = "/status" if capture is None else "/usage"
    status_line, exit_line = _input_line(command), _input_line("/exit")

    def readings() -> tuple:
        return _claude_fallback.parse_usage_screen(session.screen.lines())

    def ready(line: "re.Pattern[str]", only: bool) -> Callable[[], bool]:
        # 読みかけ (同期出力の途中を含む) のあいだの画面は、入力欄が見えても使わない
        return lambda: session.blocked() or (
            not session.screen.pending and session.shows(line, only=only))

    def enter_ok(line: "re.Pattern[str]") -> bool:
        for _ in range(_ENTER_CHECKS):
            ok = session.confirm_enter(line)
            if ok is not None:
                return ok
            if session.settle(STATUS_INPUT_QUIET, ready=ready(line, True)) is not None:
                return False
        return False

    result_wait = {"quiet": STATUS_QUIET, "min_wait": STATUS_MIN_HOLD}
    if capture is not None:
        result_wait["ready"] = lambda: session.blocked() or (
            not session.screen.pending and bool(readings()))
    steps = (
        (None, {"quiet": STATUS_STARTUP_QUIET, "ready": ready(_PROMPT_LINE, False)}),
        (command.encode(), {"quiet": STATUS_INPUT_QUIET,
                            "ready": ready(status_line, True)}),
        (b"\r", result_wait),
        (b"\x1b", {"quiet": STATUS_INPUT_QUIET}),  # 開いた画面を閉じる
    )
    typed = submitted = False
    for data, wait in steps:
        if data == b"\r" and not enter_ok(status_line):
            return _give_up(session, typed)
        if data is not None:
            session.send(data)
            typed = True
            submitted = submitted or data == b"\r"
        state = session.settle(**wait)
        if state != "overflow" and (state == "unready" or session.blocked()):
            return _give_up(session, typed)
        if state == "exited" and submitted and process.exit_code(session.proc) == 0:
            return _TOUCH_OK
        if state is not None:
            log.warning("claude CLI の %s が完了しなかった (%s)", command, state)
            return _TOUCH_FAILED
        if data == b"\r" and capture is not None and not session.screen.pending:
            capture(readings())
    session.deadline = time.monotonic() + STATUS_EXIT_GRACE
    session.send(b"/exit")
    state = session.settle(STATUS_INPUT_QUIET, ready=ready(exit_line, True))
    if state is None and enter_ok(exit_line):
        session.send(b"\r")
        # 自分で終われるように読み続ける。終わらなければ呼び出し側が強制終了する
        session.settle(STATUS_EXIT_GRACE)
    return _TOUCH_OK


def _prepare_status_dir(refresh_dir: str) -> str:
    """/status を開く固定の空ディレクトリ (refresh_dir と同じ非公開の親の下)。

    固定なのは、利用者が一度だけ自分で信頼できるようにするため (こちらからは
    許可しない)。中身は毎回消し、設定や指示ファイルを読み込ませない。
    """
    path = os.path.join(os.path.dirname(refresh_dir), _STATUS_DIR_NAME)
    os.makedirs(path, mode=0o700, exist_ok=True)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("unsafe Claude status directory")
    os.chmod(path, 0o700)
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                rmtree(entry.path)
            else:
                os.unlink(entry.path)
    return path


def _open_status_pty(rows: int = STATUS_ROWS) -> Tuple[int, int]:
    """(master, slave)。画面サイズを設定し、master は非ブロッキングにする。"""
    master, slave = os.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, STATUS_COLS, 0, 0))
        os.set_blocking(master, False)
    except OSError:
        os.close(master)
        os.close(slave)
        raise
    return master, slave


def _touch_via_status(claude_cli: str, env: Dict[str, str], refresh_dir: str,
                      now: float,
                      capture: Optional[Callable[[tuple], None]] = None) -> str:
    """claude の対話画面を 1 回だけ開いて /status (capture があれば /usage) を送る。
    戻り値は _TOUCH_*。

    子は _status_child で追跡し、最後に process.stop_group でグループごと止める
    (止まったと確かめられなければ子をゾンビのまま追跡し続ける)。
    """
    global _cooldown_until, _usage_cooldown_until
    if _keychain_off_limits():  # CLI 自身にキーチェーンを読ませない (起動前の最終確認)
        log.info("キーチェーンを読めないため claude CLI は起動しない")
        return _TOUCH_FAILED
    rows = STATUS_ROWS
    env = dict(env, TERM="xterm-256color", DISABLE_AUTOUPDATER="1")
    if capture is not None:
        rows = USAGE_ROWS
        env["CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN"] = "1"  # 差分描画で見出しが欠けないように
    try:
        cwd = _prepare_status_dir(refresh_dir)
    except OSError:
        log.warning("claude CLI を起動できなかった")
        return _TOUCH_FAILED
    try:
        master, slave = _open_status_pty(rows)
    except OSError:
        log.warning("PTY を使えないため claude の対話画面を開けない")
        return _TOUCH_FAILED
    proc = None
    try:
        try:
            proc = process.start(
                subprocess.Popen,
                [claude_cli, "--setting-sources", "project", "--strict-mcp-config",
                 "--no-chrome"],  # Chrome 連携の案内が入力欄をふさがないように
                stdin=slave, stdout=slave, stderr=slave, cwd=cwd,
                env=env,
            )
        except OSError:
            log.warning("claude CLI を起動できなかった")
            return _TOUCH_FAILED
        finally:
            os.close(slave)
        enabled = _track(proc, status=True)  # start_new_session なので pgid = pid
        if capture is None:
            _cooldown_until = now + CLI_REFRESH_COOLDOWN
        else:  # /usage は更新の冷却を消費しない
            _usage_cooldown_until = now + USAGE_COOLDOWN
        if not enabled:  # 起動したあいだに off になった: 操作せず finally で止める
            log.info("トークン更新が off になったため claude CLI をすぐ止める")
            return _TOUCH_FAILED
        session = _PtySession(master, proc, rows)
        return _drive_status(session) if capture is None else _drive_status(session, capture)
    finally:
        os.close(master)  # 先に閉じる (未読の出力が残ると終了できないことがある)
        # 親が自分で終了していても、同じグループに残った孫は止める
        if proc is not None and not _stop_status_child():
            log.warning("claude CLI の停止を確認できないため追跡を続ける")


# ------------------------------------------------- refresh

def _run_exec(claude_cli: str, env: Dict[str, str], project_dir: str, now: float) -> bool:
    """`claude -p` を 1 回実行する。exit 0 なら True。

    終了は process.wait_exit で待ち、最後に process.stop_group で残った孫ごと止める
    (proc.wait / poll は呼ばない。回収は process の関数がグループの空を確かめて
    から行うので、off の停止処理と並んでも回収済みの pid へ signal を送らない)。
    停止を確認できない子は _child に残す。起動したあいだに off になっていたら
    待たずにすぐ止める。
    """
    global _cooldown_until
    if _keychain_off_limits():  # CLI 自身にキーチェーンを読ませない (起動前の最終確認)
        log.info("キーチェーンを読めないため claude CLI は起動しない")
        return False
    try:
        proc = process.start(subprocess.Popen,
            [claude_cli, "-p", "ok", "--model", "haiku", "--max-turns", "1",
             "--no-session-persistence", "--setting-sources", "project",
             "--strict-mcp-config", "--disable-slash-commands"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, cwd=project_dir,
            env=env,
        )
    except OSError:
        log.warning("claude CLI を起動できなかった")  # 起動失敗はクールダウンに入れない
        return False
    enabled = _track(proc, status=False)
    _cooldown_until = now + CLI_REFRESH_COOLDOWN
    if not enabled:  # 起動したあいだに off になった: 待たずに止める
        if not _stop_exec_child():
            log.warning("claude CLI の停止を確認できないため追跡を続ける")
        return False
    returncode = process.wait_exit(proc, CLI_REFRESH_TIMEOUT)
    # 終わっていても同じグループに残った孫は止める。確認できない子は _child に残す
    # (atexit / off / 次回起動前の再試行で止める)
    stopped = _stop_exec_child()
    if returncode is None:
        if stopped:
            log.warning("claude CLI が %s 秒で終わらないため強制終了した", CLI_REFRESH_TIMEOUT)
        else:
            log.warning("claude CLI が %s 秒で終わらない。強制終了を確認できないため追跡を続ける",
                        CLI_REFRESH_TIMEOUT)
        return False
    if not stopped:
        log.warning("claude CLI の停止を確認できないため追跡を続ける")
    if returncode != 0:
        log.warning("claude CLI によるトークン更新に失敗した (exit %s)", returncode)
        return False
    return True


def _mark_refreshed() -> bool:
    global _soon_retries
    _soon_retries = 0
    log.info("claude CLI を実行して OAuth トークンを更新した")
    return True


def _confirm_refreshed(before: Optional[datetime], now: float) -> bool:
    """キーチェーンを読み直し、expiresAt が起動前より進んでいれば True。"""
    global _cooldown_until, _soon_retries
    after = _current_expiry()
    if after is None or (before is not None and after <= before):
        # 正常終了でも更新されていない: 期限が切れたあとすぐ再試行できるよう 5 分だけ空ける
        # (続くようなら CLI_RETRY_SOON_MAX 回で 30 分に戻す)
        if _soon_retries < CLI_RETRY_SOON_MAX:
            _soon_retries += 1
            _cooldown_until = now + CLI_RETRY_SOON
        log.warning("claude CLI は終了したがキーチェーンのトークンは更新されなかった")
        return False
    return _mark_refreshed()


def _resolve_cli(now: float) -> Optional[Tuple[str, Dict[str, str]]]:
    """(claude の実行ファイル, 子に渡す環境)。起動できない・してはいけなければ None。"""
    global _last_not_found
    env = process.limited_env()
    claude_cli = _find_claude_cli(env["PATH"])
    if not claude_cli:
        if _last_not_found is None or now - _last_not_found >= CLI_REFRESH_COOLDOWN:
            log.warning("claude CLI が見つからないため起動できない")
            _last_not_found = now
        return None
    if _refresh_mode not in _REFRESH_ENABLED:  # 待っているあいだに off / 未設定になった
        return None
    bindir = os.path.dirname(claude_cli)
    if bindir and bindir not in env["PATH"].split(os.pathsep):
        env["PATH"] = env["PATH"] + os.pathsep + bindir  # 見つけたバイナリの仲間も使えるように
    return claude_cli, env


def _refresh_via_cli() -> bool:
    """(ブロッキング本体) claude CLI を起動し、CLI 自身にトークンを更新させる。

    "cli" は /status だけ (`claude -p` は使わない)、"exec" は `claude -p`。
    成功 = timeout せず正常に終わり、キーチェーンを読み直した expiresAt が起動前より
    進んでいる。クールダウンは「起動できたとき」だけ記録する (見つからない・起動失敗は
    記録しない。ただし「見つからない」警告は 30 分に 1 回)。30 分のところ、正常終了でも
    expiresAt が進まなかったときだけ 5 分にする (CLI は期限前にはまだ更新しないので、
    期限切れ後すぐ再試行できるように)。ただし 5 分の再試行が続くときは
    CLI_RETRY_SOON_MAX 回で 30 分に戻す (ログインが必要な状態で取得のたびに CLI を
    起動し続けない)。成功したら回数を数え直す。
    """
    now = time.monotonic()
    if not _stop_previous_child():  # 前回止められなかった子と並走させない
        return False
    if _keychain_off_limits():
        # 停止スイッチ中・失敗の冷却中は、CLI 自身にキーチェーンを読ませない
        log.info("キーチェーンの読み出しを止めているため claude CLI は起動しない")
        return False
    if _cooldown_until is not None and now < _cooldown_until:
        log.debug("claude CLI でのトークン更新はクールダウン中")
        return False
    resolved = _resolve_cli(now)
    if resolved is None:
        return False
    claude_cli, env = resolved
    before = _current_expiry()
    # 上の読み出し (_current_expiry) 自体が失敗して冷却に入ることがある。また待って
    # いるあいだに停止スイッチが入ることもある。CLI は自分でキーチェーンを読むので、
    # 起動の直前にもう一度確かめる。
    if _keychain_off_limits():
        log.info("キーチェーンを読めないため claude CLI は起動しない")
        return False
    try:
        project_dir = process.claude_refresh_dir()
    except OSError:
        log.warning("claude CLI を起動できなかった")  # 起動失敗はクールダウンに入れない
        return False
    try:
        if _refresh_mode == "exec":  # 枠を使う方法は明示されたときだけ
            return (_run_exec(claude_cli, env, project_dir, now)
                    and _confirm_refreshed(before, now))
        if _refresh_mode != "cli":
            return False
        outcome = _touch_via_status(claude_cli, env, project_dir, now)
        if outcome == _TOUCH_BLOCKED:
            after = _current_expiry()
            return bool(before and after and after > before) and _mark_refreshed()
        return outcome == _TOUCH_OK and _confirm_refreshed(before, now)
    finally:
        rmtree(project_dir, ignore_errors=True)


def _wait_for_refresh_gap(min_gap: float) -> None:
    """run ループの反映要求チェック (REFRESH_MIN_GAP) で捨てられないよう、更新
    スレッドの開始から min_gap + 1 秒経つまで待ってから request_refresh する。
    (time.sleep はテストで差し替え可能なように claude.time 経由で呼ぶ)"""
    started = _refresh_started_at if _refresh_started_at is not None else time.monotonic()
    rest = started + min_gap + 1.0 - time.monotonic()
    if rest > 0:
        time.sleep(rest)


def _refresh_worker() -> None:
    """更新スレッドの本体。fetch をブロックしないよう別スレッドで動く。"""
    if _refresh_mode not in _REFRESH_ENABLED:
        return
    try:
        ok = _refresh_via_cli()
    except Exception as exc:  # スレッドの外へ出さない。メッセージは型名だけ (秘密を含みうるため)
        log.warning("claude CLI によるトークン更新でエラー (%s)", type(exc).__name__)
        return
    if ok:
        _request_refetch("トークンが更新されたので利用量を取り直させる")


def _request_refetch(message: str) -> None:
    """run ループに利用量を取り直させる (子が終わったあとに off になっていたら黙る)。"""
    if _refresh_mode not in _REFRESH_ENABLED:
        return
    try:
        from .. import refresh as refresh_mod  # 循環 import を避けるため関数内で
        _wait_for_refresh_gap(refresh_mod.REFRESH_MIN_GAP)
        refresh_mod.request_refresh()
        log.info(message)
    except OSError as exc:
        log.warning("反映要求ファイルを作成できません (%s)", exc)


def _spawn_refresh_thread() -> bool:
    """トークン更新を daemon スレッドで開始する。既に走っていれば何もしない。"""
    return _spawn_claude_thread(_refresh_worker, "claude-token-refresh")


def _spawn_claude_thread(target: Callable[..., None], name: str, *args: Any) -> bool:
    """claude CLI を使う daemon スレッドを開始する (更新と /usage を合わせて 1 本まで)。"""
    global _refresh_thread, _refresh_started_at
    if _refresh_mode not in _REFRESH_ENABLED:
        return False
    if _keychain_off_limits():
        return False  # キーチェーンを読めないあいだは CLI を起動しない
    with _refresh_lock:
        thread = _refresh_thread
        if thread is not None and thread.is_alive():
            return False  # 同時に 1 本だけ
        _refresh_started_at = time.monotonic()
        thread = threading.Thread(target=target, args=args, name=name, daemon=True)
        _refresh_thread = thread
        thread.start()
        return True


def _expires_soon(expires_at: Optional[datetime], now: datetime) -> bool:
    """expiresAt が分かっていて now + 5 分より前なら True。"""
    if expires_at is None:
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return expires_at <= now + EXPIRY_MARGIN


def ingest_statusline(raw: bytes, now: datetime) -> str:
    """ステータスラインから渡された JSON を、今のログインの値として保存する。

    戻り値は "saved" / "unchanged" / "stale" / "no-data" / "other-login"。
    """
    if any(os.environ.get(key) for key in _claude_fallback.OTHER_LOGIN_ENV):
        return "other-login"
    readings = _claude_fallback.parse_statusline(raw, now)
    if not readings:
        return "no-data"
    return _claude_fallback.record_statusline(
        readings, lambda: _claude_fallback.login_id(read_claude_credentials()[0]), now)


def _current_login() -> Optional[str]:
    try:
        return _claude_fallback.login_id(read_claude_credentials()[0])
    except CredentialError:
        return None


def _probe_usage(login: str) -> bool:
    """(ブロッキング本体) /usage を開いて読む。前後で同じログインなら値を残して True。"""
    global _usage_sample
    now = time.monotonic()
    if not _stop_previous_child() or _keychain_off_limits():
        return False
    resolved = _resolve_cli(now)
    if resolved is None or _current_login() != login or _keychain_off_limits():
        return False
    try:
        project_dir = process.claude_refresh_dir()
    except OSError:
        log.warning("claude CLI を起動できなかった")
        return False
    captured: List[_claude_fallback.Sample] = []

    def capture(readings: tuple) -> None:
        if readings:
            captured.append(_claude_fallback.Sample(
                login, datetime.now(timezone.utc), readings))

    try:
        _touch_via_status(*resolved, project_dir, now, capture)
    finally:
        rmtree(project_dir, ignore_errors=True)
    if not captured or _current_login() != login:
        return False
    _usage_sample = captured[-1]
    return True


def _usage_worker(login: str) -> None:
    if _refresh_mode not in _REFRESH_ENABLED:
        return
    try:
        ok = _probe_usage(login)
    except Exception as exc:  # メッセージは型名だけ (秘密を含みうるため)
        log.warning("claude CLI の /usage でエラー (%s)", type(exc).__name__)
        return
    if ok:
        _request_refetch("/usage で利用量を読めたので表示へ反映させる")


def _spawn_usage_probe(login: str) -> bool:
    if _usage_cooldown_until is not None and time.monotonic() < _usage_cooldown_until:
        return False
    return _spawn_claude_thread(_usage_worker, "claude-usage-probe", login)


def _contract_lacks(login: str, key: str) -> bool:
    """直近に成功した API から、この契約には key の窓が無いと分かるか (週のみのプランなど)。"""
    if _api_reading is None or _api_reading[0] != login:
        return False
    usage = _api_reading[1]
    return key not in usage.missing_windows and all(w.key != key for w in usage.windows)


def _screen_usage(login: str, subscription: Optional[str],
                  now: datetime) -> Optional[ProviderUsage]:
    """読み取り済みの /usage の値。fetched_at は値を読んだ時刻。"""
    resets = _api_resets[1] if _api_resets is not None and _api_resets[0] == login else None
    latest = _usage_sample  # 別スレッドが差し替えるので 1 回だけ読む
    sample = _claude_fallback.usable(latest, login, now, _primary_ok_at, resets)
    if latest is None or sample is None:
        return None
    windows = []
    for key, used, resets_at in sample.windows:
        if key == "5h":
            label, length = t("providers.window.five_hours"), timedelta(hours=5)
        elif key == "weekly":
            label, length = t("providers.window.weekly"), _WEEK
        else:
            label = t("providers.claude.weekly_scoped", model=key[len("weekly_"):].capitalize())
            length = _WEEK
        windows.append(Window("claude", key, label, used, resets_at, length))
    shown = {w.key for w in windows}
    missing = {key: None for key in ("5h", "weekly")
               if key not in shown and not _contract_lacks(login, key)}
    # reset を過ぎて落とした 5h は画面にあったので、契約に無い窓とは言えない
    on_screen = {key for key, _used, _reset in latest.windows}
    name = parse_claude({}, now, subscription)[0]
    return ProviderUsage("claude", name, windows, fetched_at=sample.observed_at,
                         missing_windows=missing,
                         blank_windows=frozenset({"5h"} & missing.keys() - on_screen))


def _statusline_usage(login: str, now: datetime,
                      failure: Exception) -> Optional[ProviderUsage]:
    """直近の API の値にステータスラインの値を重ねた、表示だけの候補。

    stale_error を付けるので振り分けには使われない。fetched_at は API で読めた時刻の
    まま (ステータスラインの値がいつのものかは分からない)。
    """
    if _api_reading is None or _api_reading[0] != login:
        return None
    sample = _claude_fallback.usable(
        _claude_fallback.load_statusline(), login, now, _primary_ok_at)
    if sample is None:
        return None
    usage = _api_reading[1]
    windows = _claude_fallback.overlay(usage.windows, sample)
    if windows is None:
        return None
    return replace(usage, windows=windows, stale_error=_short_reason(failure),
                   error_kind=_classify(failure).value)


def _probe_if_unread(login: str, subscription: Optional[str],
                     now: datetime) -> Optional[ProviderUsage]:
    """/usage の値。無ければ別スレッドで開き始める (今回は None)。"""
    usage = _screen_usage(login, subscription, now)
    if usage is None and not _expires_soon(_known_expiry(), now):
        _spawn_usage_probe(login)
    return usage


def _after_failure(login: str, subscription: Optional[str], now: datetime,
                   failure: Exception, *, probe: bool = False) -> Optional[ProviderUsage]:
    """API が失敗したときの予備。probe は /usage を開いてよい失敗のときだけ True。"""
    global _usage_handoff
    if probe:
        usage = _probe_if_unread(login, subscription, now)
        if usage is None:
            _usage_handoff = login
    else:
        usage = _screen_usage(login, subscription, now)
    return usage or _statusline_usage(login, now, failure)


def _hold_error(seconds: float) -> urllib.error.HTTPError:
    """待機中であることを呼び出し側へ伝える 429 (API は呼んでいない)。"""
    headers = email.message.Message()
    headers["Retry-After"] = str(int(seconds) + 1)
    return urllib.error.HTTPError(CLAUDE_USAGE_URL, 429, "Too Many Requests", headers, None)


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """Claude Code のログイン情報があるか。通信もトークンの読み出し内容も使わない。"""
    try:
        read_claude_credentials()
    except CredentialError as exc:
        return Detection(False, None, str(exc) or t("providers.no_credentials"))
    return Detection(True, t("providers.detect.claude"))


# --------------------------------------------------------------- parser

_FLAT_WEEKLY_WINDOWS = (
    ("seven_day_opus", "weekly_opus", "Opus"),
    ("seven_day_sonnet", "weekly_sonnet", "Sonnet"),
)
# seven_day のキー自体が無い応答だけ、代わりに週の枠 (weekly) として読む欄
# (別の窓は作らない。seven_day があれば値が null や壊れていても使わない)
_WEEKLY_FALLBACK = "seven_day_oauth_apps"
_ROUTINE_KEYS = ("seven_day_routines", "seven_day_claude_routines", "claude_routines",
                 "routines", "routine", "seven_day_cowork", "cowork")
_WEEK = timedelta(days=7)
_MAX_GRANT_RECORDS = 200
_MAX_RESET_CREDITS = 50


def _clean_display_name(value: Any) -> str:
    """表示名から制御文字・書式文字など Unicode の C カテゴリを除く。"""
    return "".join(ch for ch in str(value)
                   if not unicodedata.category(ch).startswith("C")).strip()


def _optional_nonnegative_number(value: Any) -> Optional[float]:
    try:
        number = finite_number(value)
    except (ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _optional_date(value: Any) -> Optional[datetime]:
    try:
        return _parse_iso(value)
    except OverflowError:  # ISO offset can move a boundary date outside datetime's UTC range.
        return None


def _flat_weekly_window(entry: Any, key: str, name: str) -> Optional[Window]:
    if not isinstance(entry, dict):
        return None
    used = _optional_nonnegative_number(entry.get("utilization"))
    if used is None:
        return None
    return Window("claude", key, t("providers.claude.weekly_scoped", model=name),
                  used, _optional_date(entry.get("resets_at")), _WEEK)


def _scoped_weekly_windows(limits: Any) -> List[Window]:
    if not isinstance(limits, list):
        return []
    windows: List[Window] = []
    for limit in limits:
        if not isinstance(limit, dict) or limit.get("kind") != "weekly_scoped":
            continue
        scope = limit.get("scope")
        model = scope.get("model") if isinstance(scope, dict) else None
        name = model.get("display_name") if isinstance(model, dict) else None
        used = limit.get("percent")
        if not isinstance(name, str) or used is None:
            continue
        name = _clean_display_name(name)
        if name:
            windows.append(Window(
                "claude", "weekly_" + name.lower(),
                t("providers.claude.weekly_scoped", model=name),
                finite_number(used), _parse_iso(limit.get("resets_at")), _WEEK,
            ))
    return windows


def parse_claude(data: Dict[str, Any], now: Optional[datetime] = None,
                 subscription_type: Optional[str] = None) -> Tuple[str, List[Window]]:
    """(name, windows) from the Anthropic OAuth usage response."""
    name, windows, _ = _parse_claude_usage(data, subscription_type, strict=True)
    return name, windows


def _parse_claude_usage(data: Dict[str, Any], subscription_type: Optional[str],
                        *, strict: bool = False
                        ) -> Tuple[str, List[Window], Dict[str, Optional[datetime]]]:
    windows: List[Window] = []
    missing: Dict[str, Optional[datetime]] = {}
    weekly_field = "seven_day" if "seven_day" in data else _WEEKLY_FALLBACK
    for field, key, label, length in (
        ("five_hour", "5h", t("providers.window.five_hours"), timedelta(hours=5)),
        (weekly_field, "weekly", t("providers.window.weekly"), _WEEK),
    ):
        if field not in data:
            continue
        entry = data[field] if isinstance(data[field], dict) else {}
        raw = entry.get("utilization")
        # 公開の解析関数では不正な数値を従来どおり拒否する。取得時は他の実測枠を残す。
        used = (finite_number(raw) if strict and field != _WEEKLY_FALLBACK and raw is not None
                else _optional_nonnegative_number(raw))
        reset = _optional_date(entry.get("resets_at"))
        if used is None or used > 100:
            missing[key] = reset
        else:
            windows.append(Window("claude", key, label, used, reset, length))
    scoped = _scoped_weekly_windows(data.get("limits"))
    windows.extend(scoped)
    scoped_keys = {window.key for window in scoped}
    for field, key, model in _FLAT_WEEKLY_WINDOWS:
        if key not in scoped_keys:
            window = _flat_weekly_window(data.get(field), key, model)
            if window is not None:
                windows.append(window)
    if "weekly_routines" not in scoped_keys:
        for field in _ROUTINE_KEYS:
            window = _flat_weekly_window(data.get(field), "weekly_routines", "Routines")
            if window is not None:
                windows.append(window)
                break
    suffix = str(subscription_type or "").strip().capitalize()
    return ("Claude " + suffix).strip(), windows, missing


def _blank_windows(data: Dict[str, Any]) -> FrozenSet[str]:
    """応答に項目はあるが中身がすべて空 (null) の 5h。

    値やキー名が崩れた項目は、契約に無い窓とは言えないので含めない。"""
    if "five_hour" not in data:
        return frozenset()
    entry = data["five_hour"]
    blank = entry is None or (isinstance(entry, dict)
                              and all(value is None for value in entry.values()))
    return frozenset({"5h"}) if blank else frozenset()


def _parse_reset_credits(entry: Any, now: datetime) -> List[ResetCredit]:
    if not isinstance(entry, dict) or entry.get("eligible") is not True:
        return []
    grants = entry.get("grants")
    if not isinstance(grants, list) or len(grants) > _MAX_GRANT_RECORDS:
        return []
    credits: List[ResetCredit] = []
    for grant in grants:
        if not isinstance(grant, dict) or grant.get("paused") is not False:
            continue
        count = grant.get("resets_left")
        total = grant.get("resets_total")
        if type(count) is not int or count <= 0:
            continue
        if total is not None and (type(total) is not int or total < count):
            continue
        start, end = grant.get("starts_at"), grant.get("ends_at")
        starts_at, ends_at = _optional_date(start), _optional_date(end)
        if start is not None and (starts_at is None or starts_at > now):
            continue
        if end is not None and (ends_at is None or ends_at <= now):
            continue
        if count > _MAX_RESET_CREDITS - len(credits):
            return []
        credits.extend(ResetCredit(t("providers.reset_credit"), starts_at, ends_at)
                       for _ in range(count))
    far = datetime.max.replace(tzinfo=timezone.utc)
    credits.sort(key=lambda credit: credit.expires_at or far)
    return credits


def _extra_usage_balance(entry: Any) -> Optional[Balance]:
    if not isinstance(entry, dict) or entry.get("is_enabled") is not True:
        return None
    used = _optional_nonnegative_number(entry.get("used_credits"))
    if used is None:
        return None
    currency = entry.get("currency")
    if currency is not None and not isinstance(currency, str):
        return None
    currency = (currency or "").strip() or "USD"
    if not re.fullmatch(r"[A-Za-z]{3}", currency):
        return None
    # The OAuth API reports extra usage in minor currency units.
    return Balance(currency.upper(), used / 100, t("providers.monthly_usage"))


def _cloud_credits_balance(entry: Any, now: datetime) -> Optional[Balance]:
    if not isinstance(entry, dict):
        return None
    expires = entry.get("resets_at")
    if expires is not None:
        expires_at = _optional_date(expires)
        if expires_at is None or expires_at <= now:
            return None
    reason = entry.get("locked_reason")
    if reason is not None and (not isinstance(reason, str) or reason.strip()):
        return None
    limit = _optional_nonnegative_number(entry.get("limit_dollars"))
    if limit is None or limit <= 0:
        return None
    raw_used, raw_remaining = entry.get("used_dollars"), entry.get("remaining_dollars")
    used = _optional_nonnegative_number(raw_used)
    remaining = _optional_nonnegative_number(raw_remaining)
    if raw_used is not None and (used is None or used > limit):
        return None
    if raw_remaining is not None and (remaining is None or remaining > limit):
        return None
    if remaining is None:
        if used is None:
            return None
        remaining = limit - used
    return Balance("USD", remaining, "Cloud credits")


# ---------------------------------------------------------------- fetch

def _get_usage(token: str, subscription: Optional[str], now: datetime) -> ProviderUsage:
    data = http_get_json(CLAUDE_USAGE_URL, {
        "Authorization": "Bearer " + token,
        "anthropic-beta": "oauth-2025-04-20",
        "User-Agent": USER_AGENT,
    })
    if not isinstance(data, dict):
        raise json.JSONDecodeError("usage response is not an object", "", 0)
    name, windows, missing = _parse_claude_usage(data, subscription)
    observed_at = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    balances = [_extra_usage_balance(data.get("extra_usage")),
                _cloud_credits_balance(data.get("iguana_necktie"), observed_at)]
    balances = [balance for balance in balances if balance is not None]
    return ProviderUsage(
        "claude", name, windows,
        error=None if windows or balances or missing else "Claude: no quota data",
        fetched_at=now,
        reset_credits=_parse_reset_credits(data.get("cedar_ember"), observed_at),
        balances=balances,
        missing_windows=missing,
        blank_windows=_blank_windows(data),
    )


def fetch(now: datetime) -> ProviderUsage:
    global _primary_ok_at, _api_hold_until, _api_reading, _api_resets, _usage_handoff
    token, subscription = read_claude_credentials()
    login = _claude_fallback.login_id(token)
    observed_at = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    if _refresh_mode in _REFRESH_ENABLED and _expires_soon(_known_expiry(), now):
        # 期限切れ間近: バックグラウンドで更新を開始し、今あるトークンでそのまま取得
        _spawn_refresh_thread()
    if _api_hold_until is not None:
        remaining = _api_hold_until - time.monotonic()
        if remaining > 0:
            held = _hold_error(remaining)
            usage = _after_failure(login, subscription, observed_at, held)
            if usage is None:
                raise held
            return usage
        _api_hold_until = None
    if _usage_handoff == login:
        usage = _screen_usage(login, subscription, observed_at)
        if usage is not None:
            _usage_handoff = None
            return usage
    try:
        usage = _get_usage(token, subscription, now)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            if _refresh_mode not in _REFRESH_ENABLED:  # "off" と未設定 (run 以外) は CLI を起動しない
                raise CredentialError(t("providers.token_expired_run_claude")) from None
            _spawn_refresh_thread()  # 更新はバックグラウンドで。成功したら取り直される
            raise CredentialError(t("providers.token_expired_refreshing")) from None
        fallback = _after_failure(login, subscription, observed_at, exc,
                                  probe=exc.code in _ENDPOINT_GONE)
        if fallback is None:
            raise
        if exc.code == 429:
            # 成功として返すと呼び出し側の待機が解けるので、ここで代わりに待つ
            from . import _retry_after_seconds  # 循環 import を避けるため関数内で
            wait = _retry_after_seconds(exc, now) or 300.0
            _api_hold_until = time.monotonic() + min(max(wait, 120.0), 3600.0)
        return fallback
    except Exception as exc:
        malformed = isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError))
        fallback = _after_failure(login, subscription, observed_at, exc, probe=malformed)
        if fallback is None:
            raise
        return fallback
    _usage_handoff = None
    if usage.windows:
        _primary_ok_at = observed_at
        _api_reading = (login, usage)
        resets = {**usage.missing_windows, **{w.key: w.resets_at for w in usage.windows}}
        _api_resets = (login, {key: at for key, at in resets.items() if at is not None})
        return usage
    _api_reading = None  # 枠の無い応答のあとは、以前の契約の値を使わない
    fallback = _probe_if_unread(login, subscription, observed_at)
    if fallback is None:
        return usage
    shown = {w.key for w in fallback.windows}
    missing = {key: reset
               for key, reset in {**fallback.missing_windows, **usage.missing_windows}.items()
               if key not in shown}
    # API の 5h が空ではなく崩れていたときは、画面に無くても契約に無い窓とはみなさない
    blank = fallback.blank_windows - (usage.missing_windows.keys() - usage.blank_windows)
    return replace(usage, windows=fallback.windows, missing_windows=missing, error=None,
                   blank_windows=blank, fetched_at=fallback.fetched_at)


PROVIDER = Provider(
    id="claude", name="Claude", needs_key=False, detect=detect, fetch=fetch,
)
