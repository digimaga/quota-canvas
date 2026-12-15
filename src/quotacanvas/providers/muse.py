"""Muse (Meta のチャットボット https://muse.ai): 週間利用枠と追加トークン残量。

公開 API が無く、エンジン (urllib) からの Server Action POST はボット対策で
403 になるため、利用枠の取得はメニューバーアプリが担う:

1. アプリが専用 WKWebsiteDataStore の WebKit (muse.ai ログイン済み) で
   ページと同じ fetch を実行し、応答を `quota-canvas muse-ingest` に渡す。
2. `muse-ingest --status N` が本文を検証して、データディレクトリの
   muse-usage.json に {fetched_at, status, result} を原子的に書く
   (本文そのものや Cookie は残さない)。result は 200 で subscription を
   解釈できたとき {used_percent, resets_at, tier, topup_left_percent} の
   秘密なし dict、401 のとき "logged_out"、それ以外 (403 を含む) は "error"
   (+detail)。`muse-ingest --failure STAGE` はアプリ側の取得失敗の段階だけを
   {fetched_at, result: "failure", stage} として書く。`--clear` はファイルを消す。
   200 で解析に成功したら Action ID キャッシュを verified=true にする。
3. fetch は muse-usage.json を読んで ProviderUsage を作るだけ (通信しない)。
   ファイル無し・古い (USAGE_MAX_AGE 秒超)・logged_out・error・failure は
   取得失敗 (last-good の stale 表示に乗る)。

Action ID (fetchSubscriptionAction) は `quota-canvas muse-action-id` が
解決する: GET https://muse.ai/ (Cookie 不要) の HTML から、そのページが
最初に実行する JS の候補 (link rel=preload / modulepreload、script src が
指す /_next/static/chunks/*.js) を優先して集め、8 本ずつ並列に取得して
本文中の
createServerReference)("<40 桁以上の hex>", ... "fetchSubscriptionAction")
に一致する ID を探す。見つかった時点で打ち切るので、通常は 1〜2 バッチ
(8 本前後) で終わる。優先候補で見つからなければ、HTML 中のその他の参照
(インラインの RSC など) と、取得した本文に出てくる "static/chunks/*.js"
文字列 (遅延読み込みの一覧) も同じ並列取得でたどる (合計 600 本まで)。
preload / script src が 1 つも無く絞り込めないページでは、従来どおり
HTML の出現順の限定走査にそのまま落ちる。ID は muse-action.json に
キャッシュし (秘密は含まない)、
キャッシュがあればそれを、`--refresh` なら解決し直す。解決直後は
verified=false で保存し、アプリからの応答 (muse-ingest) が解析成功したら
verified=true に更新する。ID が見つからない失敗は resolve_failed_at を
記録し、6 時間は再解決しない。解決には全体 60 秒・JS 1 本 5 秒・本文 5MB
の上限を設ける。静的 JS の取得にも Cookie は付けない。
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..atomic import atomic_write
from ..i18n import t
from ..models import Balance, ProviderUsage, Window
from ..platform_support.paths import data_dir
from . import _base
from ._base import (
    TIMEOUT, USER_AGENT, CredentialError, Detection, Provider,
    _from_epoch, _open, _window_identity, finite_number,
)

MUSE_ORIGIN = "https://muse.ai"
MUSE_PAGE_URL = MUSE_ORIGIN + "/"

# Action ID 解決で取得する JS の合計上限 (ビルドごとにチャンク数は変わる)。
MAX_JS_FETCHES = 600
# 1 バッチで並列に取る JS の本数。対象 chunk を preload / modulepreload /
# script src で絞ったうえで、この本数ずつ並列に読み、見つかった時点で
# 打ち切る (1 本ずつ順に読むと、対象が後ろにあると数百本かかっていた)。
PARALLEL_JS_FETCHES = 8
# JS 1 本の取得タイムアウトと、解決全体 (HTML + 全 JS) の時間上限。
JS_TIMEOUT = 5.0
RESOLVE_BUDGET = 60.0
# 解決に失敗したとき (ID が見つからない)、この時間は再解決しない。
RESOLVE_BACKOFF = 6 * 3600.0
# 応答本文の読み取り上限と 1 回に読む塊の大きさ。
READ_LIMIT = 5 * 1024 * 1024
READ_CHUNK = 64 * 1024

# Action ID と利用枠データのキャッシュ。置き場は status.json と同じデータ
# ディレクトリ (どちらも秘密は含まない)。
ACTION_CACHE_NAME = "muse-action.json"
USAGE_FILE_NAME = "muse-usage.json"
_INVALID_RESPONSE = "invalid response"

# muse-usage.json がこの秒数より古いときは「アプリが更新していない」取得失敗。
# アプリのポーリング間隔 (30 分) より十分長い。アプリが再起動・復帰して次の
# 取得まで待つ間も古い値扱いにしないよう 90 分にする。
USAGE_MAX_AGE = 90 * 60.0

# muse-ingest が stdin から読む本文の上限 (1MB)。アプリ側も同じ長さで切る。
INGEST_BODY_LIMIT = 1024 * 1024

# アプリ側 (WebKit) が取得に失敗したときの固定の段階。muse-ingest --failure で
# 記録し、fetch() の失敗メッセージ (providers.muse.failure) に含める。
FAILURE_STAGES = ("page_load", "chunk_probe", "action_id", "fetch_failed", "timeout")

# 実例: (0,t.createServerReference)("<40 桁の hex>",t.callServer,void 0,
#   t.findSourceMapURL,"fetchSubscriptionAction")
_ACTION_ID_RE = re.compile(
    r'createServerReference\)\s*\(\s*"([0-9a-f]{40,})"[^)]{0,300}?"fetchSubscriptionAction"')
_ACTION_ID_SHAPE = re.compile(r"^[0-9a-f]{40,}$")
_CHUNK_PATH_RE = re.compile(r"/_next/static/(?:immutable/)?chunks/[^\"'\s\\]+?\.js")
# --chunks-stdin で受け取るパス。muse.ai 同一 origin の /_next/static/(immutable/)?chunks/ 配下だけ受理。
_CHUNK_PATH_SHAPE = re.compile(
    r"^/_next/static/(?:immutable/)?chunks/(?!\.\.(?:/|$))(?!.*/\.\.(?:/|$))[^\"'\s\\]+?\.js$")
_LAZY_CHUNK_RE = re.compile(r'"(static/(?:immutable/)?chunks/[^"\\]+?\.js)"')
# ページ HTML の preload / modulepreload / script src から chunk を拾う。
_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_SCRIPT_SRC_RE = re.compile(r"<script\b[^>]*\bsrc\s*=\s*([\"'])(.*?)\1",
                            re.IGNORECASE | re.DOTALL)
_REL_ATTR_RE = re.compile(r"\brel\s*=\s*([\"'])(.*?)\1",
                          re.IGNORECASE | re.DOTALL)
_AS_ATTR_RE = re.compile(r"\bas\s*=\s*([\"'])(.*?)\1",
                         re.IGNORECASE | re.DOTALL)
_HREF_ATTR_RE = re.compile(r"\bhref\s*=\s*([\"'])(.*?)\1",
                           re.IGNORECASE | re.DOTALL)
# RSC (React Flight) 応答の行頭 ID は 16 進数 ("0:", "1:", "a:", "1f:" など)。
_LINE_ID_RE = re.compile(r"[0-9a-fA-F]+")


class _NoSubscription(ValueError):
    """RSC 応答に success:true の subscription 行が無い。"""


class _MuseFailureError(RuntimeError, CredentialError):
    """アプリが記録した Muse 取得失敗 (一時的な失敗として扱う)。

    RuntimeError として投げるが、固定メッセージを _fetch_usage の短い理由に
    残して一時失敗に分類できるよう CredentialError も継承する。"""


# ------------------------------------------------------------- detection

def _usage_file() -> Path:
    """muse-usage.json の置き場。テストで差し替えられるよう関数にしている。"""
    return data_dir() / USAGE_FILE_NAME


def detect() -> Detection:
    """muse-usage.json があれば検出 (通信しない)。"""
    if _usage_file().exists():
        return Detection(True, t("providers.muse.source_app"))
    return Detection(False, None, t("providers.muse.login_required"))


# -------------------------------------------------------- action id cache

def _action_cache_file() -> Path:
    """Action ID のキャッシュ。テストで差し替えられるよう関数にしている。"""
    return data_dir() / ACTION_CACHE_NAME


def _read_action_cache() -> Dict[str, Any]:
    try:
        data = json.loads(_action_cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_action_cache(data: Dict[str, Any]) -> None:
    try:
        payload = (json.dumps(data) + "\n").encode("utf-8")
        atomic_write(_action_cache_file(), lambda handle: handle.write(payload))
    except OSError:
        pass  # キャッシュを書けなくても取得自体は成功させる


def _cached_action() -> Optional[Tuple[str, bool, Optional[float]]]:
    """キャッシュの (action_id, verified, resolved_at)。verified はその
    ID で応答が一度解析できた実績、resolved_at は解決した時刻
    (epoch 秒。古いキャッシュには無いので None)。"""
    data = _read_action_cache()
    action_id = data.get("action_id")
    if not (isinstance(action_id, str) and _ACTION_ID_SHAPE.fullmatch(action_id)):
        return None
    stamp = data.get("resolved_at")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        stamp = None
    return action_id, data.get("verified") is True, stamp


def _mark_action_verified() -> None:
    """muse-ingest が 200 を解析できたら、キャッシュの ID を verified=true にする。"""
    data = _read_action_cache()
    if data.get("action_id") and data.get("verified") is not True:
        data["verified"] = True
        _write_action_cache(data)


# ------------------------------------------------------------------- HTTP

def _read_bounded(response, deadline: Optional[float] = None,
                  io_timeout: float = TIMEOUT) -> bytes:
    if deadline is None:
        deadline = time.monotonic() + io_timeout
    return _base.read_body(response, READ_LIMIT, deadline, io_timeout,
                           check_length=False)


def _get_text(url: str, headers: Dict[str, str], timeout: float = TIMEOUT,
              deadline: Optional[float] = None) -> str:
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    with _open(request, timeout) as response:
        return _read_bounded(response, deadline,
                             timeout).decode("utf-8", errors="replace")


# ------------------------------------------------------ action id resolve

def _is_valid_chunk_path(path: str) -> bool:
    """muse.ai の chunks 配下を指す安全なパスか。生文字・復号後の双方で .. と \\ を拒否。"""
    if not isinstance(path, str) or not _CHUNK_PATH_SHAPE.fullmatch(path):
        return False
    cur = path
    for _ in range(2):
        if "\\" in cur or any(seg == ".." for seg in cur.split("/")):
            return False
        nxt = urllib.parse.unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return "\\" not in cur and all(seg != ".." for seg in cur.split("/"))


def _chunk_paths(html: str) -> List[str]:
    """HTML 中の /_next/static/(immutable/)?chunks/*.js のパスを重複なく並び順どおりに返す。"""
    seen = set()
    paths = []
    for match in _CHUNK_PATH_RE.finditer(html):
        path = match.group(0)
        if path not in seen and _is_valid_chunk_path(path):
            seen.add(path)
            paths.append(path)
    return paths


def _attr(tag: str, pattern) -> str:
    """タグ文字列から属性値 (引用符の中身) を取る。無ければ空文字。"""
    match = pattern.search(tag)
    return match.group(2) if match else ""


def _chunk_path(href: str) -> Optional[str]:
    """href を "/_next/static/(immutable/)?chunks/*.js" に正規化する。

    絶対 URL・ルート相対のどちらも受け付け、クエリと断片は落とす。
    muse.ai の chunk でなければ None。"""
    if not isinstance(href, str):
        return None
    path = href.strip().split("?", 1)[0].split("#", 1)[0]
    if path.startswith(MUSE_ORIGIN + "/"):
        path = path[len(MUSE_ORIGIN):]
    return path if _is_valid_chunk_path(path) else None


def _link_chunk_paths(html: str) -> List[str]:
    """<link rel="modulepreload"> と <link rel="preload" as="script"> の chunk。

    Next.js がそのページで最初に読み込む JS。stylesheet などの preload は
    対象外。"""
    paths: List[str] = []
    for tag in _LINK_TAG_RE.findall(html):
        rel = _attr(tag, _REL_ATTR_RE).lower()
        if "modulepreload" not in rel:
            if "preload" not in rel:
                continue
            if _attr(tag, _AS_ATTR_RE).lower() != "script":
                continue
        path = _chunk_path(_attr(tag, _HREF_ATTR_RE))
        if path:
            paths.append(path)
    return paths


def _script_chunk_paths(html: str) -> List[str]:
    """<script src="..."> が指す chunk (ページが同期で読み込む JS)。"""
    paths: List[str] = []
    for _quote, src in _SCRIPT_SRC_RE.findall(html):
        path = _chunk_path(src)
        if path:
            paths.append(path)
    return paths


def _page_chunk_paths(html: str) -> Tuple[List[str], List[str]]:
    """HTML から (先に読む chunk, その他の chunk) を重複なし・出現順で返す。

    先に読むのは preload / modulepreload / script src が指す、そのページが
    最初に実行する JS。その他はインラインの RSC や遅延一覧にだけ出てくる
    参照で、優先候補で見つからなかったときだけ読む。"""
    priority: List[str] = []
    seen = set()
    for path in _link_chunk_paths(html) + _script_chunk_paths(html):
        if path not in seen:
            seen.add(path)
            priority.append(path)
    rest: List[str] = []
    for path in _chunk_paths(html):
        if path not in seen:
            seen.add(path)
            rest.append(path)
    for lazy in _LAZY_CHUNK_RE.findall(html):
        path = "/_next/" + lazy
        if path not in seen and _is_valid_chunk_path(path):
            seen.add(path)
            rest.append(path)
    return priority, rest


def _find_action_id(js: str) -> Optional[str]:
    match = _ACTION_ID_RE.search(js)
    return match.group(1) if match else None


def _fetch_js_batch(paths: List[str], deadline: float) -> List[Tuple[str, str]]:
    """JS のパス群を並列に取得し、(パス, 本文) を渡された順で返す。

    429 は探索を止めるためそのまま送出する。404 などの HTTP エラーと
    通信エラーは飛ばす (次のバッチへ進む)。

    並列化で前の chunk を読んだ後に後ろの chunk が 429 になっても、
    読んだ分を捨てない: 例外を送出する前に、そのバッチで取得済みの本文に
    Action ID があれば結果として返す (呼び出し側が ID を見つけて成功する)。
    見つからないときだけ送出する。後ろの chunk の成功は見ないので、
    429 が先に来たバッチでは従来どおり失敗する。"""
    if not paths:  # max_workers=0 にしない
        return []

    def fetch(path: str) -> str:
        return _get_text(MUSE_ORIGIN + path, {"User-Agent": USER_AGENT},
                         timeout=JS_TIMEOUT, deadline=deadline)

    pool = ThreadPoolExecutor(
        max_workers=min(len(paths), PARALLEL_JS_FETCHES))
    results: List[Tuple[str, str]] = []
    try:
        futures = [(path, pool.submit(fetch, path)) for path in paths]
        for path, future in futures:
            try:
                results.append((path, future.result()))
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    for _path, pending in futures:
                        pending.cancel()
                    raise
            except OSError:
                continue
        return results
    except Exception:
        # 429 や想定外の例外で打ち切るときも、取得済みの本文は捨てない。
        if any(_find_action_id(js) is not None for _path, js in results):
            return results
        raise
    finally:
        # 429 で抜けるときも、走っている取得が終わるまで待ってから戻る
        # (デーモンでないスレッドを残さない)。
        pool.shutdown(wait=True)


def _scan_chunks(paths, deadline: float) -> str:
    """chunk の絶対パス群を並列に取得して Action ID を探す。

    PARALLEL_JS_FETCHES 本ずつ並列に読み、見つかった時点で打ち切る。
    取得した本文に出てくる "static/chunks/*.js" (遅延読み込みの一覧) は
    末尾に足して同じようにたどる。取得は合計 MAX_JS_FETCHES 本、
    deadline (time.monotonic) まで。見つからなければ ValueError。"""
    queue = list(paths)
    seen = set(queue)
    fetched = 0
    while queue and fetched < MAX_JS_FETCHES:
        if time.monotonic() >= deadline:
            break
        size = min(PARALLEL_JS_FETCHES, MAX_JS_FETCHES - fetched)
        batch, queue = queue[:size], queue[size:]
        fetched += len(batch)
        for _path, js in _fetch_js_batch(batch, deadline):
            action_id = _find_action_id(js)
            if action_id is not None:
                return action_id
            for lazy in _LAZY_CHUNK_RE.findall(js):
                deferred = "/_next/" + lazy
                if deferred not in seen \
                        and _is_valid_chunk_path(deferred):
                    seen.add(deferred)
                    queue.append(deferred)
    raise ValueError("muse action id not found")


def _resolve_from_paths(paths, deadline: float) -> str:
    """muse.ai の絶対パス一覧 ("/_next/...") の JS を取って ID を探す。

    呼び出し側が渡した順に、PARALLEL_JS_FETCHES 本ずつの並列取得で読む。
    URL はすべて https://muse.ai の同一 origin。deadline (time.monotonic)
    まで。見つからなければ ValueError。"""
    pending = list(paths)
    if not pending:
        raise ValueError("muse action id not found")
    return _scan_chunks(pending, deadline)


def _resolve_action_id() -> str:
    """トップページ HTML から Action ID を解決する。

    preload / modulepreload / script src が指す chunk を優先して並列に読み、
    見つからなければ HTML 中のその他の参照と遅延一覧もたどる。どれも
    無くて絞り込めないページでは、従来どおり HTML の出現順の限定走査に
    落ちる。解決全体 (HTML 取得 + 全 JS) の時間は RESOLVE_BUDGET まで。"""
    deadline = time.monotonic() + RESOLVE_BUDGET
    html = _get_text(MUSE_PAGE_URL, {"User-Agent": USER_AGENT},
                     deadline=deadline)
    priority, rest = _page_chunk_paths(html)
    if not priority:
        return _resolve_from_paths(_chunk_paths(html), deadline)
    return _scan_chunks(priority + rest, deadline)


def _resolve_and_cache() -> str:
    """抑制付きの Action ID 解決。

    直前の解決失敗 (ID が見つからない) から RESOLVE_BACKOFF 時間は再解決せず
    短いエラーにする (JS を何百本も取り直さない)。解決できた ID はキャッシュ
    する。"""
    stamp = _read_action_cache().get("resolve_failed_at")
    if (not isinstance(stamp, bool) and isinstance(stamp, (int, float))
            and time.time() - stamp < RESOLVE_BACKOFF):
        raise CredentialError(t("providers.muse_resolve_unavailable"))
    try:
        action_id = _resolve_action_id()
    except ValueError:
        _write_action_cache({"resolve_failed_at": int(time.time())})
        raise
    # まだ成功実績のない ID (verified=false) として保存する。
    _write_action_cache({"action_id": action_id, "verified": False,
                         "resolved_at": int(time.time())})
    return action_id


def _resolve_chunks(paths) -> str:
    """`--chunks-stdin` 用: ページが読み込んだ chunk のパス一覧から解決する。

    muse.ai 同一 origin の /_next/static/(immutable/)?chunks/*.js の絶対パスだけを
    受理する。明示的な解決 (ignore_backoff と同じ扱い) なので 6 時間抑制を無視
    し、失敗も resolve_failed_at に記録しない。"""
    clean: List[str] = []
    seen = set()
    for raw in paths:
        path = raw.strip() if isinstance(raw, str) else ""
        if _is_valid_chunk_path(path) and path not in seen:
            seen.add(path)
            clean.append(path)
    if not clean:
        raise ValueError("no muse chunks")
    action_id = _resolve_from_paths(clean, time.monotonic() + RESOLVE_BUDGET)
    # まだ成功実績のない ID (verified=false) として保存する。
    _write_action_cache({"action_id": action_id, "verified": False,
                         "resolved_at": int(time.time())})
    return action_id


def action_id(refresh: bool = False, chunks=None) -> str:
    """`muse-action-id` コマンド用: 解決済みの Action ID を返す。

    キャッシュがあればそれを使い、refresh=True なら解決し直す
    (POST が 401・403・429 以外の 4xx = キャッシュの ID が
    古いかもしれないときの再試行用。404 とは限らず 409 のこともある)。
    chunks (ページが読み込んだ chunk のパス) が渡されたら HTML は取らず
    それから解決する。見つからなければ ValueError / CredentialError /
    HTTPError。"""
    if not refresh:
        cached = _cached_action()
        if cached is not None:
            return cached[0]
    if chunks is not None:
        return _resolve_chunks(chunks)
    return _resolve_and_cache()


# --------------------------------------------------------------- parser

def _extract_subscription(text: str) -> Dict[str, Any]:
    """RSC 応答 (行頭 "<数字>:" + JSON の複数行) から success:true の
    subscription を取り出す。無ければ _NoSubscription。"""
    for line in text.splitlines():
        num, sep, payload = line.partition(":")
        if not sep or not _LINE_ID_RE.fullmatch(num.strip()):
            continue
        try:
            data = json.loads(payload)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("success") is True \
                and isinstance(data.get("subscription"), dict):
            return data["subscription"]
    raise _NoSubscription("muse: no subscription in response")


def _percent(value: Any) -> float:
    """使用 % を 0〜100 に丸める。bool・非数値・非有限は ValueError。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid percent")
    percent = float(value)
    if not math.isfinite(percent):
        raise ValueError("invalid percent")
    return min(100.0, max(0.0, percent))


def _opt_number(value: Any) -> Optional[float]:
    """数値化できるなら float、できなければ None (bool・非有限も None)。"""
    try:
        return finite_number(value)
    except ValueError:
        return None


def _parsed_result(subscription: Dict[str, Any]) -> Dict[str, Any]:
    """subscription dict → muse-usage.json に書く秘密なしの result dict。

    週間枠: usage.percentUsed を使用率にする (state == "UNLIMITED" なら 0、
    percentUsed が null なら枠を出さない)。追加トークン: topupTotal > 0 の
    とき残り % = balance / total を topup_left_percent にする (生のトークン
    数は表示文言と一致しないので使わない)。枠も残高も無ければ ValueError。"""
    result: Dict[str, Any] = {}
    usage = subscription.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    state = usage.get("state")
    percent_raw = usage.get("percentUsed")
    if state == "UNLIMITED" or percent_raw is not None:
        result["used_percent"] = \
            0.0 if state == "UNLIMITED" else _percent(percent_raw)
        resets = _from_epoch(usage.get("resetsAt"))
        result["resets_at"] = resets.timestamp() if resets is not None else None

    total = _opt_number(subscription.get("topupTotal"))
    balance = _opt_number(subscription.get("topupBalance"))
    if total is not None and total > 0 and balance is not None:
        result["topup_left_percent"] = round(
            min(100.0, max(0.0, balance / total * 100.0)), 1)

    tier = subscription.get("tier")
    tier_name = tier.get("name") if isinstance(tier, dict) else None
    if isinstance(tier_name, str) and tier_name.strip():
        result["tier"] = tier_name.strip()

    if "used_percent" not in result and "topup_left_percent" not in result:
        raise ValueError("no quota")
    return result


def _usage_from_parsed(parsed: Dict[str, Any], now: datetime) -> ProviderUsage:
    """muse-usage.json の result dict → ProviderUsage。

    週間枠の窓 (muse:weekly、7 日) と、追加トークンの残高行
    (text 行で「残り NN%」と表示、窓にはしない) を作る。"""
    windows: List[Window] = []
    used = parsed.get("used_percent")
    if used is not None:
        key, label, length = _window_identity(7 * 86400)
        windows.append(Window("muse", key, label, _percent(used),
                              _from_epoch(parsed.get("resets_at")), length))

    balances: List[Balance] = []
    left = _opt_number(parsed.get("topup_left_percent"))
    if left is not None:
        left = min(100.0, max(0.0, left))
        balances.append(Balance(
            "TOKENS", left, t("providers.muse.topup"),
            t("providers.muse.topup_left", pct=f"{left:g}")))

    if not windows and not balances:
        raise ValueError("no quota")

    tier = parsed.get("tier")
    name = "Muse " + tier.strip() \
        if isinstance(tier, str) and tier.strip() else "Muse"
    return ProviderUsage("muse", name, windows, None, now, balances=balances)


def parse_muse(text: Any, now: Optional[datetime] = None) \
        -> Tuple[str, List[Window], List[Balance]]:
    """(name, windows, balances) from the fetchSubscriptionAction RSC response."""
    if not isinstance(text, str):
        raise ValueError("invalid response")
    usage = _usage_from_parsed(_parsed_result(_extract_subscription(text)),
                               now or datetime.now(timezone.utc))
    return usage.name, usage.windows, usage.balances


# ---------------------------------------------------------------- ingest

def _read_usage_file() -> Dict[str, Any]:
    try:
        data = json.loads(_usage_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_usage_file(payload: Dict[str, Any]) -> None:
    payload_bytes = (json.dumps(payload) + "\n").encode("utf-8")
    atomic_write(_usage_file(), lambda handle: handle.write(payload_bytes))


def ingest_usage(status: int, text: str,
                 now: Optional[datetime] = None) -> str:
    """アプリの WebKit が取ってきた応答を muse-usage.json に保存する。

    戻り値は "parsed" | "logged_out" | "error"。401 だけを logged_out にし、
    403 は bot 対策などの失敗として error (detail="HTTP 403") にする。
    本文そのものや Cookie は保存しない。200 で解析に成功したら Action ID
    キャッシュを verified=true にする。"""
    fetched_at = int((now or datetime.now(timezone.utc)).timestamp())
    payload: Dict[str, Any] = {"fetched_at": fetched_at, "status": int(status)}
    if status == 401:
        payload["result"] = "logged_out"
        kind = "logged_out"
    elif status == 403:
        payload["result"] = "error"
        payload["detail"] = "HTTP 403"
        kind = "error"
    elif status == 200:
        try:
            payload["result"] = _parsed_result(_extract_subscription(text))
            kind = "parsed"
        except ValueError:
            payload["result"] = "error"
            payload["detail"] = _INVALID_RESPONSE
            kind = "error"
    else:
        payload["result"] = "error"
        payload["detail"] = "HTTP %d" % status
        kind = "error"
    _write_usage_file(payload)
    if kind == "parsed":
        _mark_action_verified()
    return kind


def ingest_failure(stage: str, now: Optional[float] = None) -> None:
    """アプリ側の取得失敗を `muse-ingest --failure STAGE` で記録する。

    stage は FAILURE_STAGES の固定語だけを受け付ける (それ以外は ValueError)。
    秘密・URL は保存せず、status キーも付けない。"""
    if stage not in FAILURE_STAGES:
        raise ValueError("invalid muse failure stage")
    fetched_at = int(time.time() if now is None else now)
    _write_usage_file({"fetched_at": fetched_at, "result": "failure",
                       "stage": stage})


def clear_usage_file() -> None:
    """`muse-ingest --clear`: muse-usage.json を消す。無ければ成功扱い。

    「無かった」以外の削除失敗 (OSError) は呼び出し側に伝える。"""
    try:
        _usage_file().unlink()
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------- fetch

def fetch(now: datetime) -> ProviderUsage:
    """muse-usage.json を読んで ProviderUsage を作る (通信しない)。

    ファイル無し・logged_out・error・古い (USAGE_MAX_AGE 秒超) は取得失敗
    (last-good の stale 表示に乗る)。"""
    data = _read_usage_file()
    result = data.get("result") if data else None
    if result is None:
        raise CredentialError(t("providers.muse.login_required"))
    if result == "logged_out":
        raise CredentialError(t("providers.muse.logged_out"))
    if result == "failure":
        stage = data.get("stage")
        if not isinstance(stage, str) or stage not in FAILURE_STAGES:
            stage = "unknown"
        raise _MuseFailureError(t("providers.muse.failure", stage=stage))
    if not isinstance(result, dict):
        status = data.get("status")
        detail = ("HTTP %d" % status if type(status) is int
                  and 100 <= status <= 599 and status != 200 else _INVALID_RESPONSE)
        raise CredentialError(t("providers.muse.ingest_error", detail=detail))
    fetched_at = data.get("fetched_at")
    age = (now.timestamp() - fetched_at
           if isinstance(fetched_at, (int, float))
           and not isinstance(fetched_at, bool) else None)
    if age is None or age > USAGE_MAX_AGE:
        raise CredentialError(t("providers.muse.app_stale"))
    try:
        return _usage_from_parsed(result, now)
    except (TypeError, ValueError):
        raise CredentialError(t("providers.muse.ingest_error",
                                detail=_INVALID_RESPONSE)) from None


PROVIDER = Provider(
    id="muse", name="Muse", needs_key=False, detect=detect, fetch=fetch,
    display_name="Muse (Meta)",
    # チャット用でコーディングの作業には使えないので、「今使う先」には出さない
    recommendable=False,
)
