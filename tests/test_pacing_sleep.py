"""Tests for pacing.sleep: 睡眠帯を除いた「起きている時間」でのペース判定。

時刻はすべて tz=UTC で compute_pace を呼ぶので「ローカル時刻 = UTC」となり、
睡眠帯 (start, end) も UTC の壁時計として確定して試せる。
"""

from __future__ import annotations

import logging
import os
import time as time_mod
import tomllib
from datetime import datetime, time, timedelta, timezone

import pytest

from quotacanvas.config import (
    ConfigError, Sleep, config_from_dict, config_to_dict, format_toml,
    load_config, sleep_for,
)
from quotacanvas.history import History
from quotacanvas.models import PaceStatus, ProviderUsage, Sample, Window
from quotacanvas.pacing import compute_pace
from quotacanvas.recommend import recommend

UTC = timezone.utc
# 例のケース: Grok の週間。リセット 04:00、睡眠 00:00-08:00、now 21:00 (前夜)。
# 窓の開始は 10-19 04:00、now 10-25 21:00 までの壁時計経過は 6日17時間 (161h)、
# この間の睡眠は 10-19 の 04:00-08:00 (4h) と 10-20..25 の 8h×6 (48h) の 52h。
# 起きている経過は 109h。窓全体の起きている長さは 168h - 56h = 112h。
# リセット 10-26 04:00 までの残りは壁時計 7h、起きているのは 21:00-00:00 の 3h。
RESET = datetime(2026, 10, 26, 4, 0, 0, tzinfo=UTC)
START = RESET - timedelta(days=7)
NOW = datetime(2026, 10, 25, 21, 0, 0, tzinfo=UTC)
SLEEP = (time(0, 0), time(8, 0))


@pytest.fixture
def utc_local_tz():
    """システムのローカルタイムゾーンを UTC にする。

    build_cards / recommend は tz を指定せず compute_pace を呼ぶので、
    ローカル時刻がテストの時刻 (UTC) と一致するようにする。"""
    old = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    time_mod.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time_mod.tzset()


def grok_weekly(used: float, resets: datetime = RESET) -> Window:
    return Window("grok", "weekly", "週間", used, resets, timedelta(days=7))


def samp(at: datetime, used: float, resets: datetime = RESET) -> Sample:
    return Sample("grok:weekly", at, used, resets)


# --- 例のケース: tight -------------------------------------------------------


def test_example_case_spare_when_rate_fits_waking_hours():
    # used 91%: 起きている経過 109h で rate = 91*24/109 = 20.04/日。
    # 残りの起きている 3h で +2.5% -> 予測 93.5% -> 余裕あり (spare)。
    pace = compute_pace(grok_weekly(91.0), [], NOW, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.SPARE
    assert pace.elapsed_fraction == pytest.approx(109 / 112)
    assert pace.rate_per_day == pytest.approx(91 * 24 / 109)
    assert pace.projected_end_percent == pytest.approx(91 * 112 / 109)
    assert pace.exhausts_at is None
    assert pace.sustainable_per_day == pytest.approx(9.0 / (3 / 24))  # 72/日
    # 100% に届くのは起きている時間で 10.8h 先 = 睡眠を飛ばして 10-26 15:47 で、
    # リセット (04:00) を過ぎるので exhausts_at は付かない


def test_sleep_changes_projection_from_wall_clock():
    # 同じ used でも sleep が無いと壁時計の残り 7h で割る: 予測は 95.0%。
    # sleep があると「起きている残り 3h」だけなので予測が下がる (93.5%)。
    pace = compute_pace(grok_weekly(91.0), [], NOW, tz=UTC)
    assert pace.projected_end_percent == pytest.approx(91 * 168 / 161)
    slept = compute_pace(grok_weekly(91.0), [], NOW, tz=UTC, sleep=SLEEP)
    assert slept.projected_end_percent == pytest.approx(91 * 112 / 109)
    assert slept.projected_end_percent < pace.projected_end_percent
    # リセット 04:00 を含む最後の 7h は 4/7 が睡眠なので、起きている時間ベースの
    # 予測は壁時計より下になる。壁時計 on_track -> 起きている時間 tight の反転は
    # 残りに睡眠があまり含まれないケース (test_wall_on_track_turns_tight) で試す。


def test_wall_on_track_turns_tight():
    # リセットが 0 時 (= 実質の締め切りどおり) の週間、now 21:00 の前夜。
    # 残り 27h のうち睡眠は 8h (30%) で、経過 141h の睡眠 48h (34%) より少ない。
    # used 81.7%: 壁時計では on_track、起きている時間では tight。
    reset = datetime(2026, 10, 27, 0, 0, 0, tzinfo=UTC)
    win = Window("claude", "weekly", "週間", 81.7, reset, timedelta(days=7))
    wall = compute_pace(win, [], NOW, tz=UTC)
    assert wall.status is PaceStatus.ON_TRACK
    assert wall.projected_end_percent == pytest.approx(81.7 * 168 / 141)
    slept = compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP)
    assert slept.status is PaceStatus.TIGHT
    assert slept.projected_end_percent == pytest.approx(81.7 * 112 / 93)


# --- over: 0 時より前に尽きる -------------------------------------------------


