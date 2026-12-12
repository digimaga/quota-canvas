"""公式 status 源からサービス障害を取得する (情報提供だけ)。

quota-canvas の routing / gate の判定には使わない。認証なしで読める公開
status 源だけを使い、秘密情報は一切送らない。

- Claude: statuspage.io (status.claude.com) の api/v2/status.json
- Codex (OpenAI): incident.io の native feed (/proxy/<host>) を先に試し、
  取得・解析できなければ statuspage.io の api/v2/status.json に切り替える
- Gemini / Antigravity: Google Workspace の incidents.json (Gemini の product ID)

常駐 run は利用量の取得とは別に STATUS_INTERVAL (30 分) ごとに
ServiceStatusMonitor.poll() でバックグラウンド取得を始める。失敗した周回は
RETRY_INTERVAL (5 分) 後に試し直し、失敗が続くときは前回の値 (stale) を
STALE_MAX_AGE (2 時間) まで使い、それを過ぎたら state="unknown" にする。
例外は外に出さず、取得スレッドを起こせないときも常駐を止めない。
summary は外部文をそのまま出さず、状態ごとの固定文言 (i18n) にする。
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from .i18n import t
from .providers import _base

log = logging.getLogger("quotacanvas")

#: 通常取得とは別の、公式 status 源を取りに行く間隔 (秒)。15〜60 分の範囲。
STATUS_INTERVAL = 30 * 60.0

#: 取得に失敗したあと、次に試すまでの間隔 (秒)。成功時は STATUS_INTERVAL。
#: 30 分待つと「障害が直ったのに印が残る」「復旧を 30 分見逃す」が起きるため、
#: 失敗したときだけ短く再試行する。
RETRY_INTERVAL = 5 * 60.0

#: 前回の成功値を使い続けてよい上限 (秒)。これを過ぎたら unknown にする
#: (何時間も前の「障害あり」を、今の障害として出し続けない)。
STALE_MAX_AGE = 2 * 60 * 60.0

#: 1 回の HTTP 取得のタイムアウト (秒)。
STATUS_TIMEOUT = 8.0

#: 応答本文の上限 (バイト)。壊れた・巨大な応答でメモリを使い切らない。
#: providers/local.py の /metrics 読み取りと同じ「上限 + 1 バイト読んで超えたら
#: 失敗」の方針 (巨大な応答は json.loads の前に打ち切る)。
MAX_BODY = 2 * 1024 * 1024

USER_AGENT = "quota-canvas"

CLAUDE_STATUS_URL = "https://status.claude.com/api/v2/status.json"
OPENAI_STATUS_PAGE = "https://status.openai.com"
OPENAI_INCIDENT_FEED = "https://status.openai.com/proxy/status.openai.com"
OPENAI_STATUS_URL = OPENAI_STATUS_PAGE + "/api/v2/status.json"
GEMINI_WORKSPACE_FEED = "https://www.google.com/appsstatus/dashboard/incidents.json"
#: CodexBar と同じ Gemini / Antigravity の Google Workspace product ID。
GEMINI_PRODUCT_ID = "npdyhgECDJ6tB66MxXyo"

#: status.json / 画面に出す状態。unknown は画面に印を出さない。
STATES = ("operational", "degraded", "outage", "unknown")

#: statuspage.io のトップレベル indicator -> 状態。
_STATUSPAGE_STATES = {
    "none": "operational",
    "minor": "degraded",
    "major": "outage",
    "critical": "outage",
    "maintenance": "degraded",
}

#: statuspage.io / incident.io のコンポーネント状態 -> 状態。
_COMPONENT_STATES = {
    "operational": "operational",
    "degraded_performance": "degraded",
    "partial_outage": "outage",
    "major_outage": "outage",
    "full_outage": "outage",
    "under_maintenance": "degraded",
}

#: OpenAI の incident.io feed で Codex カードの判断に使うグループ名 (小文字)。
#: ページは APIs / ChatGPT / Codex / FedRAMP / Ads Platform に分かれており、
#: Ads Platform や FedRAMP だけの障害で Codex のカードに印を出すと誤解を招く。
#: Codex CLI が使う API (Responses / Chat Completions など) は APIs グループ。
_CODEX_GROUPS = frozenset({"apis", "codex"})

#: グループ名が上のどれでもないときでも、名前がこれを含むコンポーネントは
#: Codex に関係するとみなす (例: ChatGPT グループの
#: "Codex in ChatGPT Desktop")。
_CODEX_KEYWORD = "codex"

#: Google Workspace の更新 status -> 状態。
_WORKSPACE_STATES = {
    "available": "operational",
    "service_information": "degraded",
    "service_disruption": "degraded",
    "service_outage": "outage",
    "service_maintenance": "degraded",
    "scheduled_maintenance": "degraded",
}

_WORKSPACE_SEVERITIES = {"low": "degraded", "medium": "degraded", "high": "outage"}

_RANK = {"operational": 0, "degraded": 1, "outage": 2}


@dataclass(frozen=True)
class StatusSource:
    """1 provider ぶんの取得先。kind で解析方法を選ぶ。"""

    provider: str                 # quota-canvas の provider ID
    kind: str                     # "statuspage" | "incident_io" | "google_workspace"
    url: str                      # 実際に読む URL (status.json の source にも使う)
    product_id: Optional[str] = None


SOURCES: Tuple[StatusSource, ...] = (
    StatusSource("claude", "statuspage", CLAUDE_STATUS_URL),
    StatusSource("codex", "incident_io", OPENAI_INCIDENT_FEED),
    StatusSource("gemini", "google_workspace", GEMINI_WORKSPACE_FEED,
                 product_id=GEMINI_PRODUCT_ID),
)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone().isoformat(timespec="seconds") if dt is not None else None


def _clip(text: Any, limit: int = 80) -> str:
    value = text if isinstance(text, str) else str(text or "")
    value = " ".join(value.split())
    return value[:limit]


def _open(request: urllib.request.Request, timeout: float):
    """テストが差し替えられる HTTP の入口。認証ヘッダは付けない。"""
    return urllib.request.urlopen(request, timeout=timeout)


def _get_json(url: str, timeout: float = STATUS_TIMEOUT) -> Any:
    """公開 JSON を 1 回だけ GET して返す (再試行しない)。

    再試行は status 源への負荷になるのでしない。失敗は例外のまま呼び出し側が
    前回値 / unknown に変換する。"""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        method="GET")
    with _open(request, timeout) as response:
        body = _base.read_body(response, MAX_BODY, time.monotonic() + timeout,
                               timeout, check_length=False)
    return json.loads(body.decode("utf-8"))


def _short_error(exc: BaseException) -> str:
    """秘密を含まない短い失敗理由。応答本文や例外メッセージは使わない。"""
    if isinstance(exc, urllib.error.HTTPError):
        return "HTTP %d" % exc.code
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        return "timeout" if isinstance(reason, (socket.timeout, TimeoutError)) \
            else "network error"
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError,
                        ValueError, KeyError, TypeError)):
        return "malformed"
    return exc.__class__.__name__


def parse_statuspage_status(data: Any) -> str:
    """statuspage.io の api/v2/status.json から状態を返す。

    形が違う (HTML のエラーページなど) ときは ValueError にして、呼び出し側が
    取得失敗として扱えるようにする。"""
    if not isinstance(data, dict):
        raise ValueError("statuspage: not an object")
    status = data.get("status")
    if not isinstance(status, dict):
        raise ValueError("statuspage: no status")
    indicator = status.get("indicator")
    if not isinstance(indicator, str):
        raise ValueError("statuspage: no indicator")
    return _STATUSPAGE_STATES.get(indicator.strip().lower(), "unknown")


def parse_incident_io_summary(data: Any) -> str:
    """incident.io の native feed (/proxy/<host>) から総合状態を返す。

    structure.items のグループ / コンポーネントを葉に分解し、affected_components
    に載っている葉の状態のうち最も悪いものを総合状態にする。載っていない葉は
    operational。ただし OpenAI のページは複数のグループ (APIs / ChatGPT /
    Codex / FedRAMP / Ads Platform) を持つので、Codex カードの判断には
    Codex に関係する葉だけを使う (_CODEX_GROUPS / _CODEX_KEYWORD)。関係する葉が
    1 つも無ければ、勝手に「障害なし」とも「障害あり」とも決めず ValueError に
    して、呼び出し側をページ全体の indicator (statuspage 形式) へ切り替えさせる。"""
    if not isinstance(data, dict):
        raise ValueError("incident.io: not an object")
    summary = data.get("summary")
    if not isinstance(summary, dict):
        raise ValueError("incident.io: no summary")
    structure = summary.get("structure")
    items = structure.get("items") if isinstance(structure, dict) else None
    if not isinstance(items, list) or not items:
        raise ValueError("incident.io: no items")

    status_by_id: Dict[str, Any] = {}
    affected = summary.get("affected_components")
    if isinstance(affected, list):
        for entry in affected:
            if isinstance(entry, dict) and isinstance(entry.get("component_id"), str):
                status_by_id[entry["component_id"]] = entry.get("status")

    worst = "operational"
    leaves = 0

    def add(component: Dict[str, Any]) -> None:
        """1 つの葉を数え、状態を総合状態へ反映する (leaves を更新する)。"""
        nonlocal worst, leaves
        leaves += 1
        worst = _worse(worst, _component_state(
            status_by_id.get(component.get("component_id"))))

    for item in items:
        if not isinstance(item, dict):
            continue
        group = item.get("group")
        if isinstance(group, dict):
            if group.get("hidden") is True:
                continue
            components = group.get("components")
            if not isinstance(components, list):
                continue
            whole_group = _lower(group.get("name")) in _CODEX_GROUPS
            for child in components:
                if not isinstance(child, dict) or child.get("hidden") is True:
                    continue
                if not whole_group \
                        and _CODEX_KEYWORD not in _lower(child.get("name")):
                    continue
                add(child)
        component = item.get("component")
        if isinstance(component, dict) and component.get("hidden") is not True:
            if _CODEX_KEYWORD not in _lower(component.get("name")):
                continue
            add(component)
    if leaves == 0:
        raise ValueError("incident.io: no Codex components")
    return worst


def _lower(value: Any) -> str:
    """グループ / コンポーネント名を照合用に小文字へする (文字列以外は "")。"""
    return value.strip().lower() if isinstance(value, str) else ""



def _component_state(raw: Any) -> str:
    if raw is None:
        return "operational"
    if not isinstance(raw, str):
        return "degraded"
    # 未知の状態は「障害あり」に寄せる (affected_components に載っている =
    # 何らかの影響が出ている)。トップレベルの未知 indicator は unknown のまま。
    return _COMPONENT_STATES.get(raw.strip().lower(), "degraded")


def _worse(a: str, b: str) -> str:
    return b if _RANK.get(b, 0) > _RANK.get(a, 0) else a


def parse_google_workspace(data: Any, product_id: str) -> str:
    """Google Workspace の incidents.json から Gemini の状態を返す。

    end が無い (継続中) かつ product_id を含む障害だけを見て、最も重いものを
    選ぶ。空配列は operational。形が違えば ValueError。"""
    if not isinstance(data, list):
        raise ValueError("workspace: not a list")
    worst = "operational"
    for incident in data:
        if not isinstance(incident, dict) or incident.get("end"):
            continue
        if not _workspace_mentions(incident, product_id):
            continue
        update = incident.get("most_recent_update")
        updates = incident.get("updates")
        if not isinstance(update, dict) and isinstance(updates, list) and updates:
            last = updates[-1]
            update = last if isinstance(last, dict) else None
        state = _workspace_state(
            update.get("status") if isinstance(update, dict) else None,
            incident.get("severity"))
        worst = _worse(worst, state)
    return worst


def _workspace_mentions(incident: Dict[str, Any], product_id: str) -> bool:
    current = incident.get("currently_affected_products")
    products = current if isinstance(current, list) \
        else incident.get("affected_products")
    if not isinstance(products, list):
        return False
    return any(isinstance(p, dict) and p.get("id") == product_id for p in products)


def _workspace_state(status: Any, severity: Any) -> str:
    if isinstance(status, str):
        mapped = _WORKSPACE_STATES.get(status.strip().lower())
        if mapped is not None:
            return mapped
    if isinstance(severity, str):
        mapped = _WORKSPACE_SEVERITIES.get(severity.strip().lower())
        if mapped is not None:
            return mapped
    return "degraded"  # 継続中の障害が対象製品に及んでいる: 黙って隠さない


def _summary(state: str) -> str:
    return t("service_status.state." + state)


def _entry(source: StatusSource, state: str, updated_at: Optional[datetime],
           used_url: Optional[str] = None) -> Dict[str, Any]:
    return {
        "provider": source.provider,
        "state": state,
        "summary": _clip(_summary(state), 120),
        "updated_at": _iso(updated_at),
        "source": used_url or source.url,
    }


@dataclass(frozen=True)
class _Result:
    """1 provider の取得結果。失敗は ok=False で error に短い理由を持つ。"""

    ok: bool
    entry: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


def _fetch_statuspage(source: StatusSource, now: datetime) -> _Result:
    state = parse_statuspage_status(_get_json(source.url))
    return _Result(True, _entry(source, state, now))


def _fetch_codex(source: StatusSource, now: datetime) -> _Result:
    """incident.io の native feed を先に、失敗したら statuspage 形式へ。"""
    try:
        state = parse_incident_io_summary(_get_json(source.url))
        return _Result(True, _entry(source, state, now, source.url))
    except Exception as proxy_exc:  # noqa: BLE001 - 形式違い・通信失敗の両方で切替
        try:
            state = parse_statuspage_status(_get_json(OPENAI_STATUS_URL))
        except Exception:  # noqa: BLE001 - どちらも失敗: 最初の失敗理由を返す
            return _Result(False, error=_short_error(proxy_exc))
        return _Result(True, _entry(source, state, now, OPENAI_STATUS_URL))


def _fetch_google_workspace(source: StatusSource, now: datetime) -> _Result:
    state = parse_google_workspace(_get_json(source.url), source.product_id or "")
    return _Result(True, _entry(source, state, now))


_FETCHERS = {
    "statuspage": _fetch_statuspage,
    "incident_io": _fetch_codex,
    "google_workspace": _fetch_google_workspace,
}


def fetch_source(source: StatusSource, now: Optional[datetime] = None) -> _Result:
    """1 provider の状態を取得する。例外は漏らさず _Result にする。"""
    moment = now if now is not None else datetime.now(timezone.utc)
    try:
        return _FETCHERS[source.kind](source, moment)
    except Exception as exc:  # noqa: BLE001 - 情報提供だけなので常に握る
        return _Result(False, error=_short_error(exc))


def fetch_all(now: Optional[datetime] = None) -> Dict[str, _Result]:
    """SOURCES の全 provider を順に取得する (バックグラウンド用)。"""
    moment = now if now is not None else datetime.now(timezone.utc)
    return {source.provider: fetch_source(source, moment) for source in SOURCES}


def unknown_entry(source: StatusSource, error: Optional[str] = None) -> Dict[str, Any]:
    entry = _entry(source, "unknown", None)
    if error:
        entry["error"] = _clip(error)
    return entry


class ServiceStatusMonitor:
    """status 源の取得を間隔をあけてバックグラウンドで行い、最新の結果を持つ。

    run ループは poll() を呼ぶだけ。HTTP 待ちで描画・利用量の取得を止めない。
    失敗した provider は、前回の成功値があればそれを stale=True で使い
    (STALE_MAX_AGE を過ぎたら unknown に落とす)、無ければ unknown にする
    (quota の取得失敗とは別物として扱う)。取得に失敗した周回の次は、通常の
    STATUS_INTERVAL ではなく RETRY_INTERVAL 後に試し直す。
    """

    def __init__(self, interval: float = STATUS_INTERVAL,
                 fetch: Optional[Callable[[datetime], Dict[str, _Result]]] = None,
                 retry_interval: float = RETRY_INTERVAL,
                 stale_max_age: float = STALE_MAX_AGE) -> None:
        self.interval = interval
        self.retry_interval = retry_interval
        self.stale_max_age = stale_max_age
        self._fetch = fetch
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._next_at = 0.0  # 次に取得してよい monotonic 時刻
        self._good: Dict[str, Dict[str, Any]] = {}
        self._good_at: Dict[str, float] = {}  # _good を取れた monotonic 時刻
        self._last_error: Dict[str, str] = {}
        self._attempted: set = set()

    def poll(self, now: Optional[datetime] = None) -> None:
        """間隔が来ていれば取得スレッドを 1 本だけ起こす (取得中は重ねない)。

        スレッドを起こせない (リソース不足など) ときも例外を外に出さず、
        次の周回で試し直す (run ループを止めない)。"""
        mono = time.monotonic()
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if mono < self._next_at:
                return
            self._next_at = mono + self.interval  # 走っている間の取り直しを防ぐ仮予約
            thread = threading.Thread(
                target=self._run, args=(now or datetime.now(timezone.utc),),
                name="quota-service-status", daemon=True)
            try:
                thread.start()
            except Exception as exc:  # noqa: BLE001 - 常駐を止めない
                log.warning("service status: 取得スレッドを開始できません (%s)",
                            _short_error(exc))
                self._thread = None
                self._next_at = mono + self.retry_interval
                return
            self._thread = thread

    def _run(self, now: datetime) -> None:
        failed = False
        try:
            results = (self._fetch or fetch_all)(now)
        except Exception as exc:  # noqa: BLE001 - 常駐を止めない
            log.warning("service status: %s", _short_error(exc))
            results = {}
            failed = True
        if not isinstance(results, dict):  # 差し替えた fetch の想定外の返り値
            results = {}
            failed = True
        with self._lock:
            for source in SOURCES:
                result = results.get(source.provider)
                if result is None:
                    failed = True
                    if source.provider not in self._good:
                        continue
                    result = _Result(False, error="error")
                self._attempted.add(source.provider)
                if result.ok and result.entry is not None:
                    self._good[source.provider] = dict(result.entry)
                    self._good_at[source.provider] = time.monotonic()
                    self._last_error.pop(source.provider, None)
                else:
                    failed = True
                    error = result.error or "error"
                    self._last_error[source.provider] = error
                    log.info("service status: %s を取得できません (%s)",
                             source.provider, error)
            self._thread = None
            # 次に試すまで: 全部成功なら通常の間隔、失敗があれば短く再試行する
            self._next_at = time.monotonic() + (
                self.retry_interval if failed else self.interval)

    def entries(self) -> List[Dict[str, Any]]:
        """status.json / 画面用の現在値 (SOURCES の順)。まだ取得していない
        provider は含めない (最初の取得が終わるまではキーごと省く)。"""
        mono = time.monotonic()
        with self._lock:
            good = {k: dict(v) for k, v in self._good.items()}
            good_at = dict(self._good_at)
            errors = dict(self._last_error)
            attempted = set(self._attempted)
        out: List[Dict[str, Any]] = []
        for source in SOURCES:
            pid = source.provider
            if pid not in attempted:
                continue
            if pid in good:
                if mono - good_at.get(pid, mono) > self.stale_max_age:
                    # 古すぎる前回値は今の障害として出さない (unknown = 印なし)
                    out.append(unknown_entry(source, "stale"))
                    continue
                entry = good[pid]
                if pid in errors:
                    entry["stale"] = True
                    entry["error"] = _clip(errors[pid])
                out.append(entry)
            else:
                out.append(unknown_entry(source, errors.get(pid)))
        return out
