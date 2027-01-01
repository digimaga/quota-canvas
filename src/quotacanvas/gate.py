"""残量に応じた AI ワーカー振り分け判定 (旧 ~/.claude/bin/quota-gate のロジック)。

status.json のトップレベル "windows" (表示フィルタ前の全窓) を読み、
[routing] 設定のワーカーごとに stop / reserve / go / boost / unknown を出す。

- evaluate() は純粋関数: ファイル I/O もネットワークもしない
- 判定できないときは必ず verdict "unknown" (fail-open: 起動は止めない)
- 文言は locale (ja/en) から。ja は今の quota-gate の出力と一致する
- burn (使い切りモード) の状態は routing-burn.json に置く (このモジュール担当)
- Mac 専用 (Path.home() の Library 配下を使う)

このモジュールは表示系 (render / PIL / status) を import しない軽い構成にして
ある (SessionStart フックなど高頻度の CLI 呼び出しからは file 側で使うため)。
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import stat
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple, Union

from .accounts import account_identity
from .atomic import atomic_write, private_mode
from .models import CLAUDE_BASE_WINDOW_KEYS, ROUTING_ONLY_WINDOWS, monthly_base_map
from .platform_support.paths import data_dir
from .i18n import t

# 表示専用の窓: カードと履歴には残すが、振り分けの既定 ("<provider>" の既定・
# "<provider>:*") にも「今使う先」(recommend) にも入れない。Claude の Routines は
# コーディング用の枠ではなく、使い切っても Claude Code は止まらないため。
# [routing.workers] で id を名指ししたときだけ、ほかの窓と同じく判定に使う。
DISPLAY_ONLY_WINDOWS = frozenset({"claude:weekly_routines"})
# 名指ししたときだけ判定に入れる窓 (判定専用と表示専用)
_NAMED_ONLY_WINDOWS = ROUTING_ONLY_WINDOWS | DISPLAY_ONLY_WINDOWS

if TYPE_CHECKING:  # 循環 import を避ける (実行時は duck typing)
    from .config import Routing

# routing check の既定ワーカー名。表示専用のサービスは含めない。
KNOWN_PROVIDERS = ("claude", "codex", "glm", "grok", "gemini", "opencode", "devin",
                   "muse", "opendesign", "commandcode", "vercel", "fireworks")
NON_ROUTING_PROVIDERS = frozenset(("openrouter", "deepseek", "kimi", "kimicode"))
CREDIT_SOON = timedelta(days=7)
STATUS_MAX_BYTES = 16 * 1024 * 1024
# コーディングに使えず、振り分けでは自動的に「監視のみ」扱いにする provider。
# 振り分けの対象のうち providers.Provider.recommendable = False のサービス。
AUTO_MONITOR_PROVIDERS = frozenset(("muse",))
# 利用規約で他の AI エージェントからの利用が認められない provider。
# 振り分け (line / hook / check) では常に stop にするが、off (監視のみ) 扱いには
# しない: mode 設定・カードのペース表示・使い切りモード (burn) は今までどおり。
# Gemini はサブエージェント利用が認められたため対象外 (現在この制限の provider は無い)。
NO_AGENT_PROVIDERS = frozenset()

# ワーカー名の制約。既定ワーカーの名前は status.json 由来の windows[].provider の
# 生の文字列なので、この条件を満たす名前だけを判定・表示に使う (format_line の
# 1 行は SessionStart フックで AI の文脈に入るため、怪しい文字列を載せない)。
# [routing.workers] のキー検証 (config._worker_map) も同じ正規表現を使う。
WORKER_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


def safe_worker_name(name: Any) -> bool:
    return isinstance(name, str) and WORKER_NAME_RE.fullmatch(name) is not None

# quota-gate と同じ: 判定は残り % ではなくペース判定 (status) で決める。
# 残り何 % より「このペースでリセットまで持つか」が大事なため。
PACE_VERDICT = {
    "exhausted": ("stop", "exhausted"),  # 使い切った
    "over": ("reserve", "over"),         # このペースだとリセット前に尽きる
    "tight": ("go", "tight"),            # ほぼ使い切れる。止めない
    "on_track": ("go", "on_track"),      # だいたい使い切る見込み
    "spare": ("boost", "spare"),         # 使い残しが出る見込み。積極的に使う
    "fresh": ("boost", "fresh"),         # リセット直後で枠が空いている
    "unknown": ("go", "unknown"),        # 判断材料が無い
}
SHORT_PACE_VERDICT = dict(PACE_VERDICT, on_track=("boost", "on_track"))
VERDICT_RANK = {"stop": 0, "reserve": 1, "go": 2, "boost": 3}
SHOW_STATUS = frozenset(("over", "tight", "spare", "exhausted", "fresh"))

DEFAULT_FLOOR_PERCENT = 5.0
DEFAULT_FLOOR_HOURS = 24.0
DEFAULT_STALE_MINUTES = 20

# fetched_at / updated_at がこれより未来なら、時計ずれか壊れた値として判定不能
# (stale) にする。数秒のずれは許容する。
STALE_FUTURE_TOLERANCE_SECONDS = 120.0

# 使い切りモード (burn) の状態ファイル。status.json と同じディレクトリ。
BURN_PATH = data_dir() / "routing-burn.json"
BURN_UNTIL_RESET = "until_reset"
BURN_RESET_SHIFT = timedelta(minutes=30)
OFF_PATH = data_dir() / "routing-off.json"


# ---------------------------------------------------------------- parsing helpers

def now_local() -> datetime:
    return datetime.now().astimezone()


def to_local(dt: datetime) -> datetime:
    try:
        return dt.astimezone()
    except (ValueError, OSError):
        return dt


def parse_dt(value: Any) -> Optional[datetime]:
    """ISO8601 文字列を tz-aware datetime へ。壊れていれば None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = to_local(dt)  # naive はローカル時刻扱い
    return dt


def norm_status(value: Any) -> str:
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("over", "tight", "on_track", "spare", "exhausted", "fresh"):
            return s
    return "unknown"


def norm_remaining(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) else None