def test_over_exhausts_before_midnight():
    # used 98%: rate 21.6/日 -> 残り 2% は起きている 2.22h で尽きる (23:13)。
    pace = compute_pace(grok_weekly(98.0), [], NOW, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.OVER
    assert pace.exhausts_at is not None
    expected = NOW + timedelta(days=2 * 109 / (98 * 24))
    assert abs((pace.exhausts_at - expected).total_seconds()) < 1
    midnight = datetime(2026, 10, 26, 0, 0, 0, tzinfo=UTC)
    assert pace.exhausts_at < midnight  # 0 時より前
    assert pace.exhausts_at < RESET


# --- exhausts_at は睡眠帯を飛ばす ---------------------------------------------


def test_exhausts_at_skips_sleep_band():
    # 週間のリセットが 10-26 13:00、now 21:00 (前夜)、used 1040/11%。
    # rate = 240/11 = 21.8/日 -> 残りは起きている 6h で尽きる。
    # 21:00 + 3h (0 時まで) + 睡眠 8h を飛ばし + 3h = 10-26 11:00 (リセット前)。
    # 壁時計なら 21:00 + 6h = 10-26 03:00 になる。
    reset = datetime(2026, 10, 26, 13, 0, 0, tzinfo=UTC)
    pace = compute_pace(grok_weekly(1040 / 11, reset), [], NOW, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.OVER
    assert pace.exhausts_at is not None
    expected = datetime(2026, 10, 26, 11, 0, 0, tzinfo=UTC)
    assert abs((pace.exhausts_at - expected).total_seconds()) < 1


def test_cautious_exhausts_at_skips_sleep_band():
    # 整数使用率の cautious (used+1%) も睡眠帯を飛ばす。リセット 10-26 13:00、
    # now 21:00、used 92% (整数): 起きている経過は 104h (壁 152h - 睡眠 48h)。
    # 本体の rate = 92*24/104 だと予測 99.08% でリセット前に尽きないが、
    # used+1 の cautious rate = 93*24/104 だと起きている 728/93h で尽きる:
    # 21:00 + 3h (0 時まで) + 睡眠 8h を飛ばし + 449/93h = 翌朝 08:00 起点の
    # 10-26 12:49:40 (リセット 13:00 の直前)。壁時計で進めると 04:49 (睡眠中)。
    reset = datetime(2026, 10, 26, 13, 0, 0, tzinfo=UTC)
    pace = compute_pace(grok_weekly(92.0, reset), [], NOW, tz=UTC, sleep=SLEEP)
    assert pace.exhausts_at is None  # 本体の rate では尽きない
    assert pace.status is not PaceStatus.OVER
    assert pace.cautious_exhausts_at is not None
    expected = datetime(2026, 10, 26, 8, 0, 0, tzinfo=UTC) + timedelta(hours=449 / 93)
    assert abs((pace.cautious_exhausts_at - expected).total_seconds()) < 1
    # 翌朝以降 (睡眠帯 00:00-08:00 の中や前の夜に落ちない)
    assert pace.cautious_exhausts_at > datetime(2026, 10, 26, 8, 0, 0, tzinfo=UTC)


# --- 睡眠中にリセットを迎える --------------------------------------------------


def test_reset_during_sleep_projects_used():
    # now が 01:00 (睡眠中)、リセットは 04:00 (まだ睡眠中): 起きている残り 0。
    # projected = used、exhausts_at なし、sustainable も 0 除算を避けて None。
    now = datetime(2026, 10, 26, 1, 0, 0, tzinfo=UTC)
    pace = compute_pace(grok_weekly(40.0), [], now, tz=UTC, sleep=SLEEP)
    assert pace.projected_end_percent == pytest.approx(40.0)
    assert pace.exhausts_at is None
    assert pace.sustainable_per_day is None
    assert pace.status is PaceStatus.SPARE
    assert pace.rate_per_day == pytest.approx(40 * 24 / 112)  # 起きている経過 112h


# --- sleep=None は従来どおり ---------------------------------------------------


def test_sleep_none_keeps_wall_clock_values():
    pace = compute_pace(grok_weekly(40.0), [], NOW, tz=UTC, sleep=None)
    # 従来の計算: 経過 161h、残り 7h
    assert pace.elapsed_fraction == pytest.approx(161 / 168)
    assert pace.rate_per_day == pytest.approx(40 * 24 / 161)
    assert pace.projected_end_percent == pytest.approx(40 + (40 * 24 / 161) * (7 / 24))
    assert pace.exhausts_at is None
    assert pace.sustainable_per_day == pytest.approx(60 / (7 / 24))
    assert pace.status is PaceStatus.SPARE


def test_fresh_threshold_compares_active_times():
    # 窓が今朝 04:00 に始まり now 09:10: 壁時計の経過は 5h10m で FRESH 閾値
    # (0.03*168h = 5.04h) を超えるが、起きている経過は 1h10m (04:00-08:00 が睡眠)
    # なので FRESH のまま。sleep が無いと FRESH を抜ける。
    reset = datetime(2026, 11, 2, 4, 0, 0, tzinfo=UTC)
    start = reset - timedelta(days=7)
    now = start + timedelta(hours=5, minutes=10)
    slept = compute_pace(grok_weekly(2.0, reset), [], now, tz=UTC, sleep=SLEEP)
    assert slept.status is PaceStatus.FRESH
    assert slept.elapsed_fraction == pytest.approx((7 / 6) / 112)  # 起きている 1h10m / 112h
    wall = compute_pace(grok_weekly(2.0, reset), [], now, tz=UTC)
    assert wall.status is not PaceStatus.FRESH


def test_crossing_midnight_sleep_band():
    # start > end (22:00-06:00) の日付またぎ帯。now 21:00、リセットは翌 13:00。
    # used 1040/11%: rate 21.8/日 -> 残りは起きている 6h で尽きる。
    # 21:00-22:00 の 1h + 帯 (22:00-06:00) を飛ばして 06:00 から 5h -> 10-26 11:00。
    # 壁時計なら 21:00 + 6h = 10-26 03:00 (まだ睡眠中) になる。
    sleep = (time(22, 0), time(6, 0))
    reset = datetime(2026, 10, 26, 13, 0, 0, tzinfo=UTC)
    pace = compute_pace(grok_weekly(1040 / 11, reset), [], NOW, tz=UTC, sleep=sleep)
    assert pace.elapsed_fraction == pytest.approx(104 / 112)  # 壁時計 152h - 睡眠 48h
    assert pace.rate_per_day == pytest.approx((1040 / 11) * 24 / 104)
    assert pace.status is PaceStatus.OVER
    assert pace.exhausts_at is not None
    expected = datetime(2026, 10, 26, 11, 0, 0, tzinfo=UTC)
    assert abs((pace.exhausts_at - expected).total_seconds()) < 1


# --- config のパース -----------------------------------------------------------


def test_load_sleep_crossing_midnight_and_skip(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[pacing.sleep]\nstart = "23:30"\nend = "06:00"\nskip = ["glm", "grok"]\n',
        encoding="utf-8",
    )
    sleep = load_config(p).pacing.sleep
    assert sleep == Sleep(time(23, 30), time(6, 0), ["glm", "grok"])
    # sleep_for: skip に入れた provider は None、他は (start, end)
    assert sleep_for(sleep, "glm") is None
    assert sleep_for(sleep, "claude") == (time(23, 30), time(6, 0))


def test_sleep_defaults_to_off(tmp_path):
    cfg = load_config(tmp_path / "none.toml")
    assert cfg.pacing.sleep is None
    assert sleep_for(None, "claude") is None
    assert sleep_for(cfg.pacing.sleep, "grok") is None
    assert config_to_dict(cfg)["pacing"] == {"early_tolerance": 10.0, "end_tolerance": 2.0}


def test_load_sleep_same_day_band(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[pacing.sleep]\nstart = "01:00"\nend = "07:00"\n', encoding="utf-8")
    assert load_config(p).pacing.sleep == Sleep(time(1, 0), time(7, 0), [])


def test_sleep_start_equals_end_raises(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[pacing.sleep]\nstart = "01:00"\nend = "01:00"\n', encoding="utf-8")
    with pytest.raises(ConfigError) as ei:
        load_config(p)
    assert "pacing.sleep" in str(ei.value)
    with pytest.raises(ConfigError):
        config_from_dict({"pacing": {"sleep": {"start": "01:00", "end": "01:00"}}})


def test_sleep_unknown_key_is_ignored_with_warning(tmp_path, caplog):
    p = tmp_path / "config.toml"
    p.write_text('[pacing.sleep]\nstart = "00:00"\nend = "08:00"\nnapp = true\n',
                 encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="quotacanvas"):
        sleep = load_config(p).pacing.sleep
    assert sleep == Sleep(time(0, 0), time(8, 0), [])
    assert any("pacing.sleep.napp" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    "text",
    [
        '[pacing.sleep]\nstart = "25:00"\nend = "08:00"',   # 不正な時刻
        '[pacing.sleep]\nstart = "00:00"\nend = "08:00"\nskip = "glm"',  # 配列でない
        '[pacing.sleep]\nstart = "00:00"\nend = "08:00"\nskip = [1]',
        '[pacing.sleep]\nstart = "00:00"\nend = "08:00"\nskip = ["chatgpt"]',  # 未知の provider
        '[pacing.sleep]\nstart = "00:00"\nend = "08:00"\nskip = [""]',
        '[pacing]\nsleep = 3',  # テーブルでない
    ],
)
def test_sleep_invalid_values_raise(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text + "\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)


def test_sleep_roundtrips_through_toml_and_dict(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text(
        '[pacing]\ntight = 85\n[pacing.sleep]\nstart = "00:00"\nend = "08:00"\n'
        'skip = ["glm"]\n',
        encoding="utf-8",
    )
    cfg = load_config(p)
    parsed = tomllib.loads(format_toml(cfg))  # format_toml は load_config で読み戻せる
    assert parsed["pacing"]["sleep"] == {"start": "00:00", "end": "08:00",
                                         "skip": ["glm"], "advice": "reset"}
    d = config_to_dict(cfg)
    assert d["pacing"]["sleep"] == {"start": "00:00", "end": "08:00",
                                    "skip": ["glm"], "advice": "reset"}
    assert config_to_dict(config_from_dict(d)) == d  # dict → Config → dict で不変


def test_format_toml_without_sleep_keeps_commented_example(tmp_path):
    text = format_toml(load_config(tmp_path / "none.toml"))
    assert "\n[pacing.sleep]" not in text  # 実テーブルは無い
    assert "# [pacing.sleep]" in text
    parsed = tomllib.loads(text)
    assert "sleep" not in parsed["pacing"]


# --- rate の分母ガード ---------------------------------------------------------


def test_burst_rate_needs_at_least_one_active_hour():
    # 基準 23:50・now 02:00 (睡眠 00:00-08:00): 壁計算の span は 2h10m だが
    # 起きているのは 23:50-00:00 の 10 分だけ。分母が縮んで rate が爆発する
    # ので burst は None。sleep が無いと壁時計 2h10m で計算される。
    now = datetime(2026, 10, 26, 2, 0, 0, tzinfo=UTC)
    base = samp(now - timedelta(hours=2, minutes=10), 37.0)
    slept = compute_pace(grok_weekly(40.0), [base], now, tz=UTC, sleep=SLEEP)
    assert slept.burst_rate_per_day is None
    assert slept.burst_exhausts_at is None
    wall = compute_pace(grok_weekly(40.0), [base], now, tz=UTC)
    assert wall.burst_rate_per_day == pytest.approx(3 * 144 / 13)  # 3% / 2h10m


def test_recent_rate_skipped_when_active_span_is_short():
    # 基準 01:00・now 17:00: 壁計算の span は 16h (lookback 24h の半分以上)だが
    # 起きているのは 9h (01:00-08:00 が睡眠) で半分未満 -> recent rate なし。
    # rate は窓全体の平均 (起きている 105h で割ったもの) だけになる。
    now = datetime(2026, 10, 25, 17, 0, 0, tzinfo=UTC)
    base = samp(now - timedelta(hours=16), 10.0)
    slept = compute_pace(grok_weekly(40.0), [base], now, tz=UTC, sleep=SLEEP)
    assert slept.rate_per_day == pytest.approx(40 * 24 / 105)
    wall = compute_pace(grok_weekly(40.0), [base], now, tz=UTC)
    assert wall.rate_per_day == pytest.approx(0.5 * (40 * 24 / 157) + 0.5 * (30 * 24 / 16))


def test_recent_rate_lookback_clamped_by_wall_elapsed():
    # 窓が今朝 04:00 に始まり now 21:00 (壁計算の経過 17h、起きている 13h)。
    # lookback は起きている経過ではなく壁時計の 17h で clamp するので、
    # カットオフは 04:00: 05:00 のサンプルは「now より前だがカットオフ後」
    # になり基準に選ばれる (古い実装では 07:00 のサンプルが基準だった)。
    now = datetime(2026, 10, 25, 21, 0, 0, tzinfo=UTC)
    reset = datetime(2026, 11, 1, 4, 0, 0, tzinfo=UTC)
    # used はペース線補正の効かない帯 (ideal < used <= ideal + tolerance/2) に
    # 取る。ideal = 13/112*100 ≈ 11.6 で used = 14 はその中: 補正が掛かると
    # rate が窓全体の平均に丸められて基準点の違いが見えなくなるため
    # (以前の 40 ではペース線超過で rate_win に置き換わってしまう)。
    win = Window("claude", "weekly", "週間", 14.0, reset, timedelta(days=7))
    samples = [
        Sample("claude:weekly", datetime(2026, 10, 25, 5, 0, tzinfo=UTC), 5.0, reset),
        Sample("claude:weekly", datetime(2026, 10, 25, 7, 0, tzinfo=UTC), 10.0, reset),
    ]
    pace = compute_pace(win, samples, now, tz=UTC, sleep=SLEEP)
    # rate = 0.5 * rate_win(14*24/13) + 0.5 * recent(9*24/13): 基準は 05:00
    assert pace.rate_per_day == pytest.approx(23 * 12 / 13)


# --- daily_used は sleep があっても窓開始から 24 時間区切り (壁時計) ------------


def test_daily_used_with_sleep_keeps_wall_clock_day_chunks():
    # sleep があっても daily_used は窓開始 (04:00) から 24 時間ずつの区切り。
    # 暦日 0 時区切りでも起きている時間区切りでもない。日替わり位置を固定する
    # ために、10-21 04:00 (24%) から 32 時間後の 10-22 12:00 (48%) へ飛ぶ履歴を置く。
    # 間は線形補間なので、04:00 区切りの 10-21 04:00-10-22 04:00 の日は
    # 32 時間の増分 24% のうち 24 時間分 = 18%。
    samples = [
        samp(datetime(2026, 10, 20, 4, 0, tzinfo=UTC), 12.0),
        samp(datetime(2026, 10, 21, 4, 0, tzinfo=UTC), 24.0),
        samp(datetime(2026, 10, 22, 12, 0, tzinfo=UTC), 48.0),
        samp(datetime(2026, 10, 23, 4, 0, tzinfo=UTC), 54.0),
        samp(datetime(2026, 10, 24, 4, 0, tzinfo=UTC), 60.0),
        samp(datetime(2026, 10, 25, 4, 0, tzinfo=UTC), 66.0),
    ]
    pace = compute_pace(grok_weekly(71.0), samples, NOW, tz=UTC, sleep=SLEEP)
    # 窓開始 10-19 04:00 から 7 区画 (経過 161h = 6日+17h なので最後は 17h 分)。
    # 履歴が 10-20 04:00 (初日の終わり) からあるので全日が埋まる。
    assert pace.daily_used == [12.0, 12.0, 18.0, 12.0, 6.0, 6.0, 5.0]
    assert len(pace.daily_used) == 7


# --- config: start / end は必須 -------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "[pacing.sleep]",                                   # 空テーブル
        '[pacing.sleep]\nskip = ["glm"]',                   # skip だけ
        '[pacing.sleep]\nend = "08:00"',                    # start がない
        '[pacing.sleep]\nstart = "00:00"',                  # end がない
    ],
)
def test_sleep_requires_both_start_and_end(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text + "\n", encoding="utf-8")
    with pytest.raises(ConfigError) as ei:
        load_config(p)
    assert "pacing.sleep.start" in str(ei.value) \
        or "pacing.sleep.end" in str(ei.value)


def test_sleep_requires_both_keys_via_set_json():
    with pytest.raises(ConfigError):
        config_from_dict({"pacing": {"sleep": {"start": "00:00"}}})
    with pytest.raises(ConfigError):
        config_from_dict({"pacing": {"sleep": {"end": "08:00", "skip": []}}})
    with pytest.raises(ConfigError):
        config_from_dict({"pacing": {"sleep": {}}})


# --- render: 経過表示は壁時計 ---------------------------------------------------


def test_render_elapsed_line_uses_wall_clock():
    from quotacanvas import render as render_mod
    from quotacanvas.i18n import t

    pace = compute_pace(grok_weekly(91.0), [], NOW, tz=UTC, sleep=SLEEP)
    assert pace.elapsed_fraction == pytest.approx(109 / 112)  # 起きている時間ベース
    # 表示は壁時計の経過 (161h)。「1時間経過」表示が縮まないことを確認する。
    assert render_mod._elapsed_line(pace, NOW) == t(
        "render.elapsed.of",
        e=render_mod._fmt_span(NOW - START),
        total=render_mod._fmt_span(timedelta(days=7)),
    )
    # リセット不明の従来どおり: 経過 0 の表示のまま
    unknown = compute_pace(
        Window("grok", "weekly", "週間", 40.0, None, timedelta(days=7)), [], NOW, tz=UTC)
    assert render_mod._elapsed_line(unknown, NOW) == t(
        "render.elapsed.of",
        e=render_mod._fmt_span(timedelta(0)),
        total=render_mod._fmt_span(timedelta(days=7)),
    )


# --- 配線: build_cards / recommend ---------------------------------------------


def test_build_cards_applies_sleep_except_skipped_provider(tmp_path, utc_local_tz):
    from quotacanvas import cli

    midnight = datetime(2026, 10, 27, 0, 0, 0, tzinfo=UTC)
    claude = Window("claude", "weekly", "週間", 81.7, midnight, timedelta(days=7))
    glm = Window("glm", "weekly", "週間", 81.7, midnight, timedelta(days=7))
    usages = [
        ProviderUsage("claude", "Claude Max", [claude], None, NOW),
        ProviderUsage("glm", "GLM", [glm], None, NOW),
    ]
    history = History(tmp_path / "history.jsonl")
    sleep = Sleep(time(0, 0), time(8, 0), ["glm"])
    cards = cli.build_cards(usages, history, NOW, sleep=sleep)
    by_provider = {u.provider: pace for u, pace in cards}
    assert by_provider["claude"].status is PaceStatus.TIGHT      # 睡眠を適用
    assert by_provider["glm"].status is PaceStatus.ON_TRACK      # skip で壁時計


def test_recommend_applies_sleep(tmp_path, utc_local_tz):
    # リセット 0 時 (= 実質の締め切り) の週間 used 83.5%: 壁時計では 0 時の
    # 43 分前に尽きるだけなので tight で使えるが、睡眠を適用すると over になる。
    midnight = datetime(2026, 10, 27, 0, 0, 0, tzinfo=UTC)
    win = Window("claude", "weekly", "週間", 83.5, midnight, timedelta(days=7))
    usages = [ProviderUsage("claude", "Claude Max", [win], None, NOW)]
    history = History(tmp_path / "history.jsonl")
    rec = recommend(usages, history, NOW)  # sleep なし: 従来どおり使える
    assert rec is not None and rec.ranking[0]["usable"] is True
    # 睡眠あり: 0 時 (睡眠中) より前に尽きる (over) ので使えない
    rec = recommend(usages, history, NOW, sleep=Sleep(time(0, 0), time(8, 0), []))
    assert rec is None
    # skip に入れていると壁時計の判定に戻るので使える
    rec = recommend(usages, history, NOW, sleep=Sleep(time(0, 0), time(8, 0), ["claude"]))
    assert rec is not None and rec.provider == "claude"


# --- advice = "bedtime": Pace.bedtime_at の計算 ---------------------------------


def test_bedtime_at_is_next_sleep_start_before_reset():
    # 例のケース: now 21:00、次に寝る 00:00 がリセット (04:00) より先 → 締切は 00:00
    win = grok_weekly(77.0)
    pace = compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP, bedtime=True)
    assert pace.bedtime_at == datetime(2026, 10, 26, 0, 0, 0, tzinfo=UTC)
    # 判定そのものは変わらない (bedtime_at は表示側の締切差し替え用)
    plain = compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP)
    assert pace.status is plain.status
    assert pace.projected_end_percent == plain.projected_end_percent


def test_bedtime_at_none_without_flag_or_sleep():
    win = grok_weekly(77.0)
    # advice = "reset" (旗なし) と sleep なしでは従来どおり None
    assert compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP).bedtime_at is None
    assert compute_pace(win, [], NOW, tz=UTC, bedtime=True).bedtime_at is None


def test_bedtime_at_none_when_currently_sleeping():
    # 寝ている最中 (01:00): 締切 (01:00) までの起きている時間が 0 なので
    # 従来どおりリセット基準の表示にする (None)
    pace = compute_pace(grok_weekly(40.0), [], datetime(2026, 10, 26, 1, 0, tzinfo=UTC),
                        tz=UTC, sleep=SLEEP, bedtime=True)
    assert pace.bedtime_at is None


def test_bedtime_at_none_when_reset_is_after_waking():
    # 週間枠のリセットが数日先 (起きている時間): 今夜寝ても起きた後にまだ
    # 使えるので、締切はリセットのまま (「寝るまで」を出さない)
    resets = datetime(2026, 10, 29, 13, 0, 0, tzinfo=UTC)
    win = Window("claude", "weekly", "週間", 39.0, resets, timedelta(days=7))
    pace = compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP, bedtime=True)
    assert pace.bedtime_at is None
    # 起きた直後 (09:00) のリセットも同じ
    resets = datetime(2026, 10, 26, 9, 0, 0, tzinfo=UTC)
    win = Window("grok", "weekly", "週間", 77.0, resets, timedelta(days=7))
    pace = compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP, bedtime=True)
    assert pace.bedtime_at is None


