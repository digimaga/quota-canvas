"""Gemini: Antigravity CLI (agy) で Google AI Ultra などの利用枠を取得する。

1.5.22 以上では `agy usage --json`、それ未満では `agy -p "/usage" --output-format json` で枠の残量を
1 つの JSON で返す (stdout。stderr にはログが出ることがある)。窓のバケットは
グループ名ではなく bucket の id で識別する (名前は将来変わりうる。未知の id
は無視):
- gemini-weekly / gemini-5h: Gemini 本体の週間 / 5 時間枠
- gemini-<モデル名>-wtu-weekly: モデル別の週間枠 (Argon の実応答で確認済みの
  形)。現在の Ultra の /usage では返らないが、プランや時期によって返る
  可能性があるため、同じ形の id は引き続き動的に拾う (Pro では Hydrogen は
  Gemini 3.8 Flash と同じ「Gemini Models」グループ (gemini-weekly /
  gemini-5h) に含まれ別枠は無い)
- 3p-weekly / 3p-5h: Antigravity 経由で使える Claude / GPT の週間 / 5 時間枠
  (Ultra では reset_time が null で返ることがある)
トークンの更新は agy 自身が行う (ここではリフレッシュしない)。

プラン名 (例 "Google AI Ultra") だけは従来どおりキーチェーンのアクセストークン
(service "gemini" / account "antigravity") で Antigravity が使っている
`v1internal:loadCodeAssist` を叩いて取る。paidTier を優先し、無ければ
currentTier の名前を使う。ここは補助なので、失敗しても
カード全体は失敗にしない (名前は "Gemini" になる)。

providers.gemini.token_refresh は過去の設定ファイルとの互換で受け付けるだけ
(トークンの更新は agy が行う)。"off" への切り替えと終了時 (atexit) には、
走っている agy を killpg で止め直す (claude / grok / codex と同じ形)。

/usage を走らせる前に `agy --version` で版を確かめ、1.1.11 未満や読めない版なら
/usage を実行しない (古い版はスラッシュコマンド指定をモデルへのプロンプトに
変えてしまうことがある)。実行時は一時ディレクトリに失敗する open / xdg-open の
スタブを置き、PATH の先頭と BROWSER をそこへ向ける (認証切れのときに agy が
ブラウザを開かないようにする。agy は print 実行でも PATH から起動する)。
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .. import keychain
from ..platform_support import process
from ..i18n import t
from ..models import ProviderUsage, Window
from ._base import (
    CredentialError, Detection, Provider, _parse_iso, finite_number,
    http_post_json,
)

log = logging.getLogger("quotacanvas.gemini")

# プラン名を取るだけの API (非公開なので形が変わりうる)。失敗しても構わない。
LOAD_CODE_ASSIST_URL = "https://daily-cloudcode-pa.googleapis.com/v1internal:loadCodeAssist"
KEYCHAIN_SERVICE = "gemini"
KEYCHAIN_ACCOUNT = "antigravity"
_KEYCHAIN_PREFIX = "go-keyring-base64:"
# loadCodeAssist は User-Agent が quota-canvas のままだと応答が欠けるので
# Antigravity 本体と同じ値を名乗る。
API_USER_AGENT = "antigravity"

USAGE_TIMEOUT = 30.0                 # agy /usage 1 回の上限 (秒)
VERSION_TIMEOUT = 3.0                # agy --version の上限 (秒)
PRINT_TIMEOUT = "90s"                # agy 自身に渡す印刷モードの上限
# /usage を使える最小の版。これより古い版は、スラッシュコマンド指定をモデルへの
# プロンプトに変えてしまうことがある (版が読めないときも実行しない)。
MIN_USAGE_VERSION = (1, 1, 11)
JSON_USAGE_VERSION = (1, 5, 22)
# agy が認証切れのときにブラウザを開かないよう、PATH 先頭に置く失敗スタブ。
BROWSER_STUBS = ("open", "xdg-open")
# stdout はこのバイト数までしか読まない (壊れた応答でメモリを食い尽くさない)。
MAX_OUTPUT = 1024 * 1024
_PLAN_TTL = 6 * 3600.0               # プラン名のキャッシュを取り直す間隔 (秒)

# 互換: providers.gemini.token_refresh は受け付けるが使わない (トークンの更新は
# agy 自身が行う)。既存の設定ファイルが読めなくならないよう値の検査だけする。
TOKEN_REFRESH_MODES = ("cli", "off")

# agy の場所は設定で変えられない (定数)。見つからないときだけ which("agy") を見る。
AGY_PATH = process.AGY_PATH

# (bucket id, 窓 key, ラベルの文言キー, 固定ラベル, 窓の長さ秒)。
# 文言キー (t() で解決) か固定ラベルのどちらかを使う。この並びがカードの
# 表示順で、メイン窓は weekly (最長・週間を優先する描画側の規則で自動選択)。
_BUCKETS_BEFORE_MODELS: Tuple[Tuple[str, str, Optional[str], Optional[str], int], ...] = (
    ("gemini-weekly", "weekly", "providers.window.weekly", None, 7 * 86400),
    ("gemini-5h", "5h", "providers.window.five_hours", None, 5 * 3600),
)
_BUCKETS_AFTER_MODELS: Tuple[Tuple[str, str, Optional[str], Optional[str], int], ...] = (
    ("3p-weekly", "claude", "providers.gemini.claude_window", None, 7 * 86400),
    ("3p-5h", "claude_5h", "providers.gemini.claude_5h_window", None, 5 * 3600),
)

# モデル別の週間枠。bucket id は "gemini-<モデル名>-wtu-weekly" の形
# (Argon の実応答で確認済み)。現在の Ultra の /usage では返らないが、
# プランや時期によって返る可能性があるため同じ形の id は動的に拾う。
# モデルが増えても id が同じ形なら、コードを変えずに窓として拾えるよう、
# 名前は決め打ちにしない。並びは下の既知のモデル順、未知のモデルはその後ろ
# (応答に出た順)。
# 窓 key = モデル名 (小文字)、ラベル = 先頭だけ大文字 ("Carbon" など)。
# カードの表示順は 週間・5 時間より後・Claude / GPT より前 (サブ窓は 3 行までなので、
# 5 時間枠を押し出さないようにする)。
_MODEL_BUCKET_RE = re.compile(r"^gemini-([a-z][a-z0-9]*)-wtu-weekly$")
_MODEL_ORDER: Tuple[str, ...] = ("argon", "carbon", "hydrogen")
# 窓 key が他の窓と衝突しないための予約 (モデル名がこれと同じなら無視する)。
_RESERVED_KEYS = frozenset(
    key for _bid, key, _m, _l, _s in _BUCKETS_BEFORE_MODELS + _BUCKETS_AFTER_MODELS)


# ------------------------------------------------------------- compat 設定

def set_token_refresh(mode: str) -> None:
    """(互換) providers.gemini.token_refresh の値の検査だけする。

    トークンの更新は agy 自身が行うため、この設定で quota-canvas 側はトークン
    を扱わない。既存の設定ファイルや cli 側の呼び出しが壊れないように、値の
    組み合わせの確認だけ残す。"off" への切り替えのときは、走っている (または
    前回止められなかった) agy がいれば killpg する。
    """
    if mode not in TOKEN_REFRESH_MODES:
        raise ValueError("token_refresh は %s のいずれか" % (TOKEN_REFRESH_MODES,))
    if mode == "off":
        _kill_running_child()


# ----------------------------------------------------------- credentials
# (プラン名の取得専用。枠の取得には使わない)

def _read_entry(now: Optional[datetime] = None) -> Tuple[str, Optional[datetime]]:
    """(access token, expiry) from the keychain item gemini/antigravity.

    項目が無い・形が違うときは CredentialError。Keychain を一時的に読めないときも CredentialError だが、文言は未ログインと区別する。
    """
    try:
        raw = keychain.read_available(KEYCHAIN_ACCOUNT, service=KEYCHAIN_SERVICE)
    except keychain.KeychainError as exc:
        raise CredentialError(str(exc)) from None
    if raw is None:
        raise CredentialError(t("providers.no_credentials"))
    if not raw.startswith(_KEYCHAIN_PREFIX):
        raise CredentialError(t("providers.malformed"))
    try:
        payload = json.loads(base64.b64decode(raw[len(_KEYCHAIN_PREFIX):]).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise CredentialError(t("providers.malformed")) from None
    token_obj = payload.get("token") if isinstance(payload, dict) else None
    token = token_obj.get("access_token") if isinstance(token_obj, dict) else None
    if not isinstance(token, str) or not token:
        raise CredentialError(t("providers.malformed"))
    return token, _parse_iso(token_obj.get("expiry"))


def _api_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "User-Agent": API_USER_AGENT,
    }


# --------------------------------------------------------------- agy 実行

def _find_agy(search_path: Optional[str] = None) -> Optional[str]:
    """agy 実行ファイルのパス。定数の場所になければ which("agy") で探す。"""
    return process.find_cli("agy", search_path, (AGY_PATH,),
                            candidates_first=True, which=shutil.which)


# 停止を確認できなかった agy (次回起動前に止め直す)。fetch は常駐ループから
# 直列に呼ばれるので、同時に起動する agy は 1 つだけ。止められなかった子を
# 手放さず追跡することで、次の取得で 2 つ目を並走させない。
# 子は回収せずに持ち続ける (process.stop_group だけが回収する。回収前の pid は
# 再利用されないので、止め直しの killpg が無関係なプロセスに届かない)。
_child: Optional[subprocess.Popen] = None
# 停止を確認できなかったために残したブラウザ遮断スタブ (子を止められたら消す)。
_kept_stub_dirs: List[str] = []


def _release_child() -> None:
    """停止を確認できた子の追跡と、そのために残したスタブを片付ける。"""
    global _child
    _child = None
    while _kept_stub_dirs:
        shutil.rmtree(_kept_stub_dirs.pop(), ignore_errors=True)


def _stop_previous_child() -> bool:
    """前回の取得で止められなかった agy のグループを、もう一度止める。

    停止を確認できたら True。確認できなければ警告を出して False を返すので、
    呼び出し側は新しい agy を起動しない (並走させない)。
    """
    proc = _child
    if proc is None or process.stop_group(proc):
        _release_child()
        return True
    log.warning("前回の agy (pid=%s) がまだ終了していない。"
                "並走させないため今回の取得を見送る", proc.pid)
    return False


def _kill_running_child() -> None:
    """起動中 (または前回止められなかった) agy がいれば、グループごと止める。

    停止を確認できたときだけ _child を手放す。確認できないときは残して、
    atexit の次の呼び出しや、次回取得前の _stop_previous_child で再試行する。
    """
    proc = _child
    if proc is not None and process.stop_group(proc):
        _release_child()


atexit.register(_kill_running_child)  # 終了時にもみ消し (実行中の agy を残さない)


class _UnconfirmedStop(CredentialError):
    """子孫の停止を確認できなかった。

    読み取り中の例外と重なってもこちらを上げる (元の例外は __cause__ に残る)。
    _agy_usage は子が _child に残っていればブラウザ遮断スタブを消さずに失敗にする
    (生きた子孫が本物の open に到達しないため)。呼び出し側の見え方は
    CredentialError と同じ。
    """


def _run_agy(argv: List[str], env: Dict[str, str],
             timeout: float) -> bytes:
    """agy を独自のプロセスグループで起動し、stdout を返す。

    stdout は MAX_OUTPUT バイトまでしか読まない (壊れた応答でメモリを貯めない)。
    成功・timeout・例外のいずれでも、呼び出し側へ戻る前にプロセスグループごと
    SIGKILL し、残った子孫が居ないことを確認する (agy が置いていった子が
    ブラウザ遮断スタブの削除後に `open` を呼べないようにする)。timeout を過ぎたら
    os.killpg でグループごと SIGKILL してから時間切れのエラーにする。停止を
    確認できない子は _child に残し、次の取得で起動前に止め直す。
    """
    global _child
    try:
        proc = process.start(subprocess.Popen,
            argv,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=tempfile.gettempdir(),  # agy にカレントディレクトリを触らせない
            env=env,
        )
    except OSError:
        raise CredentialError(t("providers.gemini.agy_failed")) from None
    _child = proc
    stdout, timed_out, overflow = b"", False, False
    error: Optional[BaseException] = None
    stopped = False
    try:
        stdout, timed_out, overflow = process.read_bounded(
            proc, timeout=timeout, limit=MAX_OUTPUT)
    except BaseException as exc:  # noqa: BLE001 - どの失敗でもグループは止める
        error = exc
    finally:
        stream = getattr(proc, "stdout", None)
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()  # fd を残さない (読み終えた or 途中で止めた)
        stopped = process.stop_group(proc)
        if stopped:
            _child = None
    if not stopped and (error is None or isinstance(error, Exception)):
        # 子孫を止められたか確認できない: 読み取りの例外より停止の結果を優先する
        # (元の例外は原因に残す)。/usage の結果は成功にせず、追跡は _child に残し、
        # ブラウザ遮断スタブも消さずに次の取得で止め直す
        raise _UnconfirmedStop(t("providers.gemini.agy_timeout") if timed_out
                               else t("providers.gemini.agy_failed")) from error
    if error is not None:
        raise error  # 割り込みなどはそのまま (スタブは _agy_usage が _child を見て残す)
    if timed_out:
        raise CredentialError(t("providers.gemini.agy_timeout"))
    if overflow:
        raise CredentialError(t("providers.gemini.agy_invalid"))
    return stdout or b""


def _parse_version(text: str) -> Optional[Tuple[int, int, int]]:
    """`agy --version` の出力を (major, minor, patch) にする。

    `1.5.19` のような素の major.minor.patch だけを受け付ける。それ以外
    (接尾辞つき・複数行・全角数字など) は版が読めないものとして None。
    数字は ASCII の 0-9 だけに限る (`\\d` は全角 `１` も拾い、int() も通すため)。
    """
    version = text.strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        return None
    major, minor, patch = version.split(".")
    return int(major), int(minor), int(patch)


def _agy_version(agy: str, env: Dict[str, str]) -> Optional[Tuple[int, int, int]]:
    """agy の版。読めない・時間切れのときは None (/usage は実行しない)。

    版の確認にも /usage と同じ安全策 (timeout + killpg + 並走防止) を使う。
    """
    output = _run_agy([agy, "--version"], env, VERSION_TIMEOUT)
    return _parse_version(output.decode("utf-8", "replace"))


def _agy_usage(timeout: float = USAGE_TIMEOUT) -> Dict[str, Any]:
    """版に応じて `agy usage --json` または従来の /usage を一度実行する。

    実行前に `agy --version` で版を確かめ、1.1.11 未満・不明なら /usage を
    実行しない (古い版はスラッシュコマンド指定をモデルへのプロンプトに変えて
    しまうことがある)。実行時は一時ディレクトリに失敗する open / xdg-open の
    スタブを置き、PATH の先頭と BROWSER をそこへ向ける (認証切れで agy が
    ブラウザを開かないようにする)。

    agy はトークンの更新を自分で行う (ここではリフレッシュしない)。子は独自の
    プロセスグループ (start_new_session) で起動し、timeout を過ぎたら
    os.killpg でグループごと SIGKILL してから時間切れのエラーにする (claude.py
    の CLI 実行と同じ形)。stderr にはログが出ることがあるので無視する。
    agy 無し・版が古い/不明・status が SUCCESS 以外・形が違う応答は
    CredentialError (メッセージは秘密を含まない)。
    """
    if not _stop_previous_child():  # 前回の子と並走させない
        raise CredentialError(t("providers.gemini.agy_timeout"))
    env = process.limited_env()
    agy = _find_agy(env["PATH"])
    if not agy:
        raise CredentialError(t("providers.gemini.agy_missing"))
    version = _agy_version(agy, env)
    if version is None or version < MIN_USAGE_VERSION:
        log.info("agy の版が /usage に足りない (version=%r)。/usage は実行しない",
                 version)
        raise CredentialError(t("providers.gemini.agy_version_old"))
    with process.browser_block_dir(BROWSER_STUBS) as stub_dir:
        child_env = dict(env)
        child_env["PATH"] = stub_dir + os.pathsep + env.get("PATH", "")
        child_env["BROWSER"] = os.path.join(stub_dir, "open")
        try:
            argv = ([agy, "usage", "--json"] if version >= JSON_USAGE_VERSION else
                    [agy, "-p", "/usage", "--output-format", "json",
                     "--print-timeout", PRINT_TIMEOUT])
            stdout = _run_agy(argv, child_env, timeout)
        except BaseException:
            if _child is not None:
                # 子孫を止められたか確認できない (_child に残っている): スタブを
                # 消すと本物の open に到達しうるので残し、次の取得の前に止め直す
                # (止められたら消す)。例外はそのまま上げる (原因の例外も残る)
                with contextlib.suppress(AttributeError):
                    stub_dir.preserve = True
                    _kept_stub_dirs.append(str(stub_dir))
            raise
    try:
        data = json.loads(stdout.decode("utf-8", "replace"))
    except ValueError:
        raise CredentialError(t("providers.gemini.agy_invalid")) from None
    if not isinstance(data, dict):
        raise CredentialError(t("providers.gemini.agy_invalid"))
    if "status" in data and data["status"] != "SUCCESS":
        log.info("agy /usage が成功しなかった")
        raise CredentialError(t("providers.gemini.agy_failed")) from None
    command = data.get("command")
    if "command" in data and (not isinstance(command, dict) or "status" not in data):
        raise CredentialError(t("providers.gemini.agy_invalid"))
    payload = command.get("data") if isinstance(command, dict) else data
    if (isinstance(payload, dict) and
            (payload.get("disabled") is True or
             ("status" in payload and payload["status"] != "SUCCESS"))):
        raise CredentialError(t("providers.gemini.agy_failed"))
    if not isinstance(payload, dict) or not isinstance(payload.get("groups"), list):
        raise CredentialError(t("providers.gemini.agy_invalid"))
    return payload


# ------------------------------------------------------------- detection

def detect() -> Detection:
    """Antigravity CLI (agy) があるか。/usage は実行しない (利用枠の取得は
    fetch の 1 回に任せる)。"""
    if _find_agy() is None:
        return Detection(False, None, t("providers.gemini.agy_missing"))
    return Detection(True, t("providers.detect.gemini"))


# --------------------------------------------------------------- parser

def _tier_name(assist: Dict[str, Any], key: str) -> Optional[str]:
    """assist 応答の <key> (paidTier / currentTier) からプラン名を取る。"""
    tier = assist.get(key)
    if not isinstance(tier, dict):
        return None
    name = tier.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip()


def _remaining_fraction(value: Any) -> Any:
    """入れ子の残量から数値を探す。無効な枝の値は採用しない。"""
    if not isinstance(value, dict) or value.get("disabled") is True:
        return None
    if "status" in value and value["status"] != "SUCCESS":
        return None
    for key in ("remaining_fraction", "remainingFraction"):
        if key in value:
            return value[key]
    for key in ("remaining", "quota", "extra"):
        child = value.get(key)
        if isinstance(child, dict):
            result = _remaining_fraction(child)
            if result is not None:
                return result
    return None


def parse_usage(payload: Dict[str, Any]) -> List[Window]:
    """窓のリスト (指定順) from the agy /usage command.data。

    バケットは id で識別する (グループ名・バケット名は将来変わりうる)。
    未知の id、remaining_fraction が数値でないバケットは無視する。数値でも
    NaN / inf は壊れた応答として ValueError。使用率 =
    (1 - remaining_fraction) * 100、リセット時刻 = reset_time。
    """
    buckets: Dict[str, Dict[str, Any]] = {}
    groups = payload.get("groups") if isinstance(payload, dict) else None
    for group in groups or []:
        if (not isinstance(group, dict) or group.get("disabled") is True or
                ("status" in group and group["status"] != "SUCCESS")):
            continue
        for bucket in group.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            bid = bucket.get("id")
            if isinstance(bid, str) and bid not in buckets:
                buckets[bid] = bucket

    # モデル別の週間枠 (id が gemini-<名前>-wtu-weekly の形のもの) を集める。
    models: List[Tuple[str, str]] = []  # (モデル名, bucket id)
    for bid in buckets:
        match = _MODEL_BUCKET_RE.match(bid)
        if match and match.group(1) not in _RESERVED_KEYS:
            models.append((match.group(1), bid))
    models.sort(key=lambda m: (_MODEL_ORDER.index(m[0])
                               if m[0] in _MODEL_ORDER else len(_MODEL_ORDER)))
    model_buckets = tuple((bid, name, None, name.capitalize(), 7 * 86400)
                          for name, bid in models)

    windows: List[Window] = []
    for bid, key, msg_key, literal, seconds in (
            _BUCKETS_BEFORE_MODELS + model_buckets + _BUCKETS_AFTER_MODELS):
        bucket = buckets.get(bid)
        if bucket is None:
            continue  # 未知の id ではなく、この環境では出てこないバケット
        remaining = _remaining_fraction(bucket)
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
            continue
        remaining = finite_number(remaining)  # NaN / inf はクランプの前に弾く
        used = max(0.0, min(100.0, (1.0 - remaining) * 100.0))
        label = t(msg_key) if msg_key else (literal or key)
        windows.append(Window("gemini", key, label, used,
                              _parse_iso(bucket.get("reset_time", bucket.get("resetTime"))),
                              timedelta(seconds=seconds)))
    return windows


# ---------------------------------------------------------------- fetch

# プラン名のキャッシュ (成功したときだけ)。常駐ループの毎回の取得で
# loadCodeAssist を叩かないように、_PLAN_TTL (6 時間) 経過まで使い回す。
_plan_cache: Optional[str] = None
_plan_fetched_at: Optional[float] = None  # time.monotonic()。None = まだ試していない
_plan_fingerprint: Optional[bytes] = None
_fingerprint_key = os.urandom(32)  # このプロセス内だけで使い、保存しない


def _credential_fingerprint(token: str) -> bytes:
    """秘密そのものを保持せず、認証情報の変更を検出する。"""
    return hmac.digest(_fingerprint_key, token.encode("utf-8"), hashlib.sha256)


def _plan_cache_usable(plan: Optional[str], fetched_at: Optional[float],
                       cached_fingerprint: Optional[bytes],
                       fingerprint: Optional[bytes], now: float) -> bool:
    """認証情報と期限を確認できた場合だけキャッシュを使う。"""
    return (plan is not None and fetched_at is not None
            and cached_fingerprint is not None and fingerprint is not None
            and hmac.compare_digest(cached_fingerprint, fingerprint)
            and 0 <= now - fetched_at < _PLAN_TTL)


def _plan_name(now: datetime) -> Optional[str]:
    """loadCodeAssist のプラン名 (例 "Google AI Ultra")。取れなければ None。

    paidTier を優先し、無ければ currentTier の名前を使う (Ultra では
    paidTier="Google AI Ultra"・currentTier="Antigravity" が返る)。

    キーチェーンのトークンが読めない・期限切れ・HTTP エラーのいずれでも
    例外を出さず None (名前は "Gemini" にフォールバック)。枠の取得は agy の
    /usage で完結するので、ここでの失敗はカード全体の失敗にしない。
    有効な認証情報を毎回読み、同じ認証情報で成功した結果だけを _PLAN_TTL
    の間使う。トークンの更新時も再取得する (失敗はキャッシュしない)。
    """
    global _plan_cache, _plan_fetched_at, _plan_fingerprint
    mono = time.monotonic()
    try:
        token, expires = _read_entry(now)
    except CredentialError:
        return None
    if expires is not None and expires <= now:
        return None  # 名前のためだけに agy に更新を促したりはしない
    fingerprint = _credential_fingerprint(token)
    if _plan_cache_usable(_plan_cache, _plan_fetched_at, _plan_fingerprint,
                          fingerprint, mono):
        return _plan_cache
    try:
        assist = http_post_json(LOAD_CODE_ASSIST_URL, _api_headers(token),
                                {"metadata": {"ideType": "ANTIGRAVITY"}})
    except Exception as exc:  # noqa: BLE001 - 名前のための通信は失敗しても構わない
        log.info("プラン名の取得 (loadCodeAssist) に失敗: %s", type(exc).__name__)
        return None
    if not isinstance(assist, dict):
        return None
    plan = _tier_name(assist, "paidTier") or _tier_name(assist, "currentTier")
    if plan:
        _plan_cache = plan
        _plan_fetched_at = mono
        _plan_fingerprint = fingerprint
    return plan


def fetch(now: datetime) -> ProviderUsage:
    """agy の /usage から枠 (週間・5 時間・モデル別・Claude / GPT) を取る。プラン名の失敗は名前のフォールバックだけ。"""
    payload = _agy_usage()
    windows = parse_usage(payload)
    plan = _plan_name(now)
    name = ("Gemini " + plan) if plan else "Gemini"
    if not windows:
        # 識別できるバケットが 1 つも無い: 取得失敗として扱う
        return ProviderUsage("gemini", name, [], t("providers.gemini.no_quota"), now)
    return ProviderUsage("gemini", name, windows, None, now)


PROVIDER = Provider(
    id="gemini", name="Gemini", needs_key=False, detect=detect, fetch=fetch,
    display_name="Gemini (Antigravity)",
)
