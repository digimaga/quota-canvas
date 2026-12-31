"""解析キャッシュ (history.py / periods.py / filecache.py) のテスト。

保持期間を延ばすと history.jsonl が大きくなるため、run ループ 1 周で
build_cards / all_window_paces / recommend が同じファイルを窓の数だけ
解析し直さないことを、ファイル読み取り回数で固定する。record の追記・
整理、外部からの書き換え、retention_days の変更のあとに古い解析結果を
使わないことも同じく固定する。ファイルはすべて tmp_path の dummy data。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from quotacanvas import cli
from quotacanvas.history import History
from quotacanvas.models import ProviderUsage, Sample, Window
from quotacanvas.recommend import recommend

UTC = timezone.utc
T0 = datetime(2026, 10, 24, 9, 0, 0, tzinfo=UTC)


def _win(key="5h", used=10.0, resets=None, provider="claude"):
    return Window(provider, key, "5時間", used, resets, timedelta(hours=5))


def _line(at, used, resets=None, window_id="claude:5h"):
    return json.dumps({
        "w": window_id,
        "t": at.isoformat(),
        "u": used,
        "r": resets.isoformat() if resets is not None else None,
    })


def _write_history(tmp_path, lines):
    path = tmp_path / "history.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _count_history_reads(monkeypatch, history):
    """History._read_file の呼び出し回数を数える。"""
    calls = []
    original = history._read_file

    def wrapped():
        calls.append(1)
        return original()

    monkeypatch.setattr(history, "_read_file", wrapped)
    return calls


def _count_period_reads(monkeypatch, history):
    """Periods._read_entries の呼び出し回数を数える。"""
    calls = []
    original = history.periods._read_entries

    def wrapped():
        calls.append(1)
        return original()

    monkeypatch.setattr(history.periods, "_read_entries", wrapped)
    return calls


# ------------------------------------------------------------ history cache


def test_all_samples_reads_file_once_for_repeated_calls(tmp_path, monkeypatch):
    path = _write_history(tmp_path, [_line(T0, 10.0), _line(T0, 20.0, window_id="glm:5h")])
    history = History(path)
    reads = _count_history_reads(monkeypatch, history)
    first = history.all_samples()
    second = history.all_samples()
    assert [s.used_percent for s in first] == [10.0, 20.0]
    assert second == first
    assert len(reads) == 1  # 2 回目は解析キャッシュを使う


def test_samples_per_window_reuse_one_parse(tmp_path, monkeypatch):
    path = _write_history(tmp_path, [
        _line(T0, 10.0),
        _line(T0 + timedelta(minutes=10), 11.0),
        _line(T0 + timedelta(minutes=20), 30.0, window_id="glm:5h"),
    ])
    history = History(path)
    reads = _count_history_reads(monkeypatch, history)
    assert [s.used_percent for s in history.samples("claude:5h")] == [10.0, 11.0]
    assert [s.used_percent for s in history.samples("glm:5h")] == [30.0]
    assert history.latest_by_window()["glm:5h"].used_percent == 30.0
    assert len(history.all_samples()) == 3
    assert len(reads) == 1


def test_external_write_is_picked_up_after_cache(tmp_path, monkeypatch):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    history = History(path)
    reads = _count_history_reads(monkeypatch, history)
    assert [s.used_percent for s in history.all_samples()] == [10.0]
    # 外部 (別プロセス) が 1 行追記した: 更新時刻・サイズが変わるので読み直す
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_line(T0 + timedelta(minutes=10), 20.0) + "\n")
    assert [s.used_percent for s in history.all_samples()] == [10.0, 20.0]
    assert len(reads) == 2


def test_same_size_rewrite_with_restored_mtime_invalidates_cache(tmp_path, monkeypatch):
    path = _write_history(tmp_path, [_line(T0, 11.0)])
    history = History(path)
    reads = _count_history_reads(monkeypatch, history)
    assert [s.used_percent for s in history.all_samples()] == [11.0]
    original = path.stat()
    path.write_text(_line(T0, 22.0) + "\n", encoding="utf-8")
    assert path.stat().st_size == original.st_size
    # ファイルシステムの時刻精度に依存せず、状態変更時刻だけを進める。
    with patch.object(history, "path", wraps=path) as source:
        source.stat.return_value = SimpleNamespace(
            st_dev=original.st_dev, st_ino=original.st_ino, st_size=original.st_size,
            st_mtime_ns=original.st_mtime_ns, st_ctime_ns=original.st_ctime_ns + 1,
        )
        assert [s.used_percent for s in history.all_samples()] == [22.0]
        assert len(reads) == 2


def test_record_sees_same_size_rewrite_with_restored_mtime(tmp_path):
    path = _write_history(tmp_path, [_line(T0, 11.0)])
    history = History(path)
    assert history.all_samples()[0].used_percent == 11.0
    original = path.stat()
    _write_history(tmp_path, [_line(T0, 22.0)])
    os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert len(history.record([_win(used=11.0)], now=T0 + timedelta(minutes=1))) == 1
    assert [s.used_percent for s in history.all_samples()] == [22.0, 11.0]


def test_atomic_replace_with_same_size_is_picked_up(tmp_path, monkeypatch):
    # 同じサイズの別内容に置き換えても (atomic write の os.replace)、inode が
    # 変わるので古い解析結果を使わない。
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    history = History(path)
    reads = _count_history_reads(monkeypatch, history)
    assert [s.used_percent for s in history.all_samples()] == [10.0]
    replacement = _line(T0, 55.0)
    assert len(replacement) == len(path.read_text(encoding="utf-8").strip())
    tmp = tmp_path / "history.new"
    tmp.write_text(replacement + "\n", encoding="utf-8")
    os.replace(tmp, path)
    assert [s.used_percent for s in history.all_samples()] == [55.0]
    assert len(reads) == 2


def test_record_invalidates_cache_and_appends(tmp_path, monkeypatch):
    path = tmp_path / "history.jsonl"
    history = History(path)
    reads = _count_history_reads(monkeypatch, history)
    history.record([_win(used=10.0)], now=T0)
    # 追記のあとに古い解析結果 (空) を返さない
    assert [s.used_percent for s in history.samples("claude:5h")] == [10.0]
    history.record([_win(used=20.0)], now=T0 + timedelta(minutes=20))
    assert [s.used_percent for s in history.samples("claude:5h")] == [10.0, 20.0]
    # 記録と表示はそれぞれ 1 回ずつ読み取れば足りる。
    assert len(reads) <= 4


def test_retention_change_invalidates_cache_and_prunes_immediately(tmp_path, monkeypatch):
    # 20 日前の行がある状態でキャッシュを作り、保持期間を 10 日に縮める。
    # 次の record で (1 時間のスロットルを待たずに) 古い行が消えること。
    path = _write_history(tmp_path, [
        _line(T0 - timedelta(days=20), 1.0),
        _line(T0 - timedelta(days=2), 2.0),
    ])
    history = History(path, retention_days=35)
    assert [s.used_percent for s in history.all_samples()] == [1.0, 2.0]
    history.retention_days = 10
    history.record([_win(used=10.0)], now=T0)
    assert [s.used_percent for s in history.all_samples()] == [2.0, 10.0]


def test_retention_change_does_not_reuse_old_parse(tmp_path):
    # 保持期間を延ばしただけでは既存の行を消さない (移行時に履歴を消さない)。
    path = _write_history(tmp_path, [_line(T0 - timedelta(days=100), 1.0)])
    history = History(path, retention_days=35)
    assert len(history.all_samples()) == 1  # 解析キャッシュを作る
    history.retention_days = 200
    assert [s.used_percent for s in history.all_samples()] == [1.0]
    assert path.read_text(encoding="utf-8").count("\n") == 1


def test_invalid_retention_after_cache_falls_back_to_default(tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    history = History(path)
    history.all_samples()
    history.retention_days = float("nan")
    assert history.retention_days > 8


# -------------------------------------------------------- periods cache


def test_previous_used_per_window_reads_periods_once(tmp_path, monkeypatch):
    resets = T0 + timedelta(hours=5)
    history = History(tmp_path / "history.jsonl")
    history.record([_win(used=64.0, resets=resets)], now=T0)
    history.record([_win(used=1.0, resets=resets + timedelta(hours=5))],
                   now=T0 + timedelta(hours=5))
    reads = _count_period_reads(monkeypatch, history)
    assert history.periods.previous_used("claude:5h") == 64.0
    assert history.periods.previous_used("claude:5h") == 64.0
    assert history.periods.all_periods()
    assert len(reads) == 1


def test_periods_cache_sees_new_record(tmp_path, monkeypatch):
    history = History(tmp_path / "history.jsonl")
    resets = T0 + timedelta(hours=5)
    history.record([_win(used=64.0, resets=resets)], now=T0)
    assert history.periods.previous_used("claude:5h") is None  # キャッシュを作る
    history.record([_win(used=1.0, resets=resets + timedelta(hours=5))],
                   now=T0 + timedelta(hours=5))
    assert history.periods.previous_used("claude:5h") == 64.0


# ------------------------------------------- run ループ 1 周で 1 回だけ解析


def test_run_loop_parses_each_file_once(tmp_path, monkeypatch):
    """build_cards / all_window_paces / recommend が同じ解析を繰り返さない。"""
    resets = T0 + timedelta(hours=5)
    path = _write_history(tmp_path, [
        _line(T0 - timedelta(hours=2), 5.0, resets),
        _line(T0 - timedelta(hours=1), 8.0, resets),
        _line(T0, 10.0, resets),
        _line(T0, 30.0, resets, window_id="glm:5h"),
        _line(T0, 40.0, resets + timedelta(days=7), window_id="codex:weekly"),
    ])
    history = History(path)
    periods_path = tmp_path / "periods.jsonl"
    periods_path.write_text("", encoding="utf-8")
    windows = [
        Window("claude", "5h", "5時間", 10.0, resets, timedelta(hours=5)),
        Window("glm", "5h", "5時間", 30.0, resets, timedelta(hours=5)),
        Window("codex", "weekly", "週間", 40.0, resets + timedelta(days=7),
               timedelta(days=7)),
    ]
    usages = [
        ProviderUsage("claude", "Claude Max", [windows[0]], None, T0),
        ProviderUsage("glm", "GLM", [windows[1]], None, T0),
        ProviderUsage("codex", "Codex", [windows[2]], None, T0),
    ]
    history_reads = _count_history_reads(monkeypatch, history)
    period_reads = _count_period_reads(monkeypatch, history)

    cards = cli.build_cards(usages, history, T0)
    all_json = cli.all_window_paces(usages, history, T0)
    rec = recommend(usages, history, T0)

    assert len(cards) == 3
    assert len(all_json) == 3
    assert rec is not None
    assert len(history_reads) == 1
    assert len(period_reads) == 1


def test_cache_does_not_change_samples_ordering(tmp_path):
    path = _write_history(tmp_path, [
        _line(T0 + timedelta(minutes=10), 2.0),
        _line(T0, 1.0),
        _line(T0, 3.0, window_id="aaa:5h"),
    ])
    history = History(path)
    samples = history.all_samples()
    assert [(s.at, s.window_id) for s in samples] == sorted(
        (s.at, s.window_id) for s in samples)
    assert [s.used_percent for s in history.samples("claude:5h")] == [1.0, 2.0]


def test_all_samples_returns_copy(tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0), _line(T0, 20.0)])
    history = History(path)
    got = history.all_samples()
    got.reverse()
    assert [s.used_percent for s in history.all_samples()] == [10.0, 20.0]


def test_unreadable_history_keeps_last_good_and_reports_error(tmp_path, monkeypatch):
    # ファイルが無いのは「まだ記録が無い」だけ。あるのに読めないときだけ
    # read_error を立て、export / summary が失敗として伝えられるようにする。
    path = tmp_path / "history.jsonl"
    history = History(path)
    assert history.all_samples() == []
    assert history.read_error is None
    path.mkdir()  # IsADirectoryError
    history.retention_days = 20  # キャッシュを捨てて読み直させる
    assert history.all_samples() == []
    assert isinstance(history.read_error, OSError)


def test_history_read_error_is_cleared_after_recovery(tmp_path):
    path = tmp_path / "history.jsonl"
    path.mkdir()
    history = History(path)
    assert history.all_samples() == []
    assert isinstance(history.read_error, OSError)
    path.rmdir()
    path.write_text(_line(T0, 10.0) + "\n", encoding="utf-8")
    assert [s.used_percent for s in history.all_samples()] == [10.0]
    assert history.read_error is None


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf")])
def test_invalid_retention_falls_back(tmp_path, bad):
    history = History(tmp_path / "history.jsonl", retention_days=bad)
    assert history.retention_days > 8


def test_sample_dataclass_equality_used_by_cache_tests():
    sample = Sample("claude:5h", T0, 1.0, None)
    assert sample == Sample("claude:5h", T0, 1.0, None)