def test_bedtime_at_none_when_reset_comes_first():
    # 次に寝る 00:00 よりリセット (22:00) が先 → 締切はリセットのまま
    resets = datetime(2026, 10, 25, 22, 0, 0, tzinfo=UTC)
    win = Window("grok", "5h", "5時間", 10.0, resets, timedelta(hours=5))
    pace = compute_pace(win, [], NOW, tz=UTC, sleep=SLEEP, bedtime=True)
    assert pace.bedtime_at is None


# --- advice = "bedtime": advice_text の表示 -------------------------------------

_BEDTIME = datetime(2026, 10, 26, 0, 0, 0, tzinfo=UTC)


def _bedtime_pace(bedtime: bool, used: float = 77.0):
    from quotacanvas.render import advice_text  # noqa: F401 (呼び出し側で使う)
    return compute_pace(grok_weekly(used), [], NOW, tz=UTC, sleep=SLEEP,
                        bedtime=bedtime)


def test_advice_text_bedtime_display():
    from quotacanvas.render import advice_text
    pace = _bedtime_pace(True)
    assert pace.status is PaceStatus.SPARE
    # 大きいカード: 「リセットまで7時間」が「寝るまで3時間」に変わる
    assert advice_text(pace, now=NOW) == "このままだと約21%余る · 寝るまで3時間、残り23%は自由に使える"
    # 小さいカードも同じく
    assert advice_text(pace, compact=True, now=NOW) == "このままだと約21%余る · 寝るまで3時間"


