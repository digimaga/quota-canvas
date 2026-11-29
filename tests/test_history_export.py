"""履歴 export / 週次 (期間) サマリ / 保持期間の設定 (history_export.py・config)。

ファイルは必ず tmp_path に置き、本物の ~/Library は触らない。サンプルは
テスト内で組み立てた dummy data だけ。
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import cli, history_export
from quotacanvas.config import (ConfigError, config_from_dict, config_to_dict,
                                format_toml, load_config)
from quotacanvas.history import DEFAULT_RETENTION_DAYS, History
from quotacanvas.models import Window

UTC = timezone.utc
T0 = datetime(2026, 10, 24, 9, 0, 0, tzinfo=UTC)


def _win(provider="claude", key="5h", used=10.0, resets=None):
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


# ------------------------------------------------------------------ export


def test_export_payload_reads_samples_and_periods(tmp_path):
    resets = T0 + timedelta(hours=5)
    history = History(tmp_path / "history.jsonl")
    history.record([_win(used=10.0, resets=resets)], now=T0)
    history.record([_win(used=20.0, resets=resets)], now=T0 + timedelta(minutes=20))
    # 期間の切り替わりで閉じた期間が periods.jsonl に入る
    history.record([_win(used=5.0, resets=resets + timedelta(hours=5))],
                   now=T0 + timedelta(hours=5))

    payload = history_export.export_payload(history, T0 + timedelta(hours=6))
    assert payload["retention_days"] == float(DEFAULT_RETENTION_DAYS)
    assert [s["used_percent"] for s in payload["samples"]] == [10.0, 20.0, 5.0]
    assert payload["samples"][0]["window_id"] == "claude:5h"
    assert payload["samples"][0]["at"] == T0.isoformat()
    assert len(payload["periods"]) == 1
    assert payload["periods"][0]["used_percent"] == 20.0
    assert payload["periods"][0]["resets_at"] == resets.isoformat()


def test_export_payload_missing_files_is_empty(tmp_path):
    history = History(tmp_path / "history.jsonl")
    payload = history_export.export_payload(history, T0)
    assert payload["samples"] == []
    assert payload["periods"] == []


def test_csv_has_header_and_kind_column(tmp_path):
    history = History(tmp_path / "history.jsonl")
    history.record([_win(used=10.0, resets=T0 + timedelta(hours=5))], now=T0)
    payload = history_export.export_payload(history, T0 + timedelta(hours=1))
    text = history_export.payload_to_csv(payload)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert list(rows[0]) == list(history_export.CSV_COLUMNS)
    assert rows[0]["kind"] == "sample"
    assert rows[0]["window_id"] == "claude:5h"
    assert float(rows[0]["used_percent"]) == 10.0
    assert rows[0]["closed_at"] == ""


def test_csv_includes_closed_periods_as_period_rows(tmp_path):
    resets = T0 + timedelta(hours=5)
    history = History(tmp_path / "history.jsonl")
    history.record([_win(used=64.0, resets=resets)], now=T0)
    history.record([_win(used=2.0, resets=resets + timedelta(hours=5))],
                   now=T0 + timedelta(hours=5))
    payload = history_export.export_payload(history, T0 + timedelta(hours=6))
    rows = list(csv.DictReader(io.StringIO(history_export.payload_to_csv(payload))))
    periods = [r for r in rows if r["kind"] == "period"]
    assert len(periods) == 1
    assert float(periods[0]["used_percent"]) == 64.0
    assert periods[0]["at"] == ""  # 期間の行は at を使わない (closed_at を使う)
    assert periods[0]["closed_at"] == (T0 + timedelta(hours=5)).isoformat()


def test_json_payload_is_utf8_and_parses(tmp_path):
    history = History(tmp_path / "history.jsonl")
    history.record([_win(used=1.5)], now=T0)
    text = history_export.payload_to_json(
        history_export.export_payload(history, T0 + timedelta(minutes=1)))
    assert json.loads(text)["samples"][0]["used_percent"] == 1.5


def test_export_never_writes_history(tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    before = path.read_bytes()
    history = History(path)
    history_export.export_payload(history, T0 + timedelta(days=1))
    history_export.summarize(history, T0 + timedelta(days=1))
    assert path.read_bytes() == before
    assert not (tmp_path / "periods.jsonl").exists()


# ----------------------------------------------------------------- summary


def test_summarize_reports_latest_change_and_pace(tmp_path):
    resets = T0 + timedelta(hours=5)
    path = _write_history(tmp_path, [
        _line(T0, 10.0, resets),
        _line(T0 + timedelta(hours=1), 14.0, resets),
        _line(T0 + timedelta(hours=2), 18.0, resets),
    ])
    rows = history_export.summarize(History(path), T0 + timedelta(hours=3))
    assert len(rows) == 1
    row = rows[0]
    assert row["window_id"] == "claude:5h"
    assert row["provider"] == "claude" and row["key"] == "5h"
    assert row["latest_used_percent"] == 18.0
    assert row["change_percent"] == pytest.approx(8.0)
    assert row["change_since"] == T0.isoformat()
    assert row["average_per_day"] == pytest.approx(8.0 / (2 / 24))
    assert row["average_days"] == pytest.approx(2 / 24)
    assert row["remaining_percent"] == pytest.approx(82.0)
    assert row["seconds_to_reset"] == int((resets - (T0 + timedelta(hours=3))).total_seconds())
    assert row["reset_passed"] is False
    assert row["samples"] == 3 and row["samples_in_range"] == 3


def test_summarize_marks_range_crossing_a_reset(tmp_path):
    r1 = T0 + timedelta(hours=5)
    r2 = r1 + timedelta(hours=5)
    path = _write_history(tmp_path, [
        _line(T0, 60.0, r1),
        _line(r1 + timedelta(minutes=10), 3.0, r2),
    ])
    rows = history_export.summarize(History(path), r1 + timedelta(hours=1))
    assert rows[0]["resets_changed"] is True
    # リセットをまたぐので平均ペースは現在の期間 (2 件未満) からは出さない
    assert rows[0]["average_per_day"] is None


def test_summarize_hides_change_with_single_sample_in_range(tmp_path):
    path = _write_history(tmp_path, [
        _line(T0 - timedelta(days=10), 5.0),
        _line(T0, 20.0),
    ])
    rows = history_export.summarize(History(path), T0 + timedelta(hours=1), days=7)
    assert rows[0]["change_percent"] is None
    assert rows[0]["samples"] == 2 and rows[0]["samples_in_range"] == 1


def test_summarize_marks_passed_reset(tmp_path):
    path = _write_history(tmp_path, [_line(T0, 99.0, T0 - timedelta(minutes=5))])
    rows = history_export.summarize(History(path), T0)
    assert rows[0]["reset_passed"] is True
    assert rows[0]["seconds_to_reset"] is None


def test_summarize_reports_previous_period_used(tmp_path):
    r1 = T0 + timedelta(hours=5)
    r2 = r1 + timedelta(hours=5)
    history = History(tmp_path / "history.jsonl")
    history.record([_win(used=64.0, resets=r1)], now=T0)
    history.record([_win(used=3.0, resets=r2)], now=r1)
    rows = history_export.summarize(history, r1 + timedelta(hours=1))
    assert rows[0]["previous_used_percent"] == pytest.approx(64.0)
    assert rows[0]["previous_closed_at"] == r1.isoformat()


def test_summarize_empty_history(tmp_path):
    assert history_export.summarize(History(tmp_path / "history.jsonl"), T0) == []


def test_format_summary_text_and_empty(tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0, T0 + timedelta(hours=5))])
    history = History(path)
    rows = history_export.summarize(history, T0 + timedelta(hours=1))
    text = history_export.format_summary(rows, T0 + timedelta(hours=1), 7, 35)
    assert "claude:5h" in text
    assert "10%" in text
    empty = history_export.format_summary([], T0, 7, 35)
    assert "履歴がありません" in empty


# ------------------------------------------------- 保持期間 (retention_days)


def test_retention_default_is_longer_than_old_eight_days(tmp_path):
    history = History(tmp_path / "history.jsonl")
    assert history.retention_days == float(DEFAULT_RETENTION_DAYS)
    assert 8 < history.retention_days <= 366


def test_record_keeps_samples_older_than_eight_days(tmp_path):
    # 旧版の 8 日で消えていた 20 日前の行が残る (月次の傾向が見られる)
    path = _write_history(tmp_path, [
        _line(T0 - timedelta(days=20), 1.0),
        _line(T0 - timedelta(days=9), 2.0),
    ])
    history = History(path)
    history.record([_win(used=10.0)], now=T0)
    assert [s.used_percent for s in history.samples("claude:5h")] == [1.0, 2.0, 10.0]


def test_record_prunes_beyond_configured_retention(tmp_path):
    path = _write_history(tmp_path, [
        _line(T0 - timedelta(days=40), 1.0),
        _line(T0 - timedelta(days=20), 2.0),
    ])
    history = History(path, retention_days=30)
    history.record([_win(used=10.0)], now=T0)
    assert [s.used_percent for s in history.samples("claude:5h")] == [2.0, 10.0]


def test_retention_does_not_touch_existing_file_without_record(tmp_path):
    # 生成・読み取りだけでは既存のファイルを書き換えない (移行は record 時の整理だけ)
    path = _write_history(tmp_path, [_line(T0 - timedelta(days=100), 1.0)])
    before = path.read_bytes()
    history = History(path, retention_days=35)
    assert len(history.all_samples()) == 1
    assert path.read_bytes() == before


def test_invalid_retention_falls_back_to_default(tmp_path):
    for bad in (0, -1, float("nan"), float("inf")):
        history = History(tmp_path / "history.jsonl", retention_days=bad)
        assert history.retention_days == float(DEFAULT_RETENTION_DAYS)


# -------------------------------------------------------- config [history]


def test_config_history_defaults(tmp_path):
    cfg = load_config(tmp_path / "none.toml")
    assert cfg.history.retention_days == float(DEFAULT_RETENTION_DAYS)
    assert config_to_dict(cfg)["history"] == {
        "retention_days": float(DEFAULT_RETENTION_DAYS)}


def test_config_history_retention_roundtrips(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[history]\nretention_days = 60\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.history.retention_days == 60.0
    d = config_to_dict(cfg)
    assert d["history"] == {"retention_days": 60.0}
    assert config_to_dict(config_from_dict(d)) == d
    # format_toml で書き出した設定もそのまま読み戻せる (save_config と同じ経路)
    assert load_config_from_text(tmp_path, format_toml(cfg)).history.retention_days == 60.0


def test_config_history_invalid_retention_raises(tmp_path):
    for text in ("[history]\nretention_days = 0\n",
                 "[history]\nretention_days = -1\n",
                 '[history]\nretention_days = "30"\n',
                 "[history]\nretention_days = 400\n"):
        path = tmp_path / "config.toml"
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ConfigError) as ei:
            load_config(path)
        assert "history.retention_days" in str(ei.value)


def test_config_unknown_history_key_is_ignored(tmp_path, caplog):
    path = tmp_path / "config.toml"
    path.write_text("[history]\nretention_days = 30\nkeep_forever = true\n",
                    encoding="utf-8")
    cfg = load_config(path)
    assert cfg.history.retention_days == 30.0
    assert any("history.keep_forever" in r.message for r in caplog.records)


def load_config_from_text(tmp_path, text):
    path = tmp_path / "written.toml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


# ------------------------------------------------------------- CLI (export / summary)

def _run(monkeypatch, capsys, argv):
    rc = cli.main(list(argv))
    return rc, capsys.readouterr().out


def test_cli_export_json_to_stdout(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0, T0 + timedelta(hours=5))])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "export"])
    assert rc == 0
    payload = json.loads(out)
    assert payload["samples"][0]["used_percent"] == 10.0
    assert payload["retention_days"] == float(DEFAULT_RETENTION_DAYS)


def test_cli_export_csv_format_flag(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "export", "--format", "csv"])
    assert rc == 0
    assert out.splitlines()[0] == ",".join(history_export.CSV_COLUMNS)


def test_cli_export_output_file_infers_csv(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    target = tmp_path / "out" / "history.csv"
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "export", "--output", str(target)])
    assert rc == 0
    assert target.exists()
    assert target.read_text(encoding="utf-8").splitlines()[0] == \
        ",".join(history_export.CSV_COLUMNS)
    assert "1 件" in out


def test_cli_export_bad_format(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    with pytest.raises(SystemExit):  # argparse の choices で弾く
        cli.main(["--config", str(tmp_path / "config.toml"),
                  "--history", str(path), "export", "--format", "xml"])


def test_cli_export_uses_config_retention(tmp_path, monkeypatch, capsys):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[history]\nretention_days = 90\n", encoding="utf-8")
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(cfg_path), "--history", str(path), "export"])
    assert rc == 0
    assert json.loads(out)["retention_days"] == 90.0


def test_cli_export_never_fetches(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])

    def fail_fetch(*args, **kwargs):
        raise AssertionError("export must not fetch")

    monkeypatch.setattr(cli.Poller, "fetch", fail_fetch)
    monkeypatch.setattr(cli.providers, "fetch_all", fail_fetch)
    rc, _ = _run(monkeypatch, capsys,
                 ["--config", str(tmp_path / "config.toml"),
                  "--history", str(path), "export"])
    assert rc == 0


def test_cli_summary_text(monkeypatch, capsys, tmp_path):
    now = datetime.now(timezone.utc)
    path = _write_history(tmp_path, [
        _line(now - timedelta(hours=2), 10.0, now + timedelta(days=1)),
        _line(now - timedelta(hours=1), 14.0, now + timedelta(days=1)),
    ])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "summary"])
    assert rc == 0
    assert "claude:5h" in out
    assert "14%" in out


def test_cli_summary_json(monkeypatch, capsys, tmp_path):
    now = datetime.now(timezone.utc)
    path = _write_history(tmp_path, [
        _line(now - timedelta(hours=2), 10.0, now + timedelta(days=1)),
        _line(now - timedelta(hours=1), 14.0, now + timedelta(days=1)),
    ])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "summary", "--json", "--days", "3"])
    assert rc == 0
    payload = json.loads(out)
    assert payload["days"] == 3.0
    assert payload["windows"][0]["window_id"] == "claude:5h"
    assert payload["windows"][0]["latest_used_percent"] == 14.0


def test_cli_summary_output_file(monkeypatch, capsys, tmp_path):
    now = datetime.now(timezone.utc)
    path = _write_history(tmp_path, [_line(now - timedelta(hours=1), 10.0)])
    target = tmp_path / "summary.txt"
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "summary", "--output", str(target)])
    assert rc == 0
    assert target.exists()
    assert "claude:5h" in target.read_text(encoding="utf-8")
    assert "1 件" in out


def test_cli_summary_bad_days(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "summary", "--days", "0"])
    assert rc == 2


def test_cli_summary_never_fetches(monkeypatch, capsys, tmp_path):
    now = datetime.now(timezone.utc)
    path = _write_history(tmp_path, [_line(now - timedelta(hours=1), 10.0)])

    def fail_fetch(*args, **kwargs):
        raise AssertionError("summary must not fetch")

    monkeypatch.setattr(cli.Poller, "fetch", fail_fetch)
    monkeypatch.setattr(cli.providers, "fetch_all", fail_fetch)
    rc, _ = _run(monkeypatch, capsys,
                 ["--config", str(tmp_path / "config.toml"),
                  "--history", str(path), "summary"])
    assert rc == 0


def test_cli_summary_english_has_no_japanese(monkeypatch, capsys, tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[display]\nlanguage = "en"\n', encoding="utf-8")
    now = datetime.now(timezone.utc)
    path = _write_history(tmp_path, [
        _line(now - timedelta(hours=2), 10.0, now + timedelta(days=1)),
        _line(now - timedelta(hours=1), 14.0, now + timedelta(days=1)),
    ])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(cfg_path), "--history", str(path), "summary"])
    assert rc == 0
    assert "latest 14%" in out
    assert not any("\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff" for ch in out)


def test_cli_summary_empty_history(monkeypatch, capsys, tmp_path):
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(tmp_path / "missing.jsonl"), "summary"])
    assert rc == 0
    assert "履歴がありません" in out


# ------------------------------------------------- CSV のエスケープと安全な失敗


def test_csv_escapes_commas_quotes_and_newlines(tmp_path):
    window_id = 'weird:"quoted",window\nsecond'
    path = _write_history(tmp_path, [_line(T0, 10.0, window_id=window_id)])
    history = History(path)
    text = history_export.payload_to_csv(history_export.export_payload(history, T0))
    # 1 行 = 1 レコード (埋め込んだ改行で行が割れない)
    rows = list(csv.reader(io.StringIO(text)))
    assert len(rows) == 2
    assert rows[0] == list(history_export.CSV_COLUMNS)
    assert rows[1][1] == window_id
    # 引用符・カンマ・改行を含む値は引用符で囲み、中の引用符は二重にする
    assert '"' in text
    assert '""quoted""' in text


def test_csv_roundtrip_by_dictreader_with_embedded_newline(tmp_path):
    window_id = "a,b\nc"
    path = _write_history(tmp_path, [_line(T0, 10.0, window_id=window_id)])
    history = History(path)
    text = history_export.payload_to_csv(history_export.export_payload(history, T0))
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 1
    assert rows[0]["window_id"] == window_id
    assert float(rows[0]["used_percent"]) == 10.0


def test_cli_export_write_failure_exits_1(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    target = blocker / "out.csv"  # 親がファイルなので書けない
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "export", "--output", str(target)])
    assert rc == 1
    err = capsys.readouterr().err
    assert "書き出せません" in err
    assert not target.exists()


def test_cli_summary_write_failure_exits_1(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "summary",
                   "--output", str(blocker / "out.txt")])
    assert rc == 1
    assert "書き出せません" in capsys.readouterr().err


def test_cli_export_refuses_to_overwrite_history_file(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    before = path.read_bytes()
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "export", "--output", str(path)])
    assert rc == 1
    assert path.read_bytes() == before  # 入力を壊さない
    assert "指定できません" in capsys.readouterr().err


def test_cli_export_refuses_to_overwrite_periods_file(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    periods = tmp_path / "periods.jsonl"
    periods.write_text("", encoding="utf-8")
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "export",
                   "--format", "json", "--output", str(periods)])
    assert rc == 1
    assert periods.read_text(encoding="utf-8") == ""


def test_cli_summary_refuses_to_overwrite_history_file(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    before = path.read_bytes()
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "summary", "--output", str(path)])
    assert rc == 1
    assert path.read_bytes() == before


def test_cli_export_unreadable_history_exits_1(monkeypatch, capsys, tmp_path):
    # 存在するのに読めない履歴を「空の成功」にしない (スクリプト連携で危険)
    path = tmp_path / "history.jsonl"
    path.mkdir()  # IsADirectoryError
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "export"])
    assert rc == 1
    assert "を読めない" in capsys.readouterr().err


def test_cli_summary_unreadable_history_exits_1(monkeypatch, capsys, tmp_path):
    path = tmp_path / "history.jsonl"
    path.mkdir()
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "summary", "--json"])
    assert rc == 1
    assert "を読めない" in capsys.readouterr().err


def test_cli_export_unreadable_periods_exits_1(monkeypatch, capsys, tmp_path):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    (tmp_path / "periods.jsonl").mkdir()  # 読めない periods.jsonl
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "export"])
    assert rc == 1
    assert "を読めない" in capsys.readouterr().err


def test_cli_export_missing_history_still_succeeds(monkeypatch, capsys, tmp_path):
    # ファイルが無いだけ (まだ記録が無い) のはこれまでどおり空の成功
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(tmp_path / "missing.jsonl"), "export"])
    assert rc == 0
    assert json.loads(out)["samples"] == []


# --------------------------------------------- --days の境界と非有限値


@pytest.mark.parametrize("days", ["1", "366", "1.5"])
def test_cli_summary_accepts_days_at_bounds(monkeypatch, capsys, tmp_path, days):
    now = datetime.now(timezone.utc)
    path = _write_history(tmp_path, [_line(now - timedelta(hours=1), 10.0)])
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "config.toml"),
                    "--history", str(path), "summary", "--json", "--days", days])
    assert rc == 0
    assert json.loads(out)["days"] == float(days)


@pytest.mark.parametrize("days", ["0", "0.5", "-1", "367", "nan", "inf"])
def test_cli_summary_rejects_out_of_range_days(monkeypatch, capsys, tmp_path, days):
    path = _write_history(tmp_path, [_line(T0, 10.0)])
    rc = cli.main(["--config", str(tmp_path / "config.toml"),
                   "--history", str(path), "summary", "--days", days])
    assert rc == 2
    assert "1〜366" in capsys.readouterr().err


# ------------------------------------- 設定再読み込みと保持日数の追従


def test_apply_history_settings_prunes_with_new_days(tmp_path):
    # run の設定再読み込みで日数が変わったら、次の record で新しい日数を使う
    path = _write_history(tmp_path, [
        _line(T0 - timedelta(days=20), 1.0),
        _line(T0 - timedelta(days=2), 2.0),
    ])
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[history]\nretention_days = 10\n", encoding="utf-8")
    history = History(path, retention_days=35)
    assert len(history.all_samples()) == 2  # 旧設定でキャッシュを作る
    cli._apply_history_settings(history, load_config(cfg_path))
    assert history.retention_days == 10.0
    history.record([_win(used=10.0)], now=T0)
    assert [s.used_percent for s in history.all_samples()] == [2.0, 10.0]


def test_apply_history_settings_extends_retention_without_losing_rows(tmp_path):
    path = _write_history(tmp_path, [_line(T0 - timedelta(days=100), 1.0)])
    history = History(path, retention_days=35)
    assert len(history.all_samples()) == 1
    cfg = load_config(tmp_path / "none.toml")
    cfg.history.retention_days = 120.0
    cli._apply_history_settings(history, cfg)
    assert history.retention_days == 120.0
    history.record([_win(used=10.0)], now=T0)
    assert [s.used_percent for s in history.all_samples()] == [1.0, 10.0]
