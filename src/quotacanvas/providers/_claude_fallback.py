"""Claude の利用量を API で読めないときの予備の値 (claude.py から使う)。

出どころは 2 つで、どちらも Sample にして同じ条件 (usable) で受け付ける。

- ステータスライン: 利用者が自分のステータスラインから `claude-statusline` へ明示的に
  渡した公式の rate_limits。5 時間・週間の使用率と reset、受け取り時刻、ログインの
  指紋だけを保存し、ほかの項目は捨てる。元の時刻も本人かどうかも分からないので、
  成功した API と同じ契約と確かめられた枠だけを表示の候補にする (overlay)。
- /usage: claude.py が PTY で開いた対話画面の行。保存せずメモリにだけ持つ。
  reset の表記は年や日付を推測しないと時刻にできないので読まない。古い値や
  取得失敗を知らせる画面は丸ごと捨てる。

ログインの指紋はアクセストークンの SHA-256。どちらの入力にもアカウント名は無いので、
受け取った時点のキーチェーンのログインと結び付け、別のログインでは使わない。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..atomic import atomic_write
from ..models import Window
from ..platform_support.paths import data_dir
from ._base import _from_epoch, _parse_iso

MAX_AGE = timedelta(minutes=10)
_CLOCK_SKEW = timedelta(minutes=1)
_RESET_TOLERANCE = timedelta(minutes=1)  # API (ISO) と statusline (epoch 秒) の reset の丸め差
MAX_STATUSLINE_BYTES = 1024 * 1024
_STATUSLINE_WINDOWS = (("five_hour", "5h", timedelta(hours=5)),
                       ("seven_day", "weekly", timedelta(days=7)))
# このどれかがあるセッションは、キーチェーンとは別のログインや接続先を使いうる
OTHER_LOGIN_ENV = (
    "CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
)

_HEADER = re.compile(
    r"Current (?:(session)|week \((?:all models\)(?: · Up to [1-9][0-9]*x)?"
    r"|([A-Za-z]+(?: only)?)\)))")
_BROKEN_HEADER = re.compile(r"Cur(?!rent week )")  # 5 時間の見出しの描きかけ・文言違い
_PERCENT = re.compile(r"[^0-9A-Za-z%]*(\d{1,3}(?:\.\d+)?)% used[^0-9A-Za-z%]*")

_NOT_CURRENT = (
    "last-known usage", "last known usage", "couldn't refresh", "could not refresh",
    "couldn't load", "could not load", "failed to refresh", "failed to load",
    "partial usage data", "rate limited", "rate-limited",
)

Reading = Tuple[str, float, Optional[datetime]]  # (窓の key, 使用率, reset)


@dataclass(frozen=True)
class Sample:
    login: str
    observed_at: datetime
    windows: Tuple[Reading, ...]


def login_id(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def usable(sample: Optional[Sample], login: str, now: datetime, after: Optional[datetime],
           known_resets: Optional[Dict[str, datetime]] = None) -> Optional[Sample]:
    """同じログインで、新しく (after より後)、reset 前の窓が残っていれば返す。

    known_resets は reset を持たない値 (/usage) のための、API で分かっている窓ごとの
    reset。読んだあとにその時刻を過ぎた窓は、前の期間の値なので落とす。
    """
    if sample is None or sample.login != login:
        return None
    if not now - MAX_AGE <= sample.observed_at <= now + _CLOCK_SKEW:
        return None
    if after is not None and sample.observed_at <= after:
        return None
    known = known_resets or {}
    windows = tuple(w for w in sample.windows
                    if (w[2] is None or w[2] > now)
                    and not (w[0] in known and sample.observed_at < known[w[0]] <= now))
    return replace(sample, windows=windows) if windows else None


def overlay(windows: List[Window], sample: Sample) -> Optional[List[Window]]:
    """API で読めた windows のうち、sample が同じ期間を指す窓の使用率だけを差し替える。

    reset が一致し、使用率が下がっていない窓を同じ契約の値とみなす (同じ期間の中で
    使用率は減らないので、低い値は古いセッションの表示)。API に無い窓は足さない。
    一致する窓が 1 つも無ければ None。
    """
    readings = {key: (used, resets_at) for key, used, resets_at in sample.windows}
    result, matched = [], False
    for window in windows:
        used, resets_at = readings.get(window.key, (None, None))
        if (used is not None and resets_at is not None and window.resets_at is not None
                and abs(resets_at - window.resets_at) <= _RESET_TOLERANCE
                and used >= window.used_percent):
            window, matched = replace(window, used_percent=used), True
        result.append(window)
    return result if matched else None


def _percent(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and 0 <= value <= 100 else None


def parse_statusline(raw: bytes, now: datetime) -> Tuple[Reading, ...]:
    """ステータスラインの JSON から rate_limits の 5 時間・週間だけを取り出す。

    使用率が 0〜100 で、reset が未来かつ窓の長さ以内の欄だけを返す。
    JSON として読めない・大きすぎる入力は ValueError。
    """
    if len(raw) > MAX_STATUSLINE_BYTES:
        raise ValueError("status line input is too large")
    data = json.loads(raw)
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    if not isinstance(limits, dict):
        return ()
    readings = []
    for field, key, length in _STATUSLINE_WINDOWS:
        entry = limits.get(field)
        if not isinstance(entry, dict):
            continue
        used, resets_at = _percent(entry.get("used_percentage")), entry.get("resets_at")
        if used is None or isinstance(resets_at, bool) or not isinstance(resets_at, (int, float)):
            continue
        resets_at = _from_epoch(resets_at)
        if resets_at is not None and now < resets_at <= now + length + timedelta(minutes=5):
            readings.append((key, used, resets_at))
    return tuple(readings)


def statusline_path() -> Path:
    return data_dir() / "claude-statusline.json"


def load_statusline() -> Optional[Sample]:
    """保存した値。無い・壊れているときは None。"""
    try:
        data = json.loads(statusline_path().read_bytes())
        observed_at = _parse_iso(data["observed_at"])
        windows = tuple((str(key), float(used), _parse_iso(resets_at))
                        for key, used, resets_at in data["windows"])
        if observed_at is None or any(w[2] is None for w in windows):
            return None
        return Sample(str(data["login"]), observed_at, windows)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def record_statusline(readings: Tuple[Reading, ...], read_login: Callable[[], str],
                      now: datetime) -> str:
    """値を保存する。戻り値は "saved" / "unchanged" / "stale"。

    受け取った JSON には元の時刻が無いので、前と同じ値の再実行では受け取り時刻を
    進めない (待機中のセッションの再描画で古い値が新しく見えないようにする)。
    同じログイン・同じ reset の期間で使用率が下がった値は、保存が古くなっていても
    別の古いセッションの表示とみなして捨てる。reset が前へ戻った値を捨てるのは、
    保存が MAX_AGE 以内のあいだだけ。
    ログインは値が変わったときだけ読む (再描画のたびにキーチェーンを読まない)。
    """
    old = load_statusline()
    if old is not None and set(readings) <= set(old.windows):
        return "unchanged"
    login = read_login()
    if old is not None and old.login == login:
        recent = now - old.observed_at <= MAX_AGE
        before = {key: (used, resets_at) for key, used, resets_at in old.windows}
        for key, used, resets_at in readings:
            if key not in before:
                continue
            old_used, old_reset = before[key]
            same_period = abs(resets_at - old_reset) <= _RESET_TOLERANCE
            if (same_period and used < old_used) or (recent and resets_at < old_reset):
                return "stale"
    payload = json.dumps({
        "login": login,
        "observed_at": now.astimezone(timezone.utc).isoformat(),
        "windows": [[key, used, resets_at.isoformat()] for key, used, resets_at in readings],
    }).encode("utf-8")
    atomic_write(statusline_path(), lambda handle: handle.write(payload), mode=0o600)
    return "saved"


def parse_usage_screen(lines: List[Tuple[str, bool]]) -> Tuple[Reading, ...]:
    """いまの画面 (_pty_screen.Screen.lines) から /usage の使用率を読む。

    見出しの直後 2 行以内の「N% used」だけを採る。桁位置が不確かな行は使わない。
    全モデルの週間見出しだけは、末尾の「 · Up to Nx」(N は正の ASCII 整数) の注記を
    任意で許す。それ以外の後続文字や不正な N は見出しとして認めない。
    同じ見出しが 2 つある、5 時間か週間の見出しがあるのに値が読めない、どちらの
    見出しも無い画面は、描きかけや古い表示の混在とみなして何も返さない。5 時間の見出しが
    無いのに、最初の見出しより上に使用率がある・「Current sessio」のような描きかけの
    見出しがある画面も、見出しを読み損ねたとみなして返さない。
    前回値の表示や取得失敗を知らせる文言 (_NOT_CURRENT) がある画面も返さない。
    """
    rows = [(text.strip(" \t│┃|"), certain) for text, certain in lines]
    # 文言は行をまたいで折り返すことがあるので、画面全体をつないで探す
    whole = " ".join(" ".join(text for text, _certain in rows).split())
    whole = whole.lower().replace("\u2019", "'")
    if any(phrase in whole for phrase in _NOT_CURRENT):
        return ()
    readings: dict = {}
    seen = set()
    unread_header = False
    for index, (text, certain) in enumerate(rows):
        header = _HEADER.fullmatch(text)
        if header is None:
            if (not seen and _PERCENT.fullmatch(text)) or _BROKEN_HEADER.match(text):
                unread_header = True
            continue
        model = header.group(2)
        key = ("5h" if header.group(1) else "weekly" if model is None
               else "weekly_" + model.split()[0].lower())
        if key in seen:
            return ()
        seen.add(key)
        for below, below_certain in rows[index + 1:index + 3]:
            if below.startswith("Cur"):  # 次の見出し (描きかけも含む) の値は採らない
                break
            match = _PERCENT.fullmatch(below)
            if match and certain and below_certain and float(match.group(1)) <= 100:
                readings[key] = float(match.group(1))
                break
    main = seen & {"5h", "weekly"}
    if not main or not main <= readings.keys() or (unread_header and "5h" not in seen):
        return ()
    return tuple((key, used, None) for key, used in readings.items())