def test_advice_text_reset_display_without_bedtime():
    from quotacanvas.render import advice_text
    pace = _bedtime_pace(False)  # advice = "reset" (既定)
    assert advice_text(pace, now=NOW) == "このままだと約21%余る · リセットまで7時間、残り23%は自由に使える"
    assert advice_text(pace, compact=True, now=NOW) == "このままだと約21%余る · リセットまで7時間"


def test_advice_text_exhausted_keeps_reset_wording():
    # EXHAUSTED の「リセットまで」は advice = "bedtime" でも変えない
    from quotacanvas.render import advice_text
    pace = _bedtime_pace(True, used=100.0)
    assert pace.status is PaceStatus.EXHAUSTED
    assert pace.bedtime_at == _BEDTIME
    text = advice_text(pace, now=NOW)
    assert text == "上限到達 · リセットまで あと 7時間"
    assert "寝るまで" not in text


# --- 週間の序盤: 睡眠ありでも 1/7 未満は SPARE にしない -----------------------


def test_weekly_early_spare_suppressed_with_sleep():
    """睡眠帯 (00:00, 08:00) の週間枠、リセットから起きている 6h (6h / 112h)
    ・used 3% は ON_TRACK に留め、余り・許容幅を省略して「余る」を出さない。"""
    from quotacanvas.render import advice_text

    reset = datetime(2026, 10, 27, 8, 0, 0, tzinfo=UTC)  # 起床時刻 (08:00) にリセット
    start = reset - timedelta(days=7)
    win = grok_weekly(3.0, reset)
    now = start + timedelta(hours=6)                     # 起きている 6h (< 1/7)
    pace = compute_pace(win, [], now, tz=UTC, sleep=SLEEP)
    assert pace.elapsed_fraction == pytest.approx(6 / 112)
    assert pace.status is PaceStatus.ON_TRACK
    assert pace.projected_leftover is None
    assert pace.leftover_tolerance is None
    text = advice_text(pace, now=now)
    assert "余る" not in text
    assert "1日14%ペースで最後まで使える" in text
    compact = advice_text(pace, compact=True, now=now)
    assert "余る" not in compact
    assert "1日 約14%まで" in compact

    # 起きている 16h (ちょうど 1/7 = 16h / 112h) からは SPARE に切り替わる
    edge = compute_pace(win, [], start + timedelta(hours=16), tz=UTC, sleep=SLEEP)
    assert edge.elapsed_fraction == pytest.approx(16 / 112)
    assert edge.status is PaceStatus.SPARE
    assert edge.projected_leftover is not None
    assert edge.leftover_tolerance is not None