def fmt_hhmm(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return to_local(dt).strftime("%H:%M")


def _fmt_dt(dt: Optional[datetime], now: datetime) -> Optional[str]:
    """リセット時刻などの表示。今日なら HH:MM、別の日なら MM/DD HH:MM。"""
    if dt is None:
        return None
    loc = to_local(dt)
    if loc.date() == to_local(now).date():
        return loc.strftime("%H:%M")
    return loc.strftime("%m/%d %H:%M")


def fmt_reset(value: Any, now: datetime) -> Optional[str]:
    """ISO8601 文字列 (または datetime) の表示用時刻。無ければ None。"""
    if isinstance(value, datetime):
        return _fmt_dt(value, now)
    return _fmt_dt(parse_dt(value), now)


def pct_str(remaining: Optional[float]) -> str:
    if remaining is None:
        return "?%"
    try:
        number = float(remaining)
    except (TypeError, ValueError, OverflowError):
        return "?%"
    if not math.isfinite(number):
        return "?%"
    return "%d%%" % round(number)


def parse_until(value: str, now: datetime) -> Optional[datetime]:
    """burn --until の値 (HH:MM か ISO8601) を解釈する。無効なら None。

    HH:MM は今日の時刻で、すでに過ぎていれば明日にする。
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 5 and text[2] == ":":
        try:
            hh, mm = int(text[:2]), int(text[3:])
        except ValueError:
            return None
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            return None
        from .pacing import _local_zone
        from zoneinfo import ZoneInfoNotFoundError
        try:
            zone = _local_zone()
        except (OSError, ValueError, ZoneInfoNotFoundError):
            zone = now.astimezone().tzinfo
        local_now = now.astimezone(zone)
        day = local_now.date()
        for _ in range(2):
            until = datetime(day.year, day.month, day.day, hh, mm, tzinfo=zone, fold=0)
            # A UTC round trip moves a nonexistent wall time forward by the gap.
            until = until.astimezone(timezone.utc).astimezone(zone)
            if until.astimezone(timezone.utc) > now.astimezone(timezone.utc):
                return until
            day += timedelta(days=1)
        return None
    dt = parse_dt(text)
    return to_local(dt) if dt is not None and dt > now else None


# ------------------------------------------------------------------ status 入力

def status_windows(status: Optional[dict]) -> List[dict]:
    """status.json の "windows" (表示フィルタ前の全窓) を dict のリストで返す。"""
    if not isinstance(status, dict):
        return []
    windows = status.get("windows")
    if windows is None:
        # windows を書く前のエンジン (別の Mac からのコピーなど) は表示中の cards で代用する
        windows = status.get("cards")
    if not isinstance(windows, list):
        return []
    return [w for w in windows if isinstance(w, dict)]


# リセット済みとみなした窓で、リセット前の期間の値なので捨てるキー
_PERIOD_KEYS = ("exhausts_at", "cautious_exhausts_at", "burst_exhausts_at",
                "projected_leftover", "leftover_tolerance", "ideal_used")


def rolled_entry(entry: dict, now: datetime) -> dict:
    """status.json の窓 1 枚。リセット時刻を過ぎていればリセット済み (使用 0%・fresh) にした写しを返す。

    status.json はリセット直前の値のまま次の取得まで残るため、判定・表示の前に
    その時点の now で直す。次のリセット時刻は resets_at + 窓の長さの倍数の推定値
    (長さが無ければ不明)。ローカル枠・リセット時刻が未来や不明の窓はそのまま返す。
    """
    if entry.get("kind") == "local":
        return entry
    reset = parse_dt(entry.get("resets_at"))
    if reset is None or reset > now:
        return entry
    rolled = {k: v for k, v in entry.items() if k not in _PERIOD_KEYS}
    rolled.update(used=0.0, remaining=100.0, status="fresh", reset_estimated=True)
    length = entry.get("length")
    if (not isinstance(length, bool) and isinstance(length, (int, float))
            and math.isfinite(length) and length > 0):
        periods = int((now - reset).total_seconds() // length) + 1
        rolled["resets_at"] = (reset + timedelta(seconds=length * periods)).isoformat()
    else:
        rolled["resets_at"] = None
    return rolled


def error_providers(status: Optional[dict]) -> Set[str]:
    """errors 配列に出てくる provider 名の集合 (canonical 名に整理する)。"""
    out: Set[str] = set()
    if not isinstance(status, dict):
        return out
    errors = status.get("errors")
    if not isinstance(errors, list):
        return out
    for err in errors:
        name = err.get("provider") if isinstance(err, dict) else err
        if not isinstance(name, str):
            continue
        # 旧形式の既定 ID は空白と大文字小文字を正規化する。追加 ID は設定どおりの綴り。
        provider = name.strip()
        if provider.lower() in KNOWN_PROVIDERS:
            out.add(provider.lower())
        elif account_identity(provider):
            out.add(provider)
    return out


def _age_seconds(timestamp: datetime, now: datetime) -> Optional[float]:
    """timestamp から now までの経過秒数。計算できないほど極端な値なら None。"""
    try:
        return (now - to_local(timestamp)).total_seconds()
    except (OverflowError, OSError, ValueError):
        return None


def _is_stale_window(entry: dict, stale_minutes: int, now: datetime) -> bool:
    """その窓の残量を信用しないなら True。stale_error キーに null/空以外が入っている、
    または fetched_at が stale_minutes より古い (壊れた fetched_at も信用しない)。
    fetched_at キーが無い窓は status.json 全体の新しさ判定 (load_status) に任せる。

    未来時刻は許容誤差 (STALE_FUTURE_TOLERANCE_SECONDS) を超えると時計ずれ・
    壊れた値とみなして True。stale_minutes が大きくても timedelta を作らず、
    秒数の数値比較で判定する。"""
    if entry.get("stale_error"):
        return True
    if "fetched_at" not in entry:
        return False
    fetched = parse_dt(entry.get("fetched_at"))
    if fetched is None:
        return True
    age = _age_seconds(fetched, now)
    if age is None or age < -STALE_FUTURE_TOLERANCE_SECONDS:
        return True
    return age > stale_minutes * 60


def load_status(path: Path, stale_minutes: int = DEFAULT_STALE_MINUTES,
                now: Optional[datetime] = None) -> Tuple[str, Optional[dict], str]:
    """status.json を読む。(state, data, detail) を返す。state は "ok" / "stale"。
    detail: missing / unreadable / broken / old / "" (paused は stale 扱いにしない)。
    ファイル I/O はここだけ (evaluate は純粋関数のまま)。"""
    if now is None:
        now = now_local()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fh.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > STATUS_MAX_BYTES:
                return "stale", None, "unreadable"
            raw = fh.read(STATUS_MAX_BYTES + 1)
            if len(raw) > STATUS_MAX_BYTES:
                return "stale", None, "unreadable"
            raw = raw.decode("utf-8")
    except FileNotFoundError:
        return "stale", None, "missing"
    except (OSError, ValueError, UnicodeError):
        return "stale", None, "unreadable"
    try:
        data = json.loads(raw)
    except ValueError:
        return "stale", None, "broken"
    if not isinstance(data, dict):
        return "stale", None, "broken"
    updated = parse_dt(data.get("updated_at"))
    if updated is None:
        # updated_at が無い・壊れている → 新しさを検証できないので stale
        return "stale", data, "broken"
    age = _age_seconds(updated, now)
    if age is None or age < -STALE_FUTURE_TOLERANCE_SECONDS:
        # 未来すぎる updated_at も新しさを検証できない (時計ずれ・壊れた値)
        return "stale", data, "broken"
    if age > stale_minutes * 60:
        return "stale", data, "old"
    return "ok", data, ""


def stale_time_str(path: Path, data: Optional[dict]) -> str:
    """stale 行の「何時時点」。updated_at から、無ければファイルの mtime。"""
    ts = fmt_hhmm(parse_dt(data.get("updated_at"))) if isinstance(data, dict) else None
    if ts is None:
        try:
            ts = datetime.fromtimestamp(os.stat(path).st_mtime).strftime("%H:%M")
        except OSError:
            ts = "--:--"
    return ts


# ------------------------------------------------------------------ burn 状態

@dataclass(frozen=True)
class BurnTarget:
    until: Union[datetime, str]
    window: Optional[str] = None


def _normalize_burn(value: Any) -> Any:
    if value == BURN_UNTIL_RESET:
        return value
    if isinstance(value, Mapping):
        if set(value) != {"until", "window"}:
            raise ValueError("invalid burn target")
        value = BurnTarget(value["until"], value["window"])
    if isinstance(value, BurnTarget):
        if value.window is None:
            return _normalize_burn(value.until)
        if not isinstance(value.window, str) or not value.window:
            raise ValueError("invalid burn window")
        dt = value.until if isinstance(value.until, datetime) else parse_dt(value.until)
        if dt is None:
            raise ValueError("invalid burn deadline")
        return BurnTarget(to_local(dt), value.window)
    if isinstance(value, datetime):
        return to_local(value)
    if isinstance(value, str):
        dt = parse_dt(value)
        if dt is not None:
            return to_local(dt)
    raise ValueError("invalid burn target")


def _burn_deadline(value: Any) -> Optional[datetime]:
    try:
        target = _normalize_burn(value)
    except (ValueError, TypeError):
        return None
    return target.until if isinstance(target, BurnTarget) else target if isinstance(target, datetime) else None


def _stored_burn(value: Any) -> Any:
    target = _normalize_burn(value)
    if isinstance(target, BurnTarget):
        return {"until": target.until.isoformat(), "window": target.window}
    return burn_value(target)


@contextmanager
def routing_state_lock():
    """両状態ファイルの読み取りと更新をコマンド間で直列化する。"""
    directory = BURN_PATH.parent
    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / "routing-state.lock", "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _strict_state(path: Path, kind: str) -> Any:
    """Validate existing state before a read-modify-write operation."""
    try:
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except FileNotFoundError:
            return {} if kind == "burn" else []
        if kind == "burn":
            if not isinstance(raw, dict):
                raise ValueError("invalid burn state")
            for name, value in raw.items():
                if not safe_worker_name(name):
                    raise ValueError("invalid burn worker")
                _normalize_burn(value)
        elif not isinstance(raw, list) or any(not safe_worker_name(name) for name in raw):
            raise ValueError("invalid off state")
        return raw
    except (OSError, ValueError, TypeError) as exc:
        try:
            display = "~/" + str(path.relative_to(Path.home()))
        except ValueError:
            display = str(path)
        raise OSError(t("routing.state_unreadable", path=display)) from exc


def load_burn(path: Path, now: Optional[datetime] = None, *, strict: bool = False) -> Dict[str, Any]:
    """有効な使い切りモード {ワーカー名: 期限}。壊れたファイル・期限切れは無視。"""
    if now is None:
        now = now_local()
    if strict:
        raw = _strict_state(path, "burn")
    else:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            return {}
    out: Dict[str, Any] = {}
    for name, until in (raw.items() if isinstance(raw, dict) else []):
        try:
            target = _normalize_burn(until)
        except (ValueError, TypeError):
            continue
        dt = _burn_deadline(target)
        if target == BURN_UNTIL_RESET or (dt is not None and dt > to_local(now)):
            out[str(name)] = target
    return out


def _write_burn(path: Path, data: Dict[str, Any]) -> None:
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(path, lambda handle: handle.write(encoded), mode=private_mode(path))


def _update_burn(path: Path, name: str, until: Optional[Any], now: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Lock a separate, stable inode: the data file itself is replaced on every write.
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            active = load_burn(path, now, strict=True)
            if until is None:
                active.pop(name, None)
            else:
                active[name] = _normalize_burn(until)
            _write_burn(path, {k: _stored_burn(v) for k, v in sorted(active.items())})
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def burn_value(value: Any) -> str:
    target = _normalize_burn(value)
    return target if target == BURN_UNTIL_RESET else (target.until if isinstance(target, BurnTarget) else target).isoformat()


def store_burn(path: Path, name: str, until: Any, now: Optional[datetime] = None) -> None:
    """使い切りモードを 1 件設定し、期限切れを掃除する。"""
    _update_burn(path, name, _normalize_burn(until), now if now is not None else now_local())


def clear_burn(path: Path, name: str, now: Optional[datetime] = None) -> None:
    """使い切りモードを 1 件解除し、期限切れを掃除する。"""
    _update_burn(path, name, None, now if now is not None else now_local())



def reconcile_burn(path: Path, clear_targets: Dict[str, Any],
                   lock_targets: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now if now is not None else now_local()
    path.parent.mkdir(parents=True, exist_ok=True)
    with routing_state_lock():
        with path.with_name(path.name + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                active = load_burn(path, now, strict=True)
                changed = False
                for name, expected in clear_targets.items():
                    if name in active and active[name] == _normalize_burn(expected):
                        del active[name]
                        changed = True
                for name, target in lock_targets.items():
                    if active.get(name) == BURN_UNTIL_RESET:
                        active[name] = _normalize_burn(target)
                        changed = True
                if changed:
                    _write_burn(path, {k: _stored_burn(v) for k, v in sorted(active.items())})
                return active
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

def load_off(path: Path) -> Set[str]:
    """監視のみのワーカー名を読む。"""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return set()
    return {name for name in raw if safe_worker_name(name)} if isinstance(raw, list) else set()


def _write_off(path: Path, names: Set[str]) -> None:
    encoded = (json.dumps(sorted(names), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(path, lambda handle: handle.write(encoded), mode=private_mode(path))


def store_off(path: Path, name: str) -> None:
    names = set(_strict_state(path, "off"))
    names.add(name)
    _write_off(path, names)


def clear_off(path: Path, name: str) -> None:
    names = set(_strict_state(path, "off"))
    names.discard(name)
    _write_off(path, names)


# ------------------------------------------------------------------ 判定

@dataclass
class WorkerResult:
    """ワーカー 1 件ぶんの判定。"""

    name: str
    verdict: str                     # stop | reserve | go | boost | unknown
    reason: str                      # exhausted / below_floor / over / burst / tight / on_track /
                                     # spare / fresh / unknown / burn / credits (有料クレジットで継続) /
                                     # stale / missing / error /
                                     # no_agent (他の AI エージェントには利用不可) / disabled (監視のみ) /
                                     # free / full / queued / unreachable (local 枠)
    windows: List[str] = field(default_factory=list)  # 判定に使った窓 id
    remaining: Optional[float] = None   # 代表窓の残り %
    status: Optional[str] = None        # 代表窓のペース判定
    resets_at: Optional[str] = None     # 代表窓のリセット時刻 (ISO8601)
    exhausts_at: Optional[str] = None   # 代表窓の枯渇見込み時刻 (ISO8601, over のとき)
    burn_until: Optional[str] = None    # 使い切りモードの期限 (ISO8601, 有効なときだけ)
    stale: bool = False
    provider: str = ""                  # リセット権表示用の provider 名 (一意でないとき "")
    local: Optional[Dict[str, int]] = None  # local 枠のとき {running, waiting, capacity}
    slack: Optional[int] = None         # 余り (残り % − リセットまでの時間 %)。最小。base quota 適用時は比較に残った窓の最小
    slack_window: Optional[float] = None  # その余りの窓の長さ (秒)
    window: Optional[str] = None  # 代表窓の ID

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "name": self.name, "verdict": self.verdict, "reason": self.reason,
            "windows": list(self.windows), "window": self.window, "remaining": self.remaining,
            "status": self.status, "resets_at": self.resets_at,
            "exhausts_at": self.exhausts_at, "burn_until": self.burn_until,
            "stale": self.stale, "provider": self.provider,
        }
        if self.local:
            # local 枠のときだけ載せる (ほかのワーカーの JSON 形状は変えない)
            out["local"] = dict(self.local)
        return out


@dataclass
class RoutingResult:
    """evaluate() の結果 (line / check / status.json の "routing" の材料)。"""

    workers: List[WorkerResult] = field(default_factory=list)
    at: Optional[str] = None  # status.json の updated_at (ISO8601)
    reset_credits: Dict[str, int] = field(default_factory=dict)  # provider → 期限内の権数
    holds: Dict[str, str] = field(default_factory=dict)  # reserve(over) の窓 id → resets_at
    spare_holds: Dict[str, str] = field(default_factory=dict)  # spare boost の窓 id → resets_at
    burst_holds: Dict[str, str] = field(default_factory=dict)  # burst の窓 id → 保持期限 (ISO8601)
    burst_resets: Dict[str, str] = field(default_factory=dict)  # burst の窓 id → 判定時の resets_at
    reset_credit_expires: Dict[str, str] = field(default_factory=dict)

    def worker(self, name: str) -> Optional[WorkerResult]:
        for w in self.workers:
            if w.name == name:
                return w
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "at": self.at,
            "reset_credits": dict(self.reset_credits),
            "reset_credit_expires": dict(self.reset_credit_expires),
            "holds": dict(self.holds),
            "spare_holds": dict(self.spare_holds),
            "burst_holds": dict(self.burst_holds),
            "burst_resets": dict(self.burst_resets),
            "workers": [w.to_dict() for w in self.workers],
        }


def _status_reset_credits(status: Optional[dict], now: datetime) -> Dict[str, int]:
    """期限内のリセット権の数 {provider: 件数}。表示だけに使う (判定は変えない)。"""
    out: Dict[str, int] = {}
    rc = status.get("reset_credits") if isinstance(status, dict) else None
    if not isinstance(rc, dict):
        return out
    for prov, items in rc.items():
        n = 0
        for it in items if isinstance(items, list) else []:
            exp = parse_dt(it.get("expires_at")) if isinstance(it, dict) else None
            if exp is None or to_local(exp) > now:
                n += 1
        if n:
            out[str(prov)] = n
    return out


def _status_reset_credit_expires(status: Optional[dict], now: datetime) -> Dict[str, str]:
    """各 provider の有効なリセット権のうち最短の既知期限。"""
    rc = status.get("reset_credits") if isinstance(status, dict) else None
    if not isinstance(rc, dict):
        return {}
    out: Dict[str, str] = {}
    for provider, items in rc.items():
        dates = [exp for item in (items if isinstance(items, list) else [])
                 if isinstance(item, dict)
                 for exp in [parse_dt(item.get("expires_at"))]
                 if exp is not None and exp > now]
        if dates:
            out[str(provider)] = min(dates).isoformat()
    return out


# ------------------------------------------------------------------ local 枠

def _local_number(entry: dict, key: str) -> Optional[int]:
    """local 枠の数値項目。bool や非数・壊れた値は None。"""
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        return None
    return int(value)


def local_fields(entry: dict) -> Optional[Dict[str, int]]:
    """local 枠 (kind="local") の窓なら {running, waiting, capacity} を返す。
    値が壊れているときも 0 詰めで返す (表示を落とさない)。ほかの窓なら None。"""
    if entry.get("kind") != "local":
        return None
    return {key: (_local_number(entry, key) or 0)
            for key in ("running", "waiting", "capacity")}


def judge_local(entry: dict) -> Tuple[str, str]:
    """ローカル LLM サーバー (kind="local" の窓) 1 台の判定。

    届かない・401・解析失敗 (error) → stop (unreachable)、待ちあり →
    stop (queued)、running >= capacity → reserve (full)、それ以外 →
    boost (free)。残量 % もリセットも無いのでペース判定は使わない。
    """
    if entry.get("error") or entry.get("stale_error"):
        return "stop", "unreachable"
    running = _local_number(entry, "running")
    waiting = _local_number(entry, "waiting")
    capacity = _local_number(entry, "capacity")
    if running is None or waiting is None or capacity is None or capacity < 1:
        return "stop", "unreachable"
    if waiting > 0:
        return "stop", "queued"
    if running >= capacity:
        return "reserve", "full"
    return "boost", "free"


def _long_window(entry: dict) -> bool:
    """24 時間以上の窓か (length が無い・壊れている窓は対象外)。"""
    length = entry.get("length")
    return (not isinstance(length, bool) and isinstance(length, (int, float))
            and math.isfinite(length) and length >= 24 * 3600)


def _burst_active(entry: dict, now: datetime, long_margin_minutes: float) -> bool:
    """直近 2 時間の勢いでリセット前に尽きる (burst) か。

    24 時間以上の窓だけを対象にし、fresh (リセット直後) は除く。
    リセットまで long_margin_minutes 以内に尽きるだけなら burst にしない
    (over_rounding と同じ形)。
    """
    if not _long_window(entry) or norm_status(entry.get("status")) in ("fresh", "exhausted"):
        return False
    reset = parse_dt(entry.get("resets_at"))
    burst = parse_dt(entry.get("burst_exhausts_at"))
    return (reset is not None and burst is not None and now < burst
            and (reset - burst).total_seconds() > long_margin_minutes * 60)


def _burst_held(entry: dict, wid: Any, now: datetime, reset: Optional[datetime],
                burst_holds: dict, burst_resets: dict) -> bool:
    """同じリセットの間、burst の reserve を保持期限まで保つ。"""
    if not _long_window(entry) or norm_status(entry.get("status")) in ("fresh", "exhausted"):
        return False
    if not isinstance(wid, str) or reset is None:
        return False
    until = parse_dt(burst_holds.get(wid))
    held_reset = parse_dt(burst_resets.get(wid))
    return (until is not None and until > now
            and held_reset is not None and held_reset == reset)


def _ahead_of_pace(entry: dict) -> bool:
    """使用率がペース線 (経過時間どおりに使ったときの使用率 ideal_used) より上なら True。

    直近の使い方が落ち着いていると、見込みでは「使い残しが出る (spare)」になっても、
    期間全体の平均の速さのままならリセット前に尽きる。その状態で boost
    (積極的に使う) にすると、余っていない枠に作業が集まる (2026-11-12、Devin の
    週間枠 65% 使用・ペース線 59% で boost になり、20 分で 21% 減った)。"""
    used, ideal = entry.get("used"), entry.get("ideal_used")
    return (all(not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)
                for v in (used, ideal))
            and used > ideal)


def _judge(entry: dict, floor_percent: float, floor_hours: float, now: datetime, holds: dict,
           margin_minutes: Optional[float], long_margin_minutes: float,
           spare_holds: dict, burst_holds: dict, burst_resets: dict) -> Tuple[str, str]:
    """窓 1 枚の判定。前回の reserve / spare / burst は同じリセットの間だけ保持する。
    boost になる判定でも、使用率がペース線より上なら go に下げる (ahead_of_pace)。"""
    verdict, reason = _judge_raw(entry, floor_percent, floor_hours, now, holds, margin_minutes,
                                 long_margin_minutes, spare_holds, burst_holds, burst_resets)
    if verdict == "boost" and reason in ("spare", "on_track") and _ahead_of_pace(entry):
        return "go", "ahead_of_pace"
    return verdict, reason


def _judge_raw(entry: dict, floor_percent: float, floor_hours: float, now: datetime, holds: dict,
               margin_minutes: Optional[float], long_margin_minutes: float,
               spare_holds: dict, burst_holds: dict, burst_resets: dict) -> Tuple[str, str]:
    """_judge の本体 (ペース線による boost の下げは _judge で掛ける)。"""
    if entry.get("kind") == "local":
        return judge_local(entry)
    st = norm_status(entry.get("status"))
    if st == "exhausted":
        return "stop", "exhausted"
    length = entry.get("length")
    short = (not isinstance(length, bool) and isinstance(length, (int, float))
             and math.isfinite(length) and 0 < length < 24 * 3600)
    margin = (margin_minutes * 60 if margin_minutes is not None else length * 0.1) if short else None
    rem = norm_remaining(entry.get("remaining"))
    if rem is not None and rem < floor_percent:
        reset = parse_dt(entry.get("resets_at"))
        floor_seconds = margin if short else floor_hours * 3600
        if floor_hours == 0 or reset is None or (reset - now).total_seconds() >= floor_seconds:
            return "stop", "below_floor"
    # burst は over の判定より先に見る (over_near_reset でも burst を優先する)。
    wid = entry.get("id")
    reset = parse_dt(entry.get("resets_at"))
    if _burst_active(entry, now, long_margin_minutes) \
            or _burst_held(entry, wid, now, reset, burst_holds, burst_resets):
        return "reserve", "burst"
    if st == "over" and not short:
        exhaust = parse_dt(entry.get("exhausts_at"))
        if (_long_window(entry) and reset is not None and exhaust is not None
                and 0 <= (reset - exhaust).total_seconds() <= long_margin_minutes * 60):
            return "go", "over_near_reset"
        return "reserve", "over"
    if st == "over":
        exhaust = parse_dt(entry.get("exhausts_at"))
        if reset is None or exhaust is None:
            return "reserve", "over"
        old_reset = parse_dt(holds.get(wid))
        threshold = margin * 2 / 3 if old_reset == reset else margin
        if (reset - exhaust).total_seconds() < threshold:
            return "go", "over_near_reset"
        return "reserve", "over"
    cautious = parse_dt(entry.get("cautious_exhausts_at"))
    if (not short and st in ("tight", "on_track", "spare") and reset is not None
            and cautious is not None and (reset - cautious).total_seconds() > long_margin_minutes * 60):
        # 使用率の端数 (最大 1%) を見込むとリセット前に尽きる。境界では go にしない
        return "reserve", "over_rounding"
    leftover, tolerance = entry.get("projected_leftover"), entry.get("leftover_tolerance")
    if (st in ("tight", "on_track") and reset is not None
            and parse_dt(spare_holds.get(wid)) == reset
            and all(not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)
                    for v in (leftover, tolerance))
            and leftover > 0.75 * tolerance):
        return "boost", "spare"
    return (SHORT_PACE_VERDICT if short else PACE_VERDICT).get(st, ("go", "unknown"))


def _match_windows(patterns: List[str], windows: List[dict]) -> List[dict]:
    """ワーカーの窓指定 (id 完全一致 or 末尾 * の前方一致) に合う独立窓だけ返す。
    part_of 付きの内訳窓はどの指定でも判定に入れない。判定専用の窓
    (ROUTING_ONLY_WINDOWS。devin:free など) と表示専用の窓 (DISPLAY_ONLY_WINDOWS。
    claude:weekly_routines) は id を名指ししたときだけ入れ、"devin:*" のような
    前方一致では拾わない (有料の Lightning を無料枠の制限で止めない)。"""
    out: List[dict] = []
    for w in windows:
        if w.get("part_of"):
            continue
        wid = w.get("id")
        if not isinstance(wid, str):
            continue
        provider = _pattern_provider(wid)
        extra = provider is not None and account_identity(provider) is not None
        for p in patterns:
            if not isinstance(p, str) or not p:
                continue
            if extra and _pattern_provider(p) != provider:
                continue  # 追加アカウントは provider ID まで明示して照合する
            if p.endswith("*"):
                if wid.startswith(p[:-1]) and wid not in _NAMED_ONLY_WINDOWS:
                    out.append(w)
                    break
            elif wid == p:
                out.append(w)
                break
    return out


def _pattern_provider(pattern: object) -> Optional[str]:
    """窓指定 ("opencode:5h" / "grok:*") の provider 部分。取れなければ None。"""
    if not isinstance(pattern, str) or ":" not in pattern:
        return None
    return pattern.split(":", 1)[0] or None


def _vanished_ok_providers(matched: List[dict], windows: List[dict]) -> Set[str]:
    """名指しの窓が欠けても残りで判定してよい provider。API の窓が 1 つ以上一致し、
    その provider の独立窓 (内訳・判定専用・表示専用を除く) がすべて一致しているもの。"""
    def wid(w: dict) -> Optional[str]:
        value = w.get("id")
        return value if isinstance(value, str) else None

    matched_ids = {wid(w) for w in matched}
    out: Set[str] = set()
    for w in matched:
        provider = w.get("provider")
        if not isinstance(provider, str) or wid(w) in ROUTING_ONLY_WINDOWS:
            continue
        if all(wid(o) in matched_ids for o in windows
               if o.get("provider") == provider and not o.get("part_of")
               and wid(o) not in _NAMED_ONLY_WINDOWS):
            out.add(provider)
    return out


def _worker_providers(name: str, patterns: List[str]) -> Set[str]:
    """ワーカーのデータ元 provider 名の集合 (窓 id の ':' 前で判断する)。
    gemini:argon は gemini provider のデータなので、gemini の取得失敗で
    一緒に unknown になる (quota-gate の argon/agclaude 扱いと同じ)。
    local 枠 ("local:myserver") だけは台ごとに別データなので、':' で切らずに
    窓 id そのもの (= status.json の provider 名) を使う。"""
    if not patterns:
        return {name}
    out: Set[str] = set()
    for p in patterns:
        if not (isinstance(p, str) and p):
            continue
        out.add(p if p.startswith("local:") and not p.endswith("*")
                else p.split(":", 1)[0])
    return out or {name}


def routing_worker(name: str, patterns: List[str]) -> bool:
    """evaluate と mode 一覧で共通の対象判定。

    残高専用プロバイダ (openrouter など) と同名のワーカーは、そのデータでは
    判定できないので通常は対象外。ただし local 枠だけを束ねる場合
    (例: deepseek = ["local:myserver"]、手元の deepseek 互換サーバー) は名前が
    重なっても意味が明らかなので許す。"""
    if name in NON_ROUTING_PROVIDERS:
        return local_only_worker(patterns)
    return (not patterns
            or any(p.split(":", 1)[0] not in NON_ROUTING_PROVIDERS
                   for p in patterns))


def local_only_worker(patterns: List[str]) -> bool:
    """窓指定が local 枠 ("local:<名前>") だけのワーカーか。
    こういうワーカーは残量の概念が無いので、使い切りモード (burn) の
    reserve/stop → boost の格上げ対象外 (evaluate と mode/burn の CLI 共通)。"""
    return bool(patterns) and all(isinstance(p, str) and p.startswith("local:")
                                  for p in patterns)


def _one_provider(providers: Set[str]) -> str:
    return next(iter(providers)) if len(providers) == 1 else ""


def _is_credit_balance(balance: Any, provider: str, *, allow_stale: bool = False) -> bool:
    """balances の 1 要素が、その provider の有効なクレジット残高か。

    基本は currency == "credits"・label なし (プランの利用枠の残り分ではなく、
    本物のクレジット残高)。devin だけは例外で、overageBalanceMicros が追加利用
    残高のみを返すため currency == "USD" を label の有無を問わずクレジット残高と
    みなす (claude・openrouter 等の他 provider の USD 表示には効かない)。
    どちらも有限数・amount > 0 を条件とする。allow_stale=False (既定・振り分け
    判定) では stale_error 付きを除外し、allow_stale=True (last-good カード表示)
    では前回取得時の残高をそのまま使う。
    判定条件はここ 1 か所に置き、_credit_balance と credit_providers から使う。
    """
    if not isinstance(balance, dict) or balance.get("provider") != provider:
        return False
    currency = balance.get("currency")
    if currency == "credits":
        # codex は利用枠の残り分 (individual limit) も currency="credits" で載せるが、
        # そちらは label 付き。クレジット残高 (credits.balance) は label なし。
        if balance.get("label"):
            return False
    elif not (provider == "devin" and currency == "USD"):
        return False
    if not allow_stale and balance.get("stale_error"):
        return False
    amount = norm_remaining(balance.get("amount"))
    return amount is not None and amount > 0


def _credit_balance(status: Optional[dict], provider: str) -> Optional[float]:
    """status.json の balances にある、その provider の有効なクレジット残高。
    見つからなければ None。"""
    balances = status.get("balances") if isinstance(status, dict) else None
    if not isinstance(balances, list):
        return None
    for balance in balances:
        if _is_credit_balance(balance, provider):
            return norm_remaining(balance.get("amount"))
    return None


def credit_providers(use_credits: Any, balances: Any) -> frozenset:
    """use_credits に入っていて、有効なクレジット残高がある provider 名の集合。

    balances は status.json の balances と同じ形の dict のリスト
    ([{provider, currency, amount, label, stale_error, ...}])。
    条件は _is_credit_balance(allow_stale=True) と同じ (currency == "credits"・
    label なし・amount > 0。devin は USD も可)。表示側で「上限到達」を「クレジット使用」に
    置き換えてよい provider を求めるのに使う (取得失敗中の last-good 表示でも
    前回取得時の残高からクレジット使用表示を保つ)。
    """
    targets = {p for p in (use_credits or ()) if isinstance(p, str)}
    if not targets or not isinstance(balances, list):
        return frozenset()
    return frozenset(
        balance["provider"] for balance in balances
        if isinstance(balance, dict)
        and isinstance(balance.get("provider"), str)
        and balance["provider"] in targets
        and _is_credit_balance(balance, balance["provider"], allow_stale=True))


def _glob_providers(token: str, available: Optional[Iterable[str]] = None) -> Set[str]:
    """"muse*" / "mus*" のような ':' の無い前方一致指定を、窓の照合と同じく
    前方一致する既知 provider 名に解決する (該当なしならそのまま)。"""
    if not token.endswith("*") or ":" in token:
        return {token}
    from .config import PROVIDERS
    prefix = token[:-1]
    matched = {p for p in set(PROVIDERS) | set(available or ()) if isinstance(p, str) and p.startswith(prefix)}
    return matched or {token}


def auto_monitor_workers(specs: Dict[str, List[str]]) -> Set[str]:
    """データ元が AUTO_MONITOR_PROVIDERS だけのワーカー名 (自動で監視のみ)。
    利用者の routing mode 設定 (routing-off.json) とは別に、常に監視のみ扱い。
    データ元は evaluate と同じく残高専用 provider の窓指定を除いて数える。"""
    return _providers_only_workers(specs, AUTO_MONITOR_PROVIDERS)


def no_agent_workers(specs: Dict[str, List[str]]) -> Set[str]:
    """データ元が NO_AGENT_PROVIDERS だけのワーカー名 (他の AI エージェントには
    使わせない)。evaluate はこれらのワーカーの verdict を常に stop にするが、
    off (監視のみ) にはしない: mode 設定・カード表示・burn は今までどおり。
    数え方は auto_monitor_workers と同じ (残高専用 provider を除き、glob も解決)。"""
    return _providers_only_workers(specs, NO_AGENT_PROVIDERS)


def _providers_only_workers(specs: Dict[str, List[str]], targets: Set[str]) -> Set[str]:
    """データ元が targets だけのワーカー名。データ元は evaluate と同じく
    残高専用 provider の窓指定を除いて数え、"muse*" / "gem*" などの
    前方一致指定も既知 provider 名に解決する。"""
    out: Set[str] = set()
    for name, patterns in specs.items():
        original = [p for p in (patterns or []) if isinstance(p, str)]
        kept = [p for p in original if p.split(":", 1)[0] not in NON_ROUTING_PROVIDERS]
        if original and not kept:
            continue
        providers = {q for pr in _worker_providers(name, kept)
                     for q in _glob_providers(pr)} - NON_ROUTING_PROVIDERS
        if providers and providers <= targets:
            out.add(name)
    return out


def effective_off(routing_cfg: "Routing", off: Optional[Set[str]],
                  status: Optional[dict] = None) -> Set[str]:
    """保存済みの監視のみ (off) に、自動で監視のみのワーカーを足した集合。
    [routing.workers] 未指定なら既定ワーカー (status にある provider 名) で判定する
    (status が無ければ自動対象も出ない)。"""
    configured = getattr(routing_cfg, "workers", None)
    specs: Dict[str, List[str]] = dict(configured or default_workers(status))
    return set(off or ()) | auto_monitor_workers(specs)


def off_providers(routing_cfg: "Routing", off: Optional[Set[str]],
                  available: Optional[Iterable[str]] = None) -> Set[str]:
    """監視のみ (mode = off) に設定されているデータ元 provider 名の集合。

    provider は「それを使うワーカーが 1 つ以上あり、全員が監視のみ」のときだけ
    入れる (gemini:argon だけ監視のみでも gemini 全体は外さない)。
    [routing.workers] 未指定のときは、ワーカー名 = provider 名とみなす。
    AUTO_MONITOR_PROVIDERS (Muse) は設定に関係なく常に入る
    (コーディングに使えず、「今使う先」からも常に外れているため)。
    表示 (カードの「監視のみ」バッジ) と「今使う先」の候補除外に使う。"""
    out: Set[str] = set(AUTO_MONITOR_PROVIDERS)
    if not off:
        return out
    specs: Dict[str, List[str]] = dict(getattr(routing_cfg, "workers", None) or {})
    for name in off:
        if safe_worker_name(name):
            specs.setdefault(name, [])
    users: Dict[str, Set[str]] = {}
    for name, patterns in specs.items():
        patterns = [p for p in (patterns or []) if isinstance(p, str)]
        for raw in _worker_providers(name, patterns):
            for provider in _glob_providers(raw, available):
                if "*" not in provider:
                    users.setdefault(provider, set()).add(name)
    out |= {provider for provider, names in users.items()
            if names <= off and provider.split("@", 1)[0] not in NON_ROUTING_PROVIDERS
            and not provider.startswith("local:")}
    return out


def burn_providers(routing_cfg: "Routing", burn: Optional[Any],
                   now: Optional[datetime] = None,
                   available: Optional[Iterable[str]] = None) -> Set[str]:
    """有効な使い切り対象のワーカーに紐づく provider を返す。"""
    if isinstance(burn, Mapping):
        ref_now = to_local(now if now is not None else now_local())
        names = set()
        for name, value in burn.items():
            expiry = _burn_deadline(value)
            if safe_worker_name(name) and (value == BURN_UNTIL_RESET or
                                           (expiry is not None and to_local(expiry) > ref_now)):
                names.add(name)
    elif isinstance(burn, Iterable) and not isinstance(burn, (str, bytes)):
        names = {name for name in burn if safe_worker_name(name)}
    else:
        return set()
    configured = getattr(routing_cfg, "workers", None)
    specs = dict(configured) if configured else {name: [] for name in names}
    monitored = auto_monitor_workers(specs)
    out: Set[str] = set()
    for name, patterns in specs.items():
        if name not in names or not safe_worker_name(name) or name in monitored:
            continue
        patterns = [p for p in (patterns or []) if isinstance(p, str)]
        if local_only_worker(patterns) or not routing_worker(name, patterns):
            continue
        for raw in _worker_providers(name, patterns):
            for provider in _glob_providers(raw, available):
                base = provider.split("@", 1)[0]
                if ("*" not in provider
                        and (safe_worker_name(provider) or account_identity(provider) is not None)
                        and provider != "local" and not provider.startswith("local:")
                        and base not in NON_ROUTING_PROVIDERS
                        and base not in AUTO_MONITOR_PROVIDERS):
                    out.add(provider)
    return out


def _incomplete_fetches(status: Optional[dict]) -> Dict[str, dict]:
    fetches = status.get("provider_fetches") if isinstance(status, dict) else None
    if not isinstance(fetches, dict):
        return {}
    return {provider: info for provider, info in fetches.items()
            if isinstance(provider, str) and provider.partition("@")[0] == "claude"
            and isinstance(info, dict)
            and (info.get("missing_windows") or info.get("exhausted_window_resets"))}


def _incomplete_worker(name: str, providers: Set[str], matched: List[dict], mine: List[dict],
                       fetches: Dict[str, dict], now: datetime) -> Optional[WorkerResult]:
    """利用率が欠けた共通枠は、他の窓や burn から利用可と判断しない。"""
    if not fetches:
        return None
    relevant = providers | {w["provider"] for w in matched}
    held = []
    missing = set()
    for provider in sorted(relevant & fetches.keys()):
        info = fetches[provider]
        keys = info.get("missing_windows")
        if isinstance(keys, list) and any(key in keys for key in CLAUDE_BASE_WINDOW_KEYS):
            missing.add(provider)
        old = info.get("exhausted_window_resets")
        if isinstance(old, dict):
            for key in sorted(CLAUDE_BASE_WINDOW_KEYS):
                reset = parse_dt(old.get(key))
                if reset is not None and reset > now:
                    held.append((reset, f"{provider}:{key}"))
    ids = [w["id"] for w in matched]
    if held:
        reset, wid = max(held)
        return WorkerResult(name, "stop", "exhausted", windows=[*ids, wid], window=wid,
                            remaining=0, status="exhausted", resets_at=reset.isoformat(),
                            provider=_one_provider(providers))
    if not missing:
        return None
    exhausted = next((w for w in matched if norm_status(w.get("status")) == "exhausted"), None)
    entry = exhausted or next((w for w in matched + mine if w["provider"] in missing), {})
    return WorkerResult(name, "stop" if exhausted else "unknown",
                        "exhausted" if exhausted else "missing", windows=ids,
                        window=entry.get("id"), remaining=norm_remaining(entry.get("remaining")),
                        resets_at=entry.get("resets_at") if isinstance(entry.get("resets_at"), str) else None,
                        provider=_one_provider(providers))


def default_workers(status: Optional[dict]) -> Dict[str, List[str]]:
    """[routing.workers] 未指定の既定: 取得できている provider ごとに、その
    provider 名で「その provider の独立窓 (part_of なし) すべて」。
    判定専用の窓 (ROUTING_ONLY_WINDOWS。devin:free など) と表示専用の窓
    (DISPLAY_ONLY_WINDOWS) は、"<provider>:*" が拾わないのと同じ理由で既定にも
    入れない ([routing.workers] で id を名指ししたときだけ使う)。名前は status.json 由来の生の文字列なので、
    安全な形のものだけ採用する。"""
    windows = status_windows(status)
    present: List[str] = []
    for w in windows:
        p = w.get("provider")
        if isinstance(p, str) and p and p not in NON_ROUTING_PROVIDERS and p not in present and safe_worker_name(p):
            present.append(p)
    for p in error_providers(status):
        if p in KNOWN_PROVIDERS and p not in present:
            present.append(p)
    for p in _incomplete_fetches(status):
        if p not in present and safe_worker_name(p):
            present.append(p)
    ordered = [p for p in KNOWN_PROVIDERS if p in present] \
        + [p for p in present if p not in KNOWN_PROVIDERS]
    return {
        p: [w["id"] for w in windows
            if w.get("provider") == p and not w.get("part_of")
            and isinstance(w.get("id"), str)
            and w["id"] not in _NAMED_ONLY_WINDOWS]
        for p in ordered
    }


def _judge_all(entries: List[dict], floor_percent: float, floor_hours: float, now: datetime,
               previous_holds: dict, margin_minutes: Optional[float], holds: Dict[str, str],
               long_margin_minutes: float, previous_spare_holds: dict,
               spare_holds: Dict[str, str], previous_burst_holds: dict,
               burst_holds: Dict[str, str], previous_burst_resets: dict,
               burst_resets: Dict[str, str]) -> List[Tuple[dict, str, str]]:
    """全窓を判定して holds / spare_holds / burst_holds の状態更新をし、
    (窓, verdict, reason) のリストを返す。代表窓の選び直し (base quota の例外)
    で判定を再計算しなくて済むように、判定結果をまとめて返す。"""
    judged: List[Tuple[dict, str, str]] = []
    for entry in entries:
        verdict, reason = _judge(entry, floor_percent, floor_hours, now, previous_holds, margin_minutes,
                                 long_margin_minutes, previous_spare_holds,
                                 previous_burst_holds, previous_burst_resets)
        wid, reset = entry.get("id"), entry.get("resets_at")
        if isinstance(wid, str):
            holds.pop(wid, None)
            spare_holds.pop(wid, None)
            reset_dt = parse_dt(reset)
            if verdict == "reserve" and reason == "over" and reset_dt is not None and reset_dt > now:
                holds[wid] = reset
            if verdict == "boost" and reason == "spare" and reset_dt is not None and reset_dt > now:
                spare_holds[wid] = reset
            if verdict == "reserve" and reason == "burst" and reset_dt is not None and reset_dt > now:
                # burst が出た周回は期限を now+30 分に更新する。保持由来なら前回の期限を保つ。
                if _burst_active(entry, now, long_margin_minutes):
                    burst_holds[wid] = (now + timedelta(minutes=30)).isoformat()
                burst_resets[wid] = reset
            else:
                burst_holds.pop(wid, None)
                burst_resets.pop(wid, None)
        judged.append((entry, verdict, reason))
    return judged


def _worst_rank(entry: dict, verdict: str) -> Tuple[int, float]:
    """worst 選びの順位 (verdict の悪い順、同順なら残量が少ない方が悪い)。"""
    rem = norm_remaining(entry.get("remaining"))
    return (VERDICT_RANK[verdict], rem if rem is not None else float("inf"))


def _pick_worst(judged: List[Tuple[dict, str, str]]) -> Optional[Tuple[dict, str, str]]:
    """代表窓 = 一番悪い判定の窓 (stop < reserve < go < boost、同順なら残量が少ない方)。"""
    if not judged:
        return None
    return min(judged, key=lambda item: _worst_rank(item[0], item[1]))


# 一部の provider は月間クレジットのプールと短期のレート制限を別の窓で持つ
# (OpenCode Go / Command Code Go の 5 時間・週間・30 日)。30 日リセットの窓を
# 実質の上限 (base quota)、短期窓をその消費速度の上限として扱う: アカウントごとに
# base と短期窓が揃っているときは、stop していない短期窓を worst 比較から外す
# (pace over・burst・端数だけでは base に余裕があれば reserve にしない)。
# stop した短期窓・判定専用の窓 (opencode:free など)・ほかの provider の窓は
# 比較に残す。対象は provider 名ではなく窓の長さ (28 日以上) で決める。
def _base_quota_candidates(
        judged: List[Tuple[dict, str, str]]) -> Optional[List[Tuple[dict, str, str]]]:
    """base quota の例外を適用した候補窓のリスト (適用しないなら None)。

    30 日リセットの枠を持つ provider のアカウント (`opencode` / `opencode@work` /
    `commandcode@work` など) ごとに、30 日枠と短期窓の両方が判定対象にあるときだけ、
    そのアカウントの stop していない短期窓を worst 比較から外したリストを返す。
    どれが 30 日枠・短期窓かは窓の長さで決める (models.monthly_base_map。カード表示・
    余り通知と共有)。該当が無ければ None (従来の worst-of)。例外を適用しても、
    stop した短期窓・判定専用の free 窓・ほかの provider の窓は候補に残る。"""
    shorts = monthly_base_map((entry.get("id"), entry.get("provider"), entry.get("part_of"),
                               entry.get("length")) for entry, _verdict, _reason in judged)
    if not shorts:
        return None
    return [item for item in judged
            if item[1] == "stop" or item[0].get("id") not in shorts]


def _pick_worker(judged: List[Tuple[dict, str, str]], entries: List[dict],
                 now: datetime) -> Tuple[Optional[Tuple[dict, str, str]],
                                         Tuple[Optional[int], Optional[float]]]:
    """代表窓と余りを選ぶ。base quota の例外が効くときは、比較から外した短期窓を
    余りの計算からも外す (判定専用窓は合成された長さなので pick_slack が外す)。"""
    candidates = _base_quota_candidates(judged)
    picked = _pick_worst(candidates if candidates is not None else judged)
    if picked is None:
        return None, (None, None)
    entry = picked[0]
    if candidates is not None:
        # 判定専用窓 (合成された長さ) は pick_slack が外す。30 日枠に寄せて比較から外した短期窓は、余りの計算からも外す
        kept = {id(item[0]) for item in candidates}
        dropped = {item[0].get("id") for item in judged if id(item[0]) not in kept}
        return picked, pick_slack([e for e in entries if e.get("id") not in dropped], now)
    return picked, pick_slack(entries, now)


def _burn_reset_entry(status: Optional[dict], routing_cfg: "Routing", name: str, now: datetime) -> Optional[dict]:
    result = evaluate(status, routing_cfg, {}, now)
    worker = next ( (w for w in result.workers if w.name == name), None )
    if worker is None or worker.verdict == "unknown" or not worker.window:
        return None
    windows = [rolled_entry(w, now) for w in status_windows(status)]
    entry = next((w for w in windows if w.get("id") == worker.window), None)
    if (entry is None or entry.get("provider") in error_providers(status)
            or _is_stale_window(entry, int(getattr(routing_cfg, "stale_minutes", DEFAULT_STALE_MINUTES)), now)):
        return None
    return entry


def default_burn_until(status: Optional[dict], routing_cfg: "Routing", name: str, now: datetime) -> Any:
    entry = _burn_reset_entry(status, routing_cfg, name, now)
    reset = parse_dt(entry.get("resets_at")) if entry and not entry.get("reset_estimated") else None
    return BurnTarget(to_local(reset), entry["id"]) if reset is not None and to_local(reset) > to_local(now) and isinstance(entry.get("id"), str) else BURN_UNTIL_RESET


def reset_expired_burns(status: Optional[dict], routing_cfg: "Routing", burn: Dict[str, Any], now: datetime) -> Set[str]:
    expired = set()
    windows = status_windows(status)
    errors = error_providers(status)
    stale_minutes = int(getattr(routing_cfg, "stale_minutes", DEFAULT_STALE_MINUTES))
    for name, value in burn.items():
        try:
            target = _normalize_burn(value)
        except (ValueError, TypeError):
            continue
        if not isinstance(target, BurnTarget) or target.until <= to_local(now):
            continue
        entry = next((w for w in windows if w.get("id") == target.window), None)
        if (entry is None or entry.get("provider") in errors or entry.get("reset_estimated")
                or _is_stale_window(entry, stale_minutes, now)):
            continue
        reset = parse_dt(entry.get("resets_at"))
        if reset is not None and to_local(reset) > to_local(now) and to_local(reset) > target.until + BURN_RESET_SHIFT:
            expired.add(name)
    return expired


def evaluate(status: Optional[dict], routing_cfg: "Routing",
             burn: Dict[str, Any], now: datetime,
             previous: Optional[dict] = None, off: Optional[Set[str]] = None,
             stale_status: bool = False,
             named: Optional[Set[str]] = None) -> RoutingResult:
    """status.json の windows からワーカーごとの判定を作る (純粋関数)。

    routing_cfg は config.Routing (workers / floor_percent / stale_minutes を
    属性で持つオブジェクト)。burn は {ワーカー名: 期限}。期限切れは無視する。
    窓が見つからない / provider がエラー / データが古いときは verdict "unknown"
    を返し、起動を止めない (fail-open)。
    """
    windows = []
    invalid = []
    raw_windows = status.get("windows", status.get("cards")) if isinstance(status, dict) else None
    if isinstance(raw_windows, list) and any(not isinstance(w, dict) for w in raw_windows):
        invalid.append({})
    for w in status_windows(status):
        provider, wid = w.get("provider"), w.get("id")
        if isinstance(provider, str) and provider in NON_ROUTING_PROVIDERS:
            continue
        try:
            length = w.get("length")
            if not isinstance(provider, str) or not isinstance(wid, str):
                raise ValueError("invalid window identity")
            for key in ("used", "remaining", "ideal_used", "projected_leftover", "leftover_tolerance"):
                value = w.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                          or not math.isfinite(value)
                                          or (key in ("used", "remaining") and not 0 <= value <= 100)):
                    raise ValueError("invalid window number")
            if length is not None and (isinstance(length, bool) or not isinstance(length, (int, float))
                                       or not math.isfinite(length) or length <= 0
                                       or length > timedelta.max.total_seconds()):
                raise ValueError("invalid window length")
            windows.append(rolled_entry(w, now))
        except (TypeError, ValueError, OverflowError):
            invalid.append(w)
    errors = error_providers(status)
    incomplete_fetches = _incomplete_fetches(status)
    floor = float(getattr(routing_cfg, "floor_percent", DEFAULT_FLOOR_PERCENT))
    floor_hours = float(getattr(routing_cfg, "floor_hours", DEFAULT_FLOOR_HOURS))
    stale_min = int(getattr(routing_cfg, "stale_minutes", DEFAULT_STALE_MINUTES))
    configured = getattr(routing_cfg, "workers", None)
    specs: Dict[str, List[str]] = dict(configured or default_workers(status))
    # no_agent provider は、[routing.workers] に同名の明示設定が無く、
    # (a) check が名指し (named)、(b) [routing.models] が workers に挙げている、
    # (c) workers 未指定で status が新しい (既定ワーカー)、のどれかなら、status の
    # 鮮度・有無に関係なく必ず結果に載せる (下の no_agent で stop / no_agent になる)。
    # stale_status の絞り込みは、名指しの無い (c) の補完を止めるだけ
    # (「stale の 1 行だけ」の約束を保つ)。この補完は gate のここ 1 か所だけ。
    pointed = {w for m in (getattr(routing_cfg, "models", None) or {}).values()
               for w in (getattr(m, "workers", None) or ())
               if isinstance(w, str)} | set(named or ())
    for provider in NO_AGENT_PROVIDERS:
        if provider in specs or provider in NON_ROUTING_PROVIDERS \
                or not safe_worker_name(provider):
            continue
        if provider in pointed or (not configured and not stale_status):
            specs[provider] = [w["id"] for w in windows
                               if w.get("provider") == provider and not w.get("part_of")
                               and isinstance(w.get("id"), str)
                               and w["id"] not in _NAMED_ONLY_WINDOWS]
    off = set(off or set())
    for name in sorted(off):
        if safe_worker_name(name) and name not in NON_ROUTING_PROVIDERS:
            specs.setdefault(name, [])
    off |= auto_monitor_workers(specs)  # Muse などは設定に関係なく監視のみ
    # no_agent provider だけのワーカーは他の AI エージェントに使わせない
    # (verdict は最後に stop へ)
    no_agent = no_agent_workers(specs)
    previous_holds = previous.get("holds") if isinstance(previous, dict) else None
    if not isinstance(previous_holds, dict):
        previous_holds = {}
    # 判定できなかった窓は、まだ有効な前回の hold を維持する。
    holds: Dict[str, str] = {}
    for wid, reset in previous_holds.items():
        reset_dt = parse_dt(reset)
        if (isinstance(wid, str) and wid.split(":", 1)[0] not in NON_ROUTING_PROVIDERS
                and reset_dt is not None and reset_dt > now):
            holds[wid] = reset
    previous_holds = dict(holds)
    margin_minutes = getattr(routing_cfg, "short_over_margin_minutes", None)
    long_margin_minutes = getattr(routing_cfg, "long_over_margin_minutes", 120.0)
    previous_spare_holds = previous.get("spare_holds") if isinstance(previous, dict) else None
    if not isinstance(previous_spare_holds, dict):
        previous_spare_holds = {}
    spare_holds = {wid: reset for wid, reset in previous_spare_holds.items()
                   if isinstance(wid, str) and wid.split(":", 1)[0] not in NON_ROUTING_PROVIDERS
                   and parse_dt(reset) is not None and parse_dt(reset) > now}
    previous_spare_holds = dict(spare_holds)
    previous_burst_holds = previous.get("burst_holds") if isinstance(previous, dict) else None
    if not isinstance(previous_burst_holds, dict):
        previous_burst_holds = {}
    burst_holds = {wid: until for wid, until in previous_burst_holds.items()
                   if isinstance(wid, str) and wid.split(":", 1)[0] not in NON_ROUTING_PROVIDERS
                   and parse_dt(until) is not None and parse_dt(until) > now}
    previous_burst_resets = previous.get("burst_resets") if isinstance(previous, dict) else None
    if not isinstance(previous_burst_resets, dict):
        previous_burst_resets = {}
    burst_resets = {wid: reset for wid, reset in previous_burst_resets.items()
                    if wid in burst_holds and parse_dt(reset) is not None}
    previous_burst_holds = dict(burst_holds)
    previous_burst_resets = dict(burst_resets)

    workers: List[WorkerResult] = []
    for name, patterns in specs.items():
        if not routing_worker(name, patterns):
            continue
        original_patterns = patterns or []
        patterns = [p for p in original_patterns
                    if p.split(":", 1)[0] not in NON_ROUTING_PROVIDERS]
        if original_patterns and not patterns:
            continue
        providers = _worker_providers(name, patterns) - NON_ROUTING_PROVIDERS
        mine = [w for w in windows if w.get("provider") in providers]
        matched = _match_windows(list(patterns or []), windows)
        # stale 判定の対象は「provider 単位のデータ」に加えて、ワイルドカード指定
        # ("local:*" など _worker_providers が provider 名に正規化できないもの) が
        # 実際に拾った窓 (_match_windows の結果)も含む。
        data_windows = mine + [w for w in matched if w not in mine]
        if name in off:
            # 表示に使えるデータは残す。hold の計算も通常どおり続ける。
            display_windows = matched or mine
            # 未指定の窓は表示だけに使い、通常の hold に影響させない。
            display_holds = (dict(holds) if not matched or providers & errors
                             or any(_is_stale_window(w, stale_min, now) for w in data_windows) else holds)
            judged = _judge_all(display_windows, floor, floor_hours, now, previous_holds,
                                margin_minutes, display_holds, long_margin_minutes, previous_spare_holds,
                                dict(spare_holds) if display_holds is not holds else spare_holds,
                                previous_burst_holds,
                                dict(burst_holds) if display_holds is not holds else burst_holds,
                                previous_burst_resets,
                                dict(burst_resets) if display_holds is not holds else burst_resets)
            picked, (slack, slack_window) = _pick_worker(judged, display_windows, now)
            entry = picked[0] if picked else {}
            workers.append(WorkerResult(
                name=name, verdict="stop", reason="disabled",
                windows=[w["id"] for w in display_windows if isinstance(w.get("id"), str)],
                window=entry.get("id") if isinstance(entry.get("id"), str) else None,
                remaining=norm_remaining(entry.get("remaining")),
                status=norm_status(entry.get("status")) if entry and entry.get("kind") != "local" else None,
                resets_at=entry.get("resets_at") if isinstance(entry.get("resets_at"), str) else None,
                exhausts_at=entry.get("exhausts_at") if isinstance(entry.get("exhausts_at"), str) else None,
                stale=any(_is_stale_window(w, stale_min, now) for w in data_windows),
                provider=_one_provider(providers),
                local=local_fields(entry) if entry else None,
                slack=slack, slack_window=slack_window))
            continue
        # 識別できる異常窓は関連するワーカーだけを判定不能にする。
        # 提供元も窓 ID も識別できない場合は影響先を特定できない。
        if any((not isinstance(w.get("provider"), str) and not isinstance(w.get("id"), str))
               or (isinstance(w.get("provider"), str) and w.get("provider") in providers)
               or bool(_match_windows(list(patterns or []), [w])) for w in invalid):
            workers.append(WorkerResult(name=name, verdict="unknown", reason="missing",
                                        windows=[w["id"] for w in matched],
                                        provider=_one_provider(providers)))
            continue
        # 判定専用の窓 (devin:free / opencode:free。ローカルのファイルから毎回作り直す)
        # だけに結ばれたワーカーは、同じ provider の API の取得失敗・前回値 (stale) で
        # unknown にしない (API が落ちていても利用制限中なら stop を出す)
        # 設定の指定がすべて判定専用の窓のときだけ (API 窓との混在指定で API の
        # 窓が欠けたときに、API の取得失敗・前回値を見逃さないため)。
        file_only = bool(matched) and all(p in ROUTING_ONLY_WINDOWS for p in (patterns or []))
        if not file_only and any(_is_stale_window(w, stale_min, now) for w in data_windows):
            workers.append(WorkerResult(name=name, verdict="unknown", reason="stale",
                                        stale=True, provider=_one_provider(providers)))
            continue
        if not file_only and providers & errors:
            workers.append(WorkerResult(name=name, verdict="unknown", reason="error",
                                        provider=_one_provider(providers)))
            continue
        incomplete = _incomplete_worker(name, providers, matched, mine, incomplete_fetches, now)
        if incomplete is not None:
            workers.append(incomplete)
            continue
        # 名指しの窓が無いときは missing。ただし同じ provider の API の窓が取れていて、
        # その provider の独立窓がすべて指定に入っている (プラン変更で 5h 窓が
        # 無くなった等) なら、残った窓だけで判定する。指定外の窓が残っていれば
        # (5h → 6h のような付け替えかもしれない) missing のまま。
        # 表示フィルタ前の windows が無い旧形式 (cards で代用) では、隠した窓と
        # 消えた窓を区別できないので許さない。
        tolerated = (_vanished_ok_providers(matched, windows)
                     if isinstance(status, dict) and isinstance(status.get("windows"), list)
                     else set())
        if not matched or any(
                not _match_windows([pattern], windows)
                and (pattern in ROUTING_ONLY_WINDOWS
                     or _pattern_provider(pattern) not in tolerated)
                for pattern in (patterns or [])):
            workers.append(WorkerResult(name=name, verdict="unknown", reason="missing",
                                        provider=_one_provider(providers)))
            continue
        try:
            judged = _judge_all(matched, floor, floor_hours, now, previous_holds, margin_minutes, holds,
                                long_margin_minutes, previous_spare_holds, spare_holds,
                                previous_burst_holds, burst_holds,
                                previous_burst_resets, burst_resets)
        except (TypeError, ValueError, OverflowError):
            workers.append(WorkerResult(name=name, verdict="unknown", reason="missing",
                                        windows=[w["id"] for w in matched],
                                        provider=_one_provider(providers)))
            continue
        until = burn.get(name)
        # ローカル枠の待ち・満杯は実測なので使い切りで変更しない。
        deadline = _burn_deadline(until)
        active = ((until == BURN_UNTIL_RESET or
                   (deadline is not None and deadline > to_local(now)))
                  and not local_only_worker(patterns)
                  and name not in reset_expired_burns(status, routing_cfg, {name: until}, now))
        floor_credits = []
        use_credits = set(getattr(routing_cfg, "use_credits", None) or ())
        if use_credits and providers and all(p in use_credits for p in providers):
            adjusted = []
            for candidate, candidate_verdict, candidate_reason in judged:
                remaining = norm_remaining(candidate.get("remaining"))
                provider = candidate.get("provider")
                below_floor = active and candidate_reason == "below_floor"
                if (candidate_verdict == "stop"
                        and (below_floor or candidate_reason == "exhausted"
                             or (remaining is not None and remaining <= 0))
                        and provider in providers and _credit_balance(status, provider) is not None):
                    candidate_verdict, candidate_reason = "go", "credits"
                    if below_floor:
                        floor_credits.append((candidate, candidate_verdict, candidate_reason))
                adjusted.append((candidate, candidate_verdict, candidate_reason))
            judged = adjusted
        picked, (slack, slack_window) = _pick_worker(judged, matched, now)
        assert picked is not None
        entry, verdict, reason = picked
        if floor_credits and verdict != "stop":
            # 継続をクレジットに頼る窓を代表にして、下限にかかった残量を表示する。
            entry, verdict, reason = min(floor_credits, key=lambda item: item[0]["remaining"])
        elif active and verdict in ("reserve", "go", "boost"):
            if verdict != "boost":
                reason = "burn"
            verdict = "boost"
        workers.append(WorkerResult(
            name=name, verdict=verdict, reason=reason,
            windows=[w.get("id") for w in matched if isinstance(w.get("id"), str)],
            window=entry.get("id") if isinstance(entry.get("id"), str) else None,
            remaining=norm_remaining(entry.get("remaining")),
            status=norm_status(entry.get("status")) if entry.get("kind") != "local" else None,
            resets_at=entry.get("resets_at") if isinstance(entry.get("resets_at"), str) else None,
            exhausts_at=_exhausts_field(entry, reason),
            burn_until=burn_value(until) if active else None,
            provider=_one_provider(providers),
            local=local_fields(entry),
            slack=slack, slack_window=slack_window,
        ))
    if no_agent:
        # 利用規約で他の AI からの利用が認められない provider だけのワーカーは、
        # 窓の計算・hold・burn の記録はそのままに、verdict を必ず stop にする
        # (stale / error / missing で unknown にもしない。off 済みなら disabled のまま。
        # 窓もエラーも無い対象は上で既定ワーカーとして specs に足してあるので、
        # ここで必ず stop/no_agent の WorkerResult になる)。
        workers = [w if w.name not in no_agent or w.reason == "disabled"
                   else replace(w, verdict="stop", reason="no_agent")
                   for w in workers]
    return RoutingResult(
        workers=workers,
        at=status.get("updated_at") if isinstance(status, dict) and isinstance(status.get("updated_at"), str) else None,
        reset_credits=_status_reset_credits(status, now),
        reset_credit_expires=_status_reset_credit_expires(status, now),
        holds=holds, spare_holds=spare_holds,
        burst_holds=burst_holds, burst_resets=burst_resets,
    )


# ------------------------------------------------------------------ 表示 (line / check)

def window_slack(entry: dict, now: datetime) -> Optional[Tuple[int, float]]:
    """窓 1 枚の余り (整数) と窓の長さ (秒)。

    余り = 残り % − (リセットまでの残り秒 ÷ 窓の長さ秒 × 100)。残り %・
    リセット時刻・窓の長さのどれかが無い (壊れている) 窓は None。リセットが
    過去なら残り秒は 0、窓の長さより先なら時間 % は 100 で頭打ちにする。"""
    rem = norm_remaining(entry.get("remaining"))
    reset = parse_dt(entry.get("resets_at"))
    length = entry.get("length")
    if rem is None or reset is None:
        return None
    if (isinstance(length, bool) or not isinstance(length, (int, float))
            or not math.isfinite(length) or length <= 0):
        return None
    left = max(0.0, (reset - now).total_seconds())
    time_pct = min(100.0, left / length * 100.0)
    return int(math.floor(rem - time_pct + 0.5)), float(length)


def pick_slack(entries: List[dict], now: datetime) -> Tuple[Optional[int], Optional[float]]:
    """一番小さい余りの窓を選ぶ (余り, 窓の長さ秒)。計算できる窓が無ければ (None, None)。
    長い窓が危ないときに短い窓の余裕で隠さないよう、窓ごとに比べて最小を採る。
    判定専用の窓 (devin:free / opencode:free) は、制限中に length が「戻るまでの
    残り秒」の合成値になるため余りの計算から外す。"""
    best: Optional[Tuple[int, float]] = None
    for entry in entries:
        if entry.get("id") in ROUTING_ONLY_WINDOWS:
            continue
        got = window_slack(entry, now)
        if got is not None and (best is None or got < best):
            best = got
    return best if best is not None else (None, None)


def window_label(length: float) -> str:
    """窓の長さの短い呼び名 (1h / 5h / 週 / 30日 など)。現在の言語の文言を使う。"""
    day = 24 * 3600
    # 5h は 4 時間超〜6 時間以下だけ。合成された短い窓 (戻るまでの残り秒) を
    # 5h と誤って呼ばないよう、範囲を狭く取る。
    if 4 * 3600 < length <= 6 * 3600:
        return t("routing.gate.window_5h")
    if 6 * day <= length <= 8 * day:
        return t("routing.gate.window_week")
    if 28 * day <= length <= 31 * day:
        return t("routing.gate.window_30d")
    if length < day:
        return t("routing.gate.window_hours", n=int(round(length / 3600)))
    return t("routing.gate.window_days", n=int(round(length / day)))


def _signed(value: int) -> str:
    return "+%d" % value if value >= 0 else str(value)


def _exhausts_field(entry: dict, reason: str) -> Optional[str]:
    """WorkerResult.exhausts_at: over_rounding のときは端数を見込んだ枯渇見込み時刻、
    burst のときは直近 2 時間の勢いでの枯渇見込み時刻。"""
    key = {"over_rounding": "cautious_exhausts_at",
           "burst": "burst_exhausts_at"}.get(reason, "exhausts_at")
    value = entry.get(key)
    if reason == "burst" and not isinstance(value, str):
        value = entry.get("exhausts_at")  # 保持中で burst の時刻が消えたとき
    return value if isinstance(value, str) else None


def model_verdict(name: str, model: Any, result: RoutingResult) -> WorkerResult:
    """合成判定。確定した stop を優先し、それ以外に未知があれば unknown。"""
    workers = [result.worker(n) or WorkerResult(n, "unknown", "missing") for n in model.workers]
    stopped = next((w for w in workers if w.verdict == "stop"), None)
    unknown = next((w for w in workers if w.verdict == "unknown" or w.stale), None)
    picked = stopped or unknown or min(workers, key=lambda w: VERDICT_RANK[w.verdict])
    if not stopped and unknown:
        return replace(unknown, name=name, verdict="unknown")
    return replace(picked, name=name)


def _preference_metrics(workers):
    slacks = [worker.slack for worker in workers if worker.slack is not None]
    resets = [parse_dt(worker.resets_at) for worker in workers]
    resets = [reset for reset in resets if reset is not None]
    return min(slacks, default=None), min(resets, default=None)


def preferred_models(names: List[str], models: Dict[str, Any],
                     result: RoutingResult) -> List[WorkerResult]:
    """Return usable models ordered by verdict, minimum worker slack, then reset."""
    candidates = []
    for name in names:
        model = models.get(name)
        if model is None or not getattr(model, "enabled", True):
            continue
        verdict = model_verdict(name, model, result)
        if verdict.verdict not in ("boost", "go", "reserve"):
            continue
        workers = [result.worker(worker) for worker in model.workers]
        slack, reset = _preference_metrics(workers)
        candidates.append((replace(verdict, slack=slack), reset))
    candidates.sort(key=lambda item: (-VERDICT_RANK[item[0].verdict],
                                      item[0].slack is None,
                                      -(item[0].slack or 0),
                                      item[1] is None,
                                      item[1].timestamp() if item[1] else 0))
    return [item[0] for item in candidates]


def purpose_snapshot(routing_cfg, result: RoutingResult) -> dict:
    """Machine-readable model verdicts for full and status-only purpose picks."""
    from .purpose_picker import MODELS

    models = {}
    for name in (*MODELS, "deepseek"):
        model = routing_cfg.models.get(name)
        if model is None or not model.enabled or not model.workers:
            continue
        verdict = model_verdict(name, model, result)
        workers = [result.worker(worker) for worker in model.workers]
        present = [worker for worker in workers if worker is not None]
        slack, reset = _preference_metrics(present)
        models[name] = {
            "verdict": verdict.verdict, "reason": verdict.reason, "edit": model.edit,
            "slack": slack, "resets_at": reset.isoformat() if reset else None,
            "burn_until": verdict.burn_until,
            "reset_credit_expires": result.reset_credit_expires.get(verdict.provider),
        }
    return {"version": 1, "models": models, "prefer": routing_cfg.prefer}


def format_prefer_line(prefer: Dict[str, List[str]], models: Dict[str, Any],
                       result: RoutingResult) -> str:
    groups = []
    for group, names in prefer.items():
        choices = preferred_models(names, models, result)
        labels = ["%s(%s%s)" % (item.name, item.verdict,
                  ",余り%+d" % item.slack if item.slack is not None else "")
                  for item in choices]
        groups.append(group + "=" + (" > ".join(labels) if labels else "なし"))
    return "prefer: " + " ".join(groups)


def format_model_lines(models: Dict[str, Any], result: RoutingResult,
                       lang: Optional[str] = None,
                       prefer: Optional[Dict[str, List[str]]] = None) -> List[str]:
    # enabled = false のモデルは行にも review 候補にも出さない (設定としては残る)
    models = {name: model for name, model in models.items()
              if getattr(model, "enabled", True)}
    if not models:
        return [format_prefer_line(prefer, models, result)] if prefer else []
    _set_lang(lang)
    lines = [t("routing.models.header")]
    available = []
    for name, model in models.items():
        verdict = model_verdict(name, model, result).verdict
        if "review" in model.roles and verdict != "stop":
            # review 行は判定の良い順 (boost > go > reserve、unknown は go と同じ)。
            # 同順位は台帳の順のまま (安定ソート)。
            available.append((VERDICT_RANK.get(verdict, VERDICT_RANK["go"]), name))
        workers = []
        for worker_name in model.workers:
            worker = result.worker(worker_name)
            label = worker.verdict if worker and not (worker.stale and worker.verdict != "stop") else "unknown"
            workers.append("%s=%s" % (worker_name, "?" if label == "unknown" else label))
        fields = ["- %s: %s[%s] %s %s" % (
            name, "?" if verdict == "unknown" else verdict, ", ".join(workers),
            t("routing.models.editable" if model.edit else "routing.models.readonly"),
            ", ".join(model.roles))]
        fields.extend(s for s in (model.invoke, model.note) if s)
        lines.append(" | ".join(fields))
    if not available:
        lines.append(t("routing.models.review_none"))
    else:
        names = [name for _rank, name in sorted(available, key=lambda item: item[0],
                                                 reverse=True)]
        key = "routing.models.review_one" if len(names) == 1 else "routing.models.review_many"
        lines.append(t(key, n=len(names), names=", ".join(names)))
    if prefer:
        lines.append(format_prefer_line(prefer, models, result))
    return lines

def _set_lang(lang: Optional[str]) -> None:
    from .i18n import set_language
    if lang:
        set_language(lang)


def stale_reason(detail: str) -> str:
    """status.json 自体が読めないときの unknown の reason。detail で区別する:
    missing → "missing_status"、old → "stale"、壊れ (broken / unreadable) → "broken"。"""
    if detail == "missing":
        return "missing_status"
    if detail == "old":
        return "stale"
    return "broken"


def format_worker_segments(result: RoutingResult, now: datetime, lang: Optional[str] = None) -> str:
    """ワーカーごとの表示部分を、接頭辞や時点なしで返す。"""
    _set_lang(lang)
    parts: List[str] = []
    for w in result.workers:
        if not safe_worker_name(w.name):
            continue  # status.json 由来の怪しい名前は行に載せない
        if w.verdict == "unknown":
            parts.append("%s=%s" % (w.name, "stale" if w.reason == "stale" else "?"))
            continue
        if w.local is not None:
            # local 枠: 残量 % の代わりに「n/容量,待ち n」(例 boost(1/4,待ち0))
            summary = t("routing.local.slots", running=w.local.get("running", 0),
                        capacity=w.local.get("capacity", 0)) \
                + "," + t("routing.local.waiting", waiting=w.local.get("waiting", 0))
            text = "%s=%s(%s" % (w.name, w.verdict, summary)
        else:
            text = "%s=%s(%s" % (w.name, w.verdict, pct_str(w.remaining))
        if w.slack is not None:
            # 残り % の直後・閉じ括弧の前に置く (名前=判定(の直後の数字 % を
            # devin-run / worker-split が読むため、その間に何も入れない)。
            # 並びは「余り → 窓名 → 符号つきの数字」(例 余り30日+42)。数字を
            # 先にすると窓名とつながって読めないため、窓名を必ず数字の前に置く。
            text += "," + t("routing.gate.slack", window=window_label(w.slack_window or 0.0),
                            value=_signed(w.slack))
        if w.reason == "disabled":
            text += "," + t("routing.gate.disabled")
        if w.reason == "no_agent":
            text += "," + t("routing.gate.no_agent")
        if w.reason == "ahead_of_pace":
            text += "," + t("routing.gate.ahead_of_pace")
        if w.reason == "credits":
            text += "," + t("routing.gate.paid_credits")
        if w.status == "over" or w.reason in ("over_rounding", "burst"):
            key = ("routing.gate.burst" if w.reason == "burst"
                   else "routing.gate.over" if w.status == "over"
                   else "routing.gate.over_rounding")
            text += "," + t(key)
            ex = fmt_reset(w.exhausts_at, now)
            if ex:
                text += t("routing.gate.exhausts", dt=ex)
        n = result.reset_credits.get(w.provider) if w.provider else None
        if n and n > 0:
            text += "," + t("routing.gate.credit_one" if n == 1 else "routing.gate.credits", n=n)
            exp = parse_dt(result.reset_credit_expires.get(w.provider))
            if exp is not None and exp > now:
                formatted = fmt_reset(exp, now)
                if formatted:
                    key = "credit_expiring" if exp - now <= CREDIT_SOON else "credit_expires"
                    text += t("routing.gate." + key, dt=formatted)
        if w.burn_until:
            if w.burn_until == BURN_UNTIL_RESET:
                text += "," + t("routing.gate.burn_indefinite")
            else:
                b = fmt_reset(w.burn_until, now)
                if b:
                    text += "," + t("routing.gate.burn", dt=b)
        reset = fmt_reset(w.resets_at, now)
        if reset:
            text += ",~" + reset
        elif w.status in SHOW_STATUS and w.status != "over":
            # リセット時刻が分からないときだけ生の status を添える (quota-gate と同じ)
            text += "," + w.status
        parts.append(text + ")")
    return " ".join(parts)


def format_line(result: RoutingResult, now: datetime, lang: Optional[str] = None) -> str:
    """quota-gate line と同じ形の 1 行。"""
    if not result.workers:
        return ""
    body = format_worker_segments(result, now, lang)
    at = fmt_hhmm(parse_dt(result.at)) or "--:--"
    return t("routing.gate.line", body=body, at=at)


def format_stale_line(detail: str, path: Path, data: Optional[dict],
                      now: datetime, lang: Optional[str] = None) -> str:
    """status.json が無い・古い・読めないときの 1 行 (quota-gate と同じ)。"""
    _set_lang(lang)
    if detail == "missing":
        return t("routing.gate.stale_missing")
    reason = t("routing.gate.stale_reason_old") if detail == "old" \
        else t("routing.gate.stale_reason_broken")
    return t("routing.gate.stale_old", time=stale_time_str(path, data), reason=reason)


def check_message(worker: WorkerResult, now: datetime, lang: Optional[str] = None) -> Optional[str]:
    """`routing check` の stderr 1 行。go / boost は None (無言)。"""
    _set_lang(lang)
    if worker.reason == "disabled":
        return t("routing.check.disabled", name=worker.name)
    if worker.reason == "no_agent":
        return t("routing.check.no_agent", name=worker.name)
    if worker.local is not None:
        # local 枠: 残量 % が無いので「待ち n」「満杯 n/容量」「応答なし」で理由を出す
        loc = worker.local
        if worker.verdict == "stop":
            detail = t("routing.local.unreachable") if worker.reason == "unreachable" \
                else t("routing.local.waiting_detail", waiting=loc.get("waiting", 0))
            return t("routing.check.stop", name=worker.name, detail=detail)
        if worker.verdict == "reserve":
            return t("routing.check.reserve", name=worker.name,
                     detail=t("routing.local.full_detail",
                              running=loc.get("running", 0),
                              capacity=loc.get("capacity", 0)))
        if worker.verdict == "unknown":
            return t("routing.check.unknown", name=worker.name, reason=worker.reason)
        return None
    if worker.verdict == "stop":
        if worker.remaining is not None:
            detail = t("routing.check.remains", pct=pct_str(worker.remaining))
        else:
            detail = worker.status or "unknown"
        return t("routing.check.stop", name=worker.name, detail=detail)
    if worker.verdict == "reserve":
        reset = fmt_reset(worker.resets_at, now)
        if worker.remaining is not None:
            detail = (t("routing.check.remains_reset", pct=pct_str(worker.remaining), dt=reset)
                      if reset else t("routing.check.remains", pct=pct_str(worker.remaining)))
        else:
            detail = worker.status or "unknown"
        return t("routing.check.reserve", name=worker.name, detail=detail)
    if worker.verdict == "unknown":
        return t("routing.check.unknown", name=worker.name, reason=worker.reason)
    return None
