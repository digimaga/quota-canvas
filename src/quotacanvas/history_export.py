"""保存済みの履歴 (history.jsonl / periods.jsonl) の export と週次サマリ。

どちらも保存済みのファイルを読むだけで、サービスへの取得 (Poller.fetch) や
新しい予測はしない。計算するのは、保存されているサンプルから確実に決まる
値だけ (最新の使用率・期間内の変化量・現在の期間の平均ペース・リセット時刻
までの残り)。予測 (このまま使い続けたら尽きる、など) はここでは作らない。
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .atomic import atomic_write
from .history import History
from .i18n import t
from .models import Sample
from .periods import ClosedPeriod
from .render import _fmt_dt_short, _fmt_num, _fmt_span

# 現在の期間の平均ペースを出すのに必要な最短の経過 (短すぎると 1 段の増加で
# 値が跳ねる)。これ未満なら「平均 不明」と出す。
MIN_PACE_SPAN = timedelta(hours=1)
# resets_at の API の揺れを吸う秒数 (history.py / periods.py と同じ)
RESET_TOLERANCE = 60.0

CSV_COLUMNS = ("kind", "window_id", "at", "used_percent", "resets_at", "closed_at")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def _same_reset(a: Optional[datetime], b: Optional[datetime]) -> bool:
    if a is None or b is None:
        return a is b
    return abs((a - b).total_seconds()) <= RESET_TOLERANCE


# ------------------------------------------------------------------- export


def export_payload(history: History, now: datetime) -> Dict[str, Any]:
    """export する内容 (JSON の材料) を保存済みファイルから組み立てる。

    samples は使用率の観測 (history.jsonl)、periods は閉じた期間の最終使用率
    (periods.jsonl)。どちらも保存されているものをそのまま出す (並べ替えのみ)。
    時刻は保存形式と同じ UTC の ISO 8601。
    """
    samples = history.all_samples()
    periods = history.periods.all_periods()
    return {
        "exported_at": _iso(now),
        "retention_days": history.retention_days,
        "samples": [
            {
                "window_id": s.window_id,
                "at": _iso(s.at),
                "used_percent": s.used_percent,
                "resets_at": _iso(s.resets_at),
            }
            for s in samples
        ],
        "periods": [
            {
                "window_id": p.window_id,
                "resets_at": _iso(p.resets_at),
                "used_percent": p.used,
                "closed_at": _iso(p.closed_at),
            }
            for p in periods
        ],
    }


def payload_to_json(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def payload_to_csv(payload: Dict[str, Any]) -> str:
    """1 枚の CSV にする。1 行 = サンプル 1 件 (kind = sample) か
    閉じた期間 1 件 (kind = period)。使わない列は空欄。"""
    rows: List[Dict[str, Any]] = []
    for sample in payload["samples"]:
        rows.append({
            "kind": "sample",
            "window_id": sample["window_id"],
            "at": sample["at"],
            "used_percent": sample["used_percent"],
            "resets_at": sample["resets_at"] or "",
            "closed_at": "",
        })
    for period in payload["periods"]:
        rows.append({
            "kind": "period",
            "window_id": period["window_id"],
            "at": "",
            "used_percent": period["used_percent"],
            "resets_at": period["resets_at"] or "",
            "closed_at": period["closed_at"],
        })
    rows.sort(key=lambda r: (r["at"] or r["closed_at"] or "", r["kind"], r["window_id"]))
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def write_text(path: Path, text: str) -> None:
    """export / summary の出力ファイルを原子的に書く (途中の半端なファイルを残さない)。"""
    payload = text.encode("utf-8")
    atomic_write(path, lambda handle: handle.write(payload))


# ------------------------------------------------------------------ summary


def _signed(value: float) -> str:
    text = _fmt_num(value)
    return "+" + text if value > 0 else text


def summarize(history: History, now: datetime, days: float = 7.0) -> List[Dict[str, Any]]:
    """期間 (直近 days 日) の窓ごとのサマリ。保存済みサンプルからの算術だけ。

    - latest_used_percent / latest_at: 保存されている最新のサンプル
    - change_percent / change_since: 期間内の最初と最後のサンプルの差
      (期間内に 2 件以上あるときだけ。リセットをまたいだ場合は
      resets_changed が true になり、差は単純な増加にならない)
    - average_per_day / average_days: 最新のサンプルと同じ期間
      (resets_at が同じ) のサンプルで測った平均ペース (%/日)。1 時間未満は
      出さない (None)
    - previous_used_percent / previous_closed_at: periods.jsonl の最新の閉じた期間
    - resets_at / remaining_percent / seconds_to_reset / reset_passed:
      最新サンプルのリセット時刻と、そこまでの残り
    """
    start = now - timedelta(days=days)
    by_window: Dict[str, List[Sample]] = defaultdict(list)
    for sample in history.all_samples():  # 1 回だけ読む (窓数ぶん読み直さない)
        if sample.at <= now:
            by_window[sample.window_id].append(sample)
    closed_by_window: Dict[str, List[ClosedPeriod]] = defaultdict(list)
    for period in history.periods.all_periods():
        if period.closed_at <= now:
            closed_by_window[period.window_id].append(period)
    rows: List[Dict[str, Any]] = []
    for window_id in sorted(by_window):
        samples = by_window[window_id]
        if not samples:
            continue
        last = samples[-1]
        in_range = [s for s in samples if s.at >= start]
        change = None
        change_since = None
        resets_changed = False
        if len(in_range) >= 2:
            change = in_range[-1].used_percent - in_range[0].used_percent
            change_since = in_range[0].at
            # in_range[:-1] の resets_at が最後のサンプルと違えば、期間内で
            # リセットをまたいでいる (差は使用量の増加として読めない)。
            resets_changed = any(
                not _same_reset(s.resets_at, last.resets_at) for s in in_range[:-1])
        average = None
        average_days = None
        if last.resets_at is not None:
            current = [s for s in samples
                       if s.resets_at is not None
                       and _same_reset(s.resets_at, last.resets_at)]
            if len(current) >= 2:
                elapsed = last.at - current[0].at
                if elapsed >= MIN_PACE_SPAN:
                    average_days = elapsed.total_seconds() / 86400.0
                    average = (last.used_percent - current[0].used_percent) / average_days
        previous = closed_by_window.get(window_id) or []
        previous_closed = previous[-1] if previous else None
        resets_at = last.resets_at
        reset_passed = resets_at is not None and resets_at <= now
        seconds_to_reset = None
        if resets_at is not None and not reset_passed:
            seconds_to_reset = int((resets_at - now).total_seconds())
        rows.append({
            "window_id": window_id,
            "provider": window_id.split(":", 1)[0],
            "key": window_id.split(":", 1)[1] if ":" in window_id else window_id,
            "latest_used_percent": last.used_percent,
            "latest_at": _iso(last.at),
            "change_percent": change,
            "change_since": _iso(change_since),
            "resets_changed": resets_changed,
            "average_per_day": average,
            "average_days": average_days,
            "previous_used_percent": previous_closed.used if previous_closed else None,
            "previous_closed_at": _iso(previous_closed.closed_at) if previous_closed else None,
            "resets_at": _iso(resets_at),
            "remaining_percent": max(0.0, 100.0 - last.used_percent),
            "seconds_to_reset": seconds_to_reset,
            "reset_passed": reset_passed,
            "samples": len(samples),
            "samples_in_range": len(in_range),
        })
    return rows


def format_row(row: Dict[str, Any]) -> str:
    """サマリ 1 窓ぶんの 3 行 (窓 ID + 最新 / 変化・ペース / リセットと残り)。"""
    latest = t("cli.summary.latest", used=_fmt_num(row["latest_used_percent"]),
               at=_fmt_dt_short(datetime.fromisoformat(row["latest_at"])))
    lines = [t("cli.summary.head", window=row["window_id"], latest=latest)]

    middle: List[str] = []
    if row["change_percent"] is not None:
        middle.append(t("cli.summary.change",
                        change=_signed(row["change_percent"]),
                        since=_fmt_dt_short(datetime.fromisoformat(row["change_since"]))))
        if row["resets_changed"]:
            middle.append(t("cli.summary.reset_in_range"))
    else:
        middle.append(t("cli.summary.change_unknown"))
    if row["average_per_day"] is not None:
        middle.append(t("cli.summary.pace", pace=_fmt_num(row["average_per_day"]),
                        days=_fmt_num(row["average_days"])))
    else:
        middle.append(t("cli.summary.pace_unknown"))
    if row["previous_used_percent"] is not None:
        middle.append(t("cli.summary.previous", used=_fmt_num(row["previous_used_percent"])))
    if middle:
        lines.append("  " + " · ".join(middle))

    tail: List[str] = []
    if row["resets_at"] is None:
        tail.append(t("cli.summary.reset_unknown"))
    elif row["reset_passed"]:
        tail.append(t("cli.summary.reset_passed",
                      at=_fmt_dt_short(datetime.fromisoformat(row["resets_at"]))))
    else:
        tail.append(t("cli.summary.reset",
                      at=_fmt_dt_short(datetime.fromisoformat(row["resets_at"])),
                      span=_fmt_span(timedelta(seconds=row["seconds_to_reset"] or 0))))
    tail.append(t("cli.summary.remaining", used=_fmt_num(row["remaining_percent"])))
    lines.append("  " + " · ".join(tail))
    return "\n".join(lines)


def format_summary(rows: List[Dict[str, Any]], now: datetime,
                   days: float, retention_days: float) -> str:
    """テキストのサマリ全体 (見出し + 窓ごとの行)。"""
    header = t("cli.summary.header", days=_fmt_num(days),
               retention=_fmt_num(retention_days), now=_fmt_dt_short(now))
    if not rows:
        return header + "\n" + t("cli.summary.empty") + "\n"
    return header + "\n" + "\n".join(format_row(row) for row in rows) + "\n"


def summary_payload(rows: List[Dict[str, Any]], now: datetime,
                    days: float, retention_days: float) -> Dict[str, Any]:
    """summary --json の応答 (app 連携用)。"""
    return {
        "generated_at": _iso(now),
        "days": days,
        "retention_days": retention_days,
        "windows": rows,
    }