# --- 1日あたりの許容量の表示 (暦の 1 日あたり) ---------------------------------

_ALLOW_NOW = datetime(2026, 10, 26, 14, 4, 0, tzinfo=UTC)
_ALLOW_RESET = datetime(2026, 10, 29, 22, 0, 0, tzinfo=UTC)   # 3日と7時間56分先


def _allowance_pace(sleep):
    """used 43% の Claude 週間。リセットまでの壁時計は 3.3306 日、睡眠
    00:00-08:00 が 3 夜ぶん (24h) あるので起きている時間は 2.3306 日。"""
    win = Window("claude", "weekly", "週間", 43.0, _ALLOW_RESET,
                timedelta(days=7))
    return compute_pace(win, [], _ALLOW_NOW, tz=UTC, sleep=sleep)


def test_daily_allowance_display_uses_calendar_days_with_sleep():
    """[pacing.sleep] 設定時の「1日あたり」の許容量は暦の 1 日あたり。

    起きている時間基準の sustainable_per_day は 57% / 2.33日 = 24.6%/日
    (従来の表示「1日24%」) だが、睡眠中に使わない分は起きている時間に振られる
    ので、1日の許容量としては 57% / 3.33日 = 17.1%/日 が正しい。"""
    from quotacanvas.render import advice_text
    pace = _allowance_pace(SLEEP)
    assert pace.status is PaceStatus.SPARE
    # sustainable は起きている時間基準のまま (adjust の比較に使う。変わらない)
    assert pace.sustainable_per_day == pytest.approx(57.0 / ((55 + 56 / 60) / 24))
    assert pace.allowance_per_day == pytest.approx(57.0 / (3 + (7 + 56 / 60) / 24))
    assert "1日 約17%まで" in advice_text(pace, compact=True, now=_ALLOW_NOW)
    assert "1日 約17%まで使える" in advice_text(pace, now=_ALLOW_NOW)


