"""Append-only observation history of window usage, stored as JSONL.

One line per Sample: {"w": window_id, "t": ISO, "u": used_percent,
"r": resets_at ISO or null}. Lines older than the retention period (既定
DEFAULT_RETENTION_DAYS = 35 日、config の [history] retention_days で
変更できる) are dropped during record(); the file is rewritten at most once
per hour. 保持期間を延ばしても、既存の行は消さずにそのまま残る。

record() also detects the end of a window period (a new sample whose
resets_at differs from the previous one) and appends the previous period's
final used % to periods.jsonl (see periods.py), which feeds the
「前回 36% 余り」 display (Pace.previous_used).

保持期間を延ばすとファイルが大きくなるので、読み取りはファイルの状態を
キーにした解析キャッシュを通す。1 回の run ループで
build_cards・all_window_paces・recommend が同じファイルを何度も解析し直す
ことはない。record() の追記・整理、外部からの書き換え、retention_days の
変更のあとは、古い解析結果を使わずに読み直す。
record() はロック内で実ファイルを読み、内容が同じ場合だけ記録用の情報を使う。
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

from .stored_datetime import _as_utc, _parse_iso, _to_iso
from .atomic import atomic_write, private_mode
from .filecache import UNREAD, file_state, state_from_stat, unchanged
from .platform_support.config_lock import history_lock
from .platform_support.paths import data_dir
from .models import Sample, Window
from .periods import ClosedPeriod, Periods, decode_entry

log = logging.getLogger("quotacanvas")

DEFAULT_PATH = data_dir() / "history.jsonl"

# 既定の保持期間 (日)。旧版は 8 日だったが、週次・月次の傾向を見られるよう
# 控えめに延ばした。config の [history] retention_days で変更できる。
# 延ばしても既存の history.jsonl は書き換えない (record 時の整理で、新しい
# 保持期間より古い行だけが消える)。短くしたときは次の整理で古い行が消える。
DEFAULT_RETENTION_DAYS = 35
PRUNE_AFTER = timedelta(days=DEFAULT_RETENTION_DAYS)  # 既定の保持期間 (互換用の名前)
MIN_GAP = timedelta(minutes=10)       # always sample at least this often
PRUNE_INTERVAL = timedelta(hours=1)   # rewrite the file at most this often
MAX_PENDING_PERIODS = 32              # periods へ保存できず保持する閉期間の上限
PENDING_FILENAME = "periods-pending.json"  # 保留中の閉期間の退避先 (history.jsonl と同じフォルダ)


def _same_reset(a: Optional[datetime], b: Optional[datetime]) -> bool:
    """APIs jitter resets_at by a few ms (or a second) between requests."""
    if a is None or b is None:
        return a is b
    return abs((a - b).total_seconds()) <= 60


def encode_sample(sample: Sample) -> str:
    """One JSONL line for a Sample."""
    return json.dumps(
        {
            "w": sample.window_id,
            "t": _to_iso(sample.at),
            "u": sample.used_percent,
            "r": _to_iso(sample.resets_at),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decode_line(line: str) -> Optional[Sample]:
    """Parse one JSONL line; broken lines return None and are ignored."""
    try:
        obj = json.loads(line)
        if not isinstance(obj, dict):
            return None
        at = _parse_iso(obj["t"])
        if at is None:
            return None
        if not isinstance(obj.get("w"), str) or isinstance(obj.get("u"), bool):
            return None
        used = float(obj["u"])
        if not math.isfinite(used):
            return None  # NaN/inf は JSON としても表示値としても扱わない
        resets_raw = obj.get("r")
        resets = _parse_iso(resets_raw)
        if resets_raw is not None and resets is None:
            return None
        return Sample(
            obj["w"],
            at,
            used,
            resets,
        )
    except (KeyError, TypeError, ValueError, OverflowError, json.JSONDecodeError):
        return None


def _decode_samples(raw: bytes) -> List[Sample]:
    samples: List[Sample] = []
    for raw_line in raw.splitlines():
        try:
            line = raw_line.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        if not line:
            continue
        sample = decode_line(line)
        if sample is not None:
            samples.append(sample)
    samples.sort(key=lambda s: (s.at, s.window_id))
    return samples


class _RecordCache(NamedTuple):
    digest: bytes
    latest: Dict[str, Sample]
    oldest_at: Optional[datetime]


class History:
    """Usage samples per window, appended to a JSONL file."""

    def __init__(self, path: Optional[os.PathLike] = None,
                 periods_path: Optional[os.PathLike] = None,
                 retention_days: Optional[float] = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_PATH
        # 閉じた期間 (前回の期間) は history.jsonl の隣の periods.jsonl に。
        # テストでは history を tmp に置くだけで本物の ~/Library を触らない。
        self.periods = Periods(periods_path) if periods_path is not None \
            else Periods(self.path.with_name("periods.jsonl"))
        # 保持期間 (config の [history] retention_days)。None なら既定値。
        self._retention_days = float(DEFAULT_RETENTION_DAYS)
        # 解析キャッシュ: ファイルの状態が変わったときだけ読み直す。
        # run ループの build_cards / all_window_paces / recommend が
        # 同じ history.jsonl を窓の数だけ解析し直さないようにするため。
        # all_samples() は (at, window_id) 順、_by_window は窓ごとの at 順。
        self._samples: List[Sample] = []
        self._by_window: Dict[str, List[Sample]] = {}
        self._samples_state: object = UNREAD
        self._record_cache: Optional[_RecordCache] = None
        # ファイルはあるのに読めなかったときの例外 (export / summary が
        # 空の成功ではなく失敗として伝えられるようにする)。読めなかった
        # 結果はキャッシュしない (次回また読む)。
        self.read_error: Optional[OSError] = None
        if retention_days is not None:
            self.retention_days = retention_days  # 検証とキャッシュ破棄は setter 側
        self._last_prune: Optional[datetime] = None
        # periods.jsonl へ保存できなかった閉じた期間。履歴サンプルとは独立に
        # 保持して record のたびに保存を再試行する。再起動で失われないよう、
        # history.jsonl と同じフォルダの小さなファイルに退避し、生成時に復元する。
        self._pending_path = self.path.with_name(PENDING_FILENAME)
        self._pending_periods: List[ClosedPeriod] = self._load_pending()
        # 同じ記録処理内で、保存に失敗した保留を永続化済みと扱わない。
        self._pending_dirty = False

    # ------------------------------------------------------------ public

    @property
    def retention_days(self) -> float:
        return self._retention_days

    @retention_days.setter
    def retention_days(self, value: float) -> None:
        """保持期間を変える。有限な正の数でなければ既定値にする。

        設定の再読み込みで日数が変わったら、その場で解析キャッシュを捨てる
        (整理の期限判定に古い日数を使い続けない)。"""
        try:
            days = float(value)
        except (TypeError, ValueError):
            days = float(DEFAULT_RETENTION_DAYS)
        if not math.isfinite(days) or days <= 0:
            days = float(DEFAULT_RETENTION_DAYS)
        if days != self._retention_days:
            self._invalidate()
            # 短くしたときは、次の record で新しい日数の整理をすぐ効かせる
            # (1 時間のスロットルで古い行が残り続けないように)。
            self._last_prune = None
        self._retention_days = days

    def record(self, windows: Iterable[Window], now: Optional[datetime] = None) -> List[Sample]:
        """Append a poll's changed samples and return only those written."""
        moment = _as_utc(now) if now is not None else datetime.now(timezone.utc)
        windows = tuple(windows)
        try:
            with history_lock(self.path, self.periods.path):
                return self._record_unlocked(windows, moment)
        except OSError as exc:
            log.warning("履歴の記録を見送ります: %s", exc)
            return []

    def _record_unlocked(self, windows: Iterable[Window], moment: datetime) -> List[Sample]:
        cached = self._read_for_record()
        if cached is None:
            return []

        self._pending_periods = self._load_pending(strict=True)
        self._pending_dirty = False
        self._flush_pending_periods()
        latest = cached.latest.copy()
        appended: List[Sample] = []
        retry_needed = False
        for window in windows:
            previous = latest.get(window.id)
            reset_changed = previous is not None and not _same_reset(
                previous.resets_at, window.resets_at)
            if (previous is not None and not reset_changed
                    and previous.used_percent == window.used_percent
                    and moment - previous.at < MIN_GAP):
                continue
            # Both reset times must be known to identify a closed period.
            if (reset_changed and moment >= previous.at and previous.resets_at is not None
                    and window.resets_at is not None
                    and not self._save_closed(ClosedPeriod(
                        window.id, previous.resets_at, previous.used_percent, moment))):
                retry_needed = True
                continue
            sample = Sample(window.id, moment, window.used_percent, window.resets_at)
            appended.append(sample)
            if previous is None or moment >= previous.at:
                latest[window.id] = sample
        if appended and not self._append(appended):
            return []  # An interrupted append can leave some data on disk.
        # Pruning must not discard the previous sample needed for a failed roll.
        if not retry_needed:
            self._prune_old(moment, cached.oldest_at)
        return appended

    def samples(self, window_id: str) -> List[Sample]:
        """All stored samples for one window, oldest first (cached per file state)."""
        self._ensure_samples()
        return list(self._by_window.get(window_id, ()))

    def all_samples(self) -> List[Sample]:
        """All stored samples (every window), oldest first (export 用、読み取りのみ)。

        ファイルの状態が前回と同じなら、前に解析した結果をそのまま返す
        (run ループで build_cards / all_window_paces / recommend が同じ
        ファイルを何度も解析し直さない)。返すのはコピーで、呼び出し側が
        並べ替えても次の読み取りには影響しない。"""
        self._ensure_samples()
        return list(self._samples)

    def latest_by_window(self) -> "dict[str, Sample]":
        """Newest sample per window id currently on disk."""
        self._ensure_samples()
        latest: dict = {}
        for sample in self._samples:
            kept = latest.get(sample.window_id)
            if kept is None or sample.at >= kept.at:
                latest[sample.window_id] = sample
        return latest

    # ----------------------------------------------------------- private

    def _ensure_samples(self) -> None:
        """ファイルが変わっていれば読み直し、解析結果をキャッシュする。

        record の追記・整理、外部からの書き換え、retention_days の変更の
        あとは、古い解析結果を使わない。"""
        try:
            state = file_state(self.path)
        except OSError as exc:
            log.warning("history.jsonl の状態を確認できません: %s", exc)
            self._samples_state = UNREAD
            self.read_error = exc
            return
        if unchanged(self._samples_state, state):
            return
        raw, error = self._read_file()
        samples = _decode_samples(raw) if raw else []
        by_window: Dict[str, List[Sample]] = {}
        for sample in samples:  # samples は (at, window_id) 順
            by_window.setdefault(sample.window_id, []).append(sample)
        if error is None:
            # 公開メソッドが返す可変 Sample から記録用の値を切り離す。
            latest = {window_id: replace(items[-1]) for window_id, items in by_window.items()}
            self._record_cache = _RecordCache(sha256(raw).digest(), latest,
                                              samples[0].at if samples else None)
        self._samples = samples
        self._by_window = by_window
        # 読めなかったときはキャッシュ済みにしない (次回また読み直す)。
        self._samples_state = UNREAD if error is not None else state
        self.read_error = error

    def _read_for_record(self) -> Optional[_RecordCache]:
        raw, self.read_error = self._read_file()
        if self.read_error is not None:
            self._samples_state = UNREAD
            return None
        digest = sha256(raw).digest()
        cached = self._record_cache
        if cached is None or cached.digest != digest:
            samples = _decode_samples(raw)
            cached = _RecordCache(digest, {sample.window_id: sample for sample in samples},
                                  samples[0].at if samples else None)
            self._record_cache = cached
        return cached

    def _invalidate(self) -> None:
        """解析キャッシュを捨てて、次の読み取りでファイルを読み直させる。"""
        self._samples = []
        self._by_window = {}
        self._samples_state = UNREAD
        self._record_cache = None
        self.read_error = None

    def _read_file(self) -> Tuple[bytes, Optional[OSError]]:
        """ファイル全体を読む。読めなかったら空 + 例外。

        ファイルが無いだけ (まだ記録が無い) なら例外では返さない。あるのに
        読めない (権限・I/O エラー) ときだけ read_error に残し、export /
        summary が空の成功ではなく失敗として伝えられるようにする。"""
        try:
            return self.path.read_bytes(), None
        except FileNotFoundError:
            return b"", None
        except OSError as exc:
            log.warning("history.jsonl を読めません: %s", exc)
            return b"", exc

    def _save_closed(self, period: ClosedPeriod) -> bool:
        """閉じた期間か再試行用の保留が永続化できたら True。"""
        if self.periods._record_closed_unlocked(period.window_id, period.resets_at,
                                                period.used, period.closed_at):
            return True
        if self._remember_pending(period):
            log.warning("閉じた期間を保存できないため保留します: %s", period.window_id)
            return True
        log.warning("閉じた期間を保留できないため履歴の追記を見送ります: %s", period.window_id)
        return False

    def _remember_pending(self, period: ClosedPeriod) -> bool:
        """同じ (window_id, resets_at) は重複させず、上限を超えたら古い順に捨てる。"""
        if any(kept.window_id == period.window_id
               and _same_reset(kept.resets_at, period.resets_at)
               for kept in self._pending_periods):
            return not self._pending_dirty or self._persist_pending()
        self._pending_periods.append(period)
        while len(self._pending_periods) > MAX_PENDING_PERIODS:
            dropped = self._pending_periods.pop(0)
            log.warning("保留中の閉じた期間が上限を超えたため古いものを捨てます: %s",
                        dropped.window_id)
        return self._persist_pending()

    def _flush_pending_periods(self) -> None:
        """保持している閉じた期間の保存を再試行する (古い順)。"""
        if not self._pending_periods:
            return
        pending = self._pending_periods
        remaining: List[ClosedPeriod] = []
        for index, period in enumerate(pending):
            if not self.periods._record_closed_unlocked(period.window_id, period.resets_at,
                                                        period.used, period.closed_at):
                # 保存障害は環境側 (ディスク等) のことが多いので、1 回失敗したら
                # この record では打ち切り、残りは次回まとめて再試行する。
                remaining = pending[index:]
                break
        self._pending_periods = remaining
        if len(remaining) != len(pending):
            self._persist_pending()

    def _load_pending(self, *, strict: bool = False) -> List[ClosedPeriod]:
        """保留ファイルから閉じた期間を復元する。

        書き込む前の再読込では I/O エラーを伝え、読めない保留を上書きしない。"""
        try:
            raw = self._pending_path.read_bytes()
        except FileNotFoundError:
            return []
        except OSError as exc:
            if strict:
                raise
            log.warning("保留ファイルを読めないため無視します: %s", exc)
            return []
        try:
            items = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            log.warning("保留ファイルが壊れているため無視します: %s", exc)
            return []
        if not isinstance(items, list):
            log.warning("保留ファイルの形式が違うため無視します: %s", self._pending_path)
            return []
        pending: List[ClosedPeriod] = []
        for item in items:
            try:
                period = decode_entry(item)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue  # 壊れた 1 件だけなら他の保留は生かす
            if period is not None:
                pending.append(period)
        return pending[-MAX_PENDING_PERIODS:]

    def _persist_pending(self) -> bool:
        """保留リストをファイルに反映する。空になったらファイルを消す。

        次回はディスクから読み直し、保存できた項目を再試行する。"""
        if not self._pending_periods:
            try:
                self._pending_path.unlink(missing_ok=True)
            except OSError as exc:
                self._pending_dirty = True
                log.warning("保留ファイルを消せません: %s", exc)
                return False
            self._pending_dirty = False
            return True
        entries = [{"window_id": period.window_id,
                    "resets_at": _to_iso(period.resets_at),
                    "used": period.used,
                    "closed_at": _to_iso(period.closed_at)}
                   for period in self._pending_periods]

        def write(handle):
            handle.write(payload.encode("utf-8"))

        try:
            payload = json.dumps(entries, ensure_ascii=False,
                                 separators=(",", ":"), allow_nan=False)
            atomic_write(self._pending_path, write, mode=private_mode(self._pending_path))
        except (OSError, ValueError) as exc:
            self._pending_dirty = True
            log.warning("保留ファイルに書けません: %s", exc)
            return False
        self._pending_dirty = False
        return True

    def _iter_file(self) -> Iterator[Sample]:
        """互換用: 現在のファイル内容を順に返す (解析キャッシュは作らない)。"""
        raw, _ = self._read_file()
        yield from _decode_samples(raw)

    def _append(self, samples: List[Sample]) -> bool:
        """追記できたら True。書けなくても常駐ループを止めない (次回また試す)。

        追記したら解析キャッシュを捨て、次の読み取りで新しい行を含めて
        解析し直す (古い解析結果を返さない)。"""
        self._invalidate()
        try:
            with os.fdopen(os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o600), "a+b") as handle:
                if handle.tell():
                    handle.seek(-1, os.SEEK_END)
                    if handle.read(1) != b"\n":
                        handle.write(b"\n")
                for sample in samples:
                    handle.write((encode_sample(sample) + "\n").encode("utf-8"))
        except OSError as exc:
            log.warning("history.jsonl に追記できません: %s", exc)
            return False
        return True

    def _prune_old(self, now: datetime, oldest_at: Optional[datetime]) -> None:
        """Drop samples older than the retention period, rewriting the file at
        most once per PRUNE_INTERVAL."""
        if self._last_prune is not None and (now - self._last_prune) < PRUNE_INTERVAL:
            return
        cutoff = now - timedelta(days=self.retention_days)
        if oldest_at is None or oldest_at >= cutoff:
            self._last_prune = now
            return

        try:
            # Read the actual file after our append. The initial read only tells
            # us whether to try pruning, since an external writer can bypass the lock.
            with self.path.open("rb") as handle:
                info = os.fstat(handle.fileno())
                samples = _decode_samples(handle.read())
            revision = state_from_stat(info)
            keep = [sample for sample in samples if sample.at >= cutoff]

            def check_revision() -> None:
                if file_state(self.path) != revision:
                    raise OSError("整理中に history.jsonl が更新されました")

            if len(keep) == len(samples):
                check_revision()
            else:
                def write(handle):
                    for sample in keep:
                        handle.write((encode_sample(sample) + "\n").encode("utf-8"))

                atomic_write(self.path, write, mode=info.st_mode & 0o600,
                             before_replace=check_revision)
                self._invalidate()
        except OSError as exc:
            # Leave the pruning time unchanged so the next record can retry.
            log.warning("history.jsonl を整理できません: %s", exc)
            return
        self._last_prune = now