def test_daily_allowance_display_without_sleep_keeps_sustainable():
    """sleep 未設定なら壁時計 == 起きている時間なので、表示は従来どおり
    sustainable_per_day と同じ値 (上と同じ窓で 17%/日)。"""
    from quotacanvas.render import advice_text
    pace = _allowance_pace(None)
    assert pace.status is PaceStatus.SPARE
    assert pace.allowance_per_day == pytest.approx(pace.sustainable_per_day)
    assert pace.allowance_per_day == pytest.approx(57.0 / (3 + (7 + 56 / 60) / 24))
    assert "1日 約17%まで" in advice_text(pace, compact=True, now=_ALLOW_NOW)
    assert "1日 約17%まで使える" in advice_text(pace, now=_ALLOW_NOW)


# --- advice の設定読み込み -------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        'advice = "night"',    # ありがちな間違い
        'advice = "auto"',
        'advice = ""',
        'advice = "BEDTIME"',  # 大文字は別の値
        'advice = 3',          # 文字列でない
    ],
)
def test_sleep_advice_invalid_raises(tmp_path, line):
    p = tmp_path / "config.toml"
    p.write_text('[pacing.sleep]\nstart = "00:00"\nend = "08:00"\n' + line + "\n",
                 encoding="utf-8")
    with pytest.raises(ConfigError) as ei:
        load_config(p)
    assert "pacing.sleep.advice" in str(ei.value)


def test_sleep_advice_invalid_via_set_json():
    with pytest.raises(ConfigError):
        config_from_dict({"pacing": {"sleep": {"start": "00:00", "end": "08:00",
                                               "advice": "night"}}})


def test_sleep_advice_bedtime_loads_and_roundtrips(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[pacing.sleep]\nstart = "00:00"\nend = "08:00"\nadvice = "bedtime"\n',
                 encoding="utf-8")
    cfg = load_config(p)
    assert cfg.pacing.sleep.advice == "bedtime"
    parsed = tomllib.loads(format_toml(cfg))  # format_toml は load_config で読み戻せる
    assert parsed["pacing"]["sleep"]["advice"] == "bedtime"
    d = config_to_dict(cfg)
    assert d["pacing"]["sleep"] == {"start": "00:00", "end": "08:00", "skip": [],
                                    "advice": "bedtime"}
    assert config_to_dict(config_from_dict(d)) == d


def test_sleep_advice_default_is_reset(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[pacing.sleep]\nstart = "00:00"\nend = "08:00"\n', encoding="utf-8")
    cfg = load_config(p)
    assert cfg.pacing.sleep.advice == "reset"
    assert tomllib.loads(format_toml(cfg))["pacing"]["sleep"]["advice"] == "reset"
    assert config_to_dict(cfg)["pacing"]["sleep"]["advice"] == "reset"


# --- 配線: build_cards が bedtime_at を載せる ------------------------------------


def test_build_cards_carries_bedtime_at(tmp_path, utc_local_tz):
    from quotacanvas import cli

    four_am = datetime(2026, 10, 26, 4, 0, 0, tzinfo=UTC)  # 睡眠中にリセット
    claude = Window("claude", "weekly", "週間", 77.0, four_am, timedelta(days=7))
    glm = Window("glm", "weekly", "週間", 77.0, four_am, timedelta(days=7))
    usages = [
        ProviderUsage("claude", "Claude Max", [claude], None, NOW),
        ProviderUsage("glm", "GLM", [glm], None, NOW),
    ]
    history = History(tmp_path / "history.jsonl")
    sleep = Sleep(time(0, 0), time(8, 0), ["glm"], advice="bedtime")
    cards = cli.build_cards(usages, history, NOW, sleep=sleep)
    by_provider = {u.provider: pace for u, pace in cards}
    assert by_provider["claude"].bedtime_at == _BEDTIME
    assert by_provider["glm"].bedtime_at is None  # skip で従来どおり
    # advice = "reset" (既定) では載らない
    cards = cli.build_cards(usages, history, NOW,
                            sleep=Sleep(time(0, 0), time(8, 0), [], advice="reset"))
    by_provider = {u.provider: pace for u, pace in cards}
    assert by_provider["claude"].bedtime_at is None


def test_sleep_across_dst_fall_back_measures_real_time():
    from zoneinfo import ZoneInfo
    from quotacanvas.pacing import _active_span, _advance_active
    zone = ZoneInfo("America/New_York")
    start = datetime(2026, 10, 31, 8, tzinfo=zone)
    end = datetime(2026, 11, 2, 10, tzinfo=zone)
    sleep = (time(0), time(8))
    assert _active_span(start, end, sleep, zone) == timedelta(hours=34)
    reached = _advance_active(start, 34 / 24, sleep, zone)
    assert reached.astimezone(UTC) == end.astimezone(UTC)


def test_system_timezone_uses_dst_rules(monkeypatch):
    from quotacanvas.pacing import _active_span
    monkeypatch.setenv("TZ", "America/New_York")
    start = datetime(2026, 10, 31, 12, tzinfo=UTC)
    end = datetime(2026, 11, 2, 15, tzinfo=UTC)
    assert _active_span(start, end, (time(0), time(8)), None) == timedelta(hours=34)


def test_sleep_across_dst_spring_forward():
    from zoneinfo import ZoneInfo
    from quotacanvas.pacing import _active_span, _advance_active
    zone = ZoneInfo("America/New_York")
    start = datetime(2026, 3, 7, 8, tzinfo=zone)
    end = datetime(2026, 3, 9, 10, tzinfo=zone)
    sleep = (time(0), time(8))
    assert _active_span(start, end, sleep, zone) == timedelta(hours=34)
    assert _advance_active(start, 34 / 24, sleep, zone).astimezone(UTC) == end.astimezone(UTC)


# --- 睡眠帯中に開始し起きている経過が 0 になるケース --------------------------


def test_long_window_started_in_sleep_with_used_falls_back_to_wall_clock():
    # 30日窓が睡眠帯 (00:00-08:00) の 00:00 に始まり、now 02:00。
    # 起きている経過は 0 だが used 6% と消費が進んでいるので、壁時計で
    # 計算し直して OVER にする (睡眠帯のままだと ON_TRACK に誤判定される)。
    start = datetime(2026, 10, 1, 0, 0, 0, tzinfo=UTC)
    resets = start + timedelta(days=30)
    now = start + timedelta(hours=2)
    win = Window("demo", "30d", "30日", 6.0, resets, timedelta(days=30))
    pace = compute_pace(win, [], now, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.OVER
    assert pace.elapsed_fraction == pytest.approx(2 / (30 * 24))
    assert pace.elapsed_fraction > 0


def test_short_window_inside_sleep_with_used_falls_back_to_wall_clock():
    # 5時間窓 (00:00-05:00) 全体が睡眠帯に収まり、起きている長さが 0 のケース。
    # now 02:00・used 80% は壁時計で計算し直して OVER (従来は SPARE)。
    resets = datetime(2026, 10, 1, 5, 0, 0, tzinfo=UTC)
    now = datetime(2026, 10, 1, 2, 0, 0, tzinfo=UTC)
    win = Window("demo", "5h", "5時間", 80.0, resets, timedelta(hours=5))
    pace = compute_pace(win, [], now, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.OVER
    assert pace.elapsed_fraction == pytest.approx(2 / 5)


def test_short_window_inside_sleep_unused_falls_back_to_fresh():
    # 同じ 5時間窓で now 00:05・used 0%: 壁時計の経過 5 分はまだ新しいので
    # FRESH (従来は起きている長さ 0 のため SPARE になっていた)。
    resets = datetime(2026, 10, 1, 5, 0, 0, tzinfo=UTC)
    now = datetime(2026, 10, 1, 0, 5, 0, tzinfo=UTC)
    win = Window("demo", "5h", "5時間", 0.0, resets, timedelta(hours=5))
    pace = compute_pace(win, [], now, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.FRESH
    assert pace.elapsed_fraction == pytest.approx(5 / (5 * 60))


def test_long_window_started_in_sleep_unused_stays_fresh():
    # 30日窓が睡眠帯の 00:00 に始まり now 02:00、まだ未使用 (used 0%)。
    # active_len > 0 なのでフォールバックせず、従来どおり FRESH のまま。
    start = datetime(2026, 10, 1, 0, 0, 0, tzinfo=UTC)
    resets = start + timedelta(days=30)
    now = start + timedelta(hours=2)
    win = Window("demo", "30d", "30日", 0.0, resets, timedelta(days=30))
    pace = compute_pace(win, [], now, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.FRESH
    assert pace.elapsed_fraction == 0.0


def test_future_start_does_not_fall_back_to_wall_clock():
    # 開始時刻が now より未来 (start > now) の 5時間窓。睡眠帯の経路では
    # 経過 0・起きている残り 1h・tolerance 2 のままなので SPARE になる。
    # 壁時計フォールバックに入ると tolerance 10 になり ON_TRACK に変わる。
    resets = datetime(2026, 10, 1, 5, 0, 0, tzinfo=UTC)
    now = datetime(2026, 9, 30, 23, 0, 0, tzinfo=UTC)
    win = Window("demo", "5h", "5時間", 94.0, resets, timedelta(hours=5))
    pace = compute_pace(win, [], now, tz=UTC, sleep=SLEEP)
    assert pace.status is PaceStatus.SPARE
    assert pace.elapsed_fraction == 0.0


def test_compute_pace_across_dst_fall_back_end_to_end():
    # DST 切替 (2026-11-01 の America/New_York 秋の巻き戻し) をまたぐ週間窓で
    # compute_pace 全体を通す。睡眠帯 00:00-08:00 の切替日 (11-01) だけは
    # UTC タイムライン上で 9h (04:00-13:00 UTC) になる。
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("America/New_York")
    resets = datetime(2026, 11, 2, 20, 0, tzinfo=zone)   # EST (UTC-5) = 11-03 01:00 UTC
    now = datetime(2026, 11, 1, 12, 0, tzinfo=zone)      # 切替後 EST = 11-01 17:00 UTC
    win = Window("claude", "weekly", "週間", 85.0, resets, timedelta(days=7))
    pace = compute_pace(win, [], now, tz=zone, sleep=SLEEP)
    # 窓の開始は UTC 基準で 7 日前 (10-27 01:00 UTC = 10-26 21:00 EDT)。
    # start->now の壁 136h から睡眠 49h (10-27..31 の 8h×5 + 切替日の 9h) を引き
    # 起きている 87h。窓全体は壁 168h - 睡眠 57h (切替日 9h を含む) = 111h。
    assert pace.elapsed_fraction == pytest.approx(87 / 111)
    # now->resets は壁 32h から睡眠 8h (11-02 分) を引いて起きている 24h。
    assert pace.rate_per_day == pytest.approx(85 * 24 / 87)
    assert pace.projected_end_percent == pytest.approx(85 + 85 * 24 / 87 * 1.0)
    assert pace.sustainable_per_day == pytest.approx(15.0)
    # 尽きるのは起きている 15*87/(85*24) 日先: 11-01 17:00 UTC から 12h で
    # 11-02 の睡眠帯 (05:00-13:00 UTC) に入り、明けて 13:00 UTC + 57/17h =
    # 11-02 16:21:10.6 UTC (= 11:21 EST)。固定オフセットで 8h 帯と数えると
    # 経過が変わり (88h 分母)、この時刻はずれる。
    assert pace.status is PaceStatus.OVER
    assert pace.exhausts_at is not None
    expected = datetime(2026, 11, 2, 13, 0, 0, tzinfo=UTC) + timedelta(hours=57 / 17)
    assert abs((pace.exhausts_at - expected).total_seconds()) < 1


def test_sleep_zero_elapsed_fallback_across_dst_spring_forward():
    # 2026-03-08 の America/New_York (02:00 EST -> 03:00 EDT) をまたぐ窓で、
    # 睡眠帯 (00:00-08:00) から壁時計計算へ切り替えても、地域タイムゾーンの
    # resets / now で開始時刻や枯渇予測が 1 時間ずれないこと。
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("America/New_York")
    # 現地 04:00 EDT (= 08:00 UTC) リセットの 2 時間窓 -> 開始は 06:00 UTC (01:00 EST)。
    resets_local = datetime(2026, 3, 8, 4, 0, tzinfo=zone)
    now_utc = datetime(2026, 3, 8, 6, 30, tzinfo=UTC)
    win_local = Window("demo", "2h", "2時間", 40.0, resets_local, timedelta(hours=2))
    win_utc = Window("demo", "2h", "2時間", 40.0, resets_local.astimezone(UTC), timedelta(hours=2))
    pace_local = compute_pace(win_local, [], now_utc, tz=zone, sleep=SLEEP)
    pace_utc = compute_pace(win_utc, [], now_utc, tz=zone, sleep=SLEEP)
    assert pace_local.status is PaceStatus.OVER
    assert pace_local.elapsed_fraction == pytest.approx(0.25)
    assert pace_local.projected_end_percent == pytest.approx(160.0)
    assert pace_local.status is pace_utc.status
    assert pace_local.elapsed_fraction == pytest.approx(pace_utc.elapsed_fraction)
    assert pace_local.exhausts_at is not None and pace_utc.exhausts_at is not None
    assert abs((pace_local.exhausts_at - pace_utc.exhausts_at).total_seconds()) < 1

    # now も地域タイムゾーン (01:30 EST = 06:30 UTC) で 5 時間窓 (06:00-11:00 UTC)。
    # 30 分で 40% 使用 -> 残り 60% は 45 分後の 07:15 UTC (= 03:15 EDT) に枯渇する。
    resets_5h = datetime(2026, 3, 8, 11, 0, tzinfo=UTC)
    now_local = datetime(2026, 3, 8, 1, 30, tzinfo=zone)
    win_5h = Window("demo", "5h", "5時間", 40.0, resets_5h, timedelta(hours=5))
    pace_5h = compute_pace(win_5h, [], now_local, tz=zone, sleep=SLEEP)
    assert pace_5h.status is PaceStatus.OVER
    assert pace_5h.exhausts_at is not None
    expected_exhaust = datetime(2026, 3, 8, 7, 15, tzinfo=UTC)
    assert abs((pace_5h.exhausts_at - expected_exhaust).total_seconds()) < 1


def test_sleep_zero_elapsed_fallback_across_dst_fall_back_same_zone():
    # 2026-11-01 の America/New_York (秋の巻き戻し: 01:59 EDT -> 01:00 EST) で、
    # now (01:30 EDT = 05:30 UTC) と resets (02:00 EST = 07:00 UTC) が同じ
    # ZoneInfo インスタンスの 2 時間窓 (開始 05:00 UTC = 01:00 EDT)。
    # 経過 30 分・残り 90 分なので used 40% は最終 160% の OVER になる。
    from zoneinfo import ZoneInfo

    zone = ZoneInfo("America/New_York")
    now = datetime(2026, 11, 1, 1, 30, tzinfo=zone, fold=0)    # 05:30 UTC
    resets = datetime(2026, 11, 1, 2, 0, tzinfo=zone)          # 07:00 UTC
    win = Window("demo", "2h", "2時間", 40.0, resets, timedelta(hours=2))
    pace = compute_pace(win, [], now, tz=zone, sleep=SLEEP)
    assert pace.status is PaceStatus.OVER
    assert pace.elapsed_fraction == pytest.approx(0.25)
    assert pace.projected_end_percent == pytest.approx(160.0)
    assert pace.exhausts_at is not None
    expected_exhaust = datetime(2026, 11, 1, 6, 15, tzinfo=UTC)
    assert abs((pace.exhausts_at - expected_exhaust).total_seconds()) < 1

    # 巻き戻し後の 01 時台 (01:20 EST = 06:20 UTC) にリセットがある 2 時間窓
    # (開始 04:20 UTC = 00:20 EDT)。now=01:10 EDT (05:10 UTC)・used 62.5% は
    # 50 分で 62.5% なので 30 分後の 01:40 EDT (05:40 UTC) に枯渇する。
    # 同一 ZoneInfo の壁時計比較だと 01:40 < 01:20 が偽になり exhausts_at が消える。
    now_fold = datetime(2026, 11, 1, 1, 10, tzinfo=zone, fold=0)     # 05:10 UTC
    resets_fold = datetime(2026, 11, 1, 1, 20, tzinfo=zone, fold=1)  # 06:20 UTC
    win_fold = Window("demo", "2h", "2時間", 62.5, resets_fold, timedelta(hours=2))
    pace_fold = compute_pace(win_fold, [], now_fold, tz=zone, sleep=SLEEP)
    assert pace_fold.status is PaceStatus.OVER
    assert pace_fold.exhausts_at is not None
    expected_fold_exhaust = datetime(2026, 11, 1, 5, 40, tzinfo=UTC)
    assert abs((pace_fold.exhausts_at - expected_fold_exhaust).total_seconds()) < 1
