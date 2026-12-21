"""Tests for quota pacing prediction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas.models import PaceStatus, Sample, Window
from quotacanvas.pacing import compute_pace

UTC = timezone.utc
START = datetime(2026, 10, 20, tzinfo=UTC)  # window start
RESET = START + 7 * timedelta(days=1)
NOW = START + 2 * timedelta(days=1)  # 2 days into a 7-day window


def weekly(used: float) -> Window:
    return Window("claude", "weekly", "週間", used, RESET, 7 * timedelta(days=1))


def samp(at: datetime, used: float, resets: datetime | None = None) -> Sample:
    return Sample("claude:weekly", at, used, RESET if resets is None else resets)


# --- statuses -------------------------------------------------------------


def test_over_user_example():
    """7-day window, 2 days elapsed, 40% used, no history."""
    pace = compute_pace(weekly(40.0), [], NOW)
    assert pace.status is PaceStatus.OVER
    assert pace.elapsed_fraction == pytest.approx(2 / 7)
    assert pace.ideal_used_percent == pytest.approx(200 / 7)  # ~28.57
    assert pace.rate_per_day == pytest.approx(20.0)  # 40% / 2d
    assert pace.projected_end_percent == pytest.approx(140.0)
    assert pace.exhausts_at is not None
    assert abs((pace.exhausts_at - (START + 5 * timedelta(days=1))).total_seconds()) < 1
    assert pace.sustainable_per_day == pytest.approx(12.0)  # 60% / 5d
    assert pace.adjust_percent == pytest.approx(-40.0)


def test_spare():
    pace = compute_pace(weekly(5.0), [], NOW, tz=UTC)
    assert pace.status is PaceStatus.SPARE
    assert pace.projected_end_percent == pytest.approx(17.5)
    assert pace.exhausts_at is None


def test_on_track():
    pace = compute_pace(weekly(27.0), [], NOW)
    assert pace.status is PaceStatus.ON_TRACK
    assert pace.projected_end_percent == pytest.approx(94.5)
    assert pace.exhausts_at is None


def test_tight():
    pace = compute_pace(weekly(28.0), [], NOW)
    assert pace.status is PaceStatus.TIGHT
    assert pace.projected_end_percent == pytest.approx(98.0)
    assert pace.exhausts_at is None


def test_exhausted():
    pace = compute_pace(weekly(100.0), [], NOW)
    assert pace.status is PaceStatus.EXHAUSTED
    assert pace.exhausts_at is None


def test_unknown_when_resets_missing():
    w = Window("claude", "weekly", "週間", 40.0, None, 7 * timedelta(days=1))
    pace = compute_pace(w, [], NOW)
    assert pace.status is PaceStatus.UNKNOWN
    assert pace.rate_per_day is None
    assert pace.projected_end_percent is None
    assert pace.exhausts_at is None
    assert pace.sustainable_per_day is None
    assert pace.adjust_percent is None
    assert pace.daily_used == []


def test_fresh_right_after_reset():
    # 3h into a 7d window (< 3% = ~5h) and only 2% used: FRESH, not UNKNOWN
    pace = compute_pace(weekly(2.0), [], START + timedelta(hours=3))
    assert pace.status is PaceStatus.FRESH
    assert pace.elapsed_fraction == pytest.approx(3 / (7 * 24))
    assert pace.ideal_used_percent == pytest.approx(3 / (7 * 24) * 100)
    assert pace.rate_per_day is None
    assert pace.projected_end_percent is None
    assert pace.exhausts_at is None
    assert pace.burst_rate_per_day is None
    assert pace.burst_exhausts_at is None
    assert pace.daily_used == []


def test_fresh_uses_same_thresholds_as_old_unknown():
    # 5% used (>= 5) is enough data even right after the reset: not FRESH
    pace = compute_pace(weekly(5.0), [], START + timedelta(hours=1))
    assert pace.status is not PaceStatus.FRESH
    # 3.5% elapsed (>= 3% of 7d = ~5.9h) with 4% used: not FRESH either
    pace = compute_pace(weekly(4.0), [], START + timedelta(hours=6))
    assert pace.status is not PaceStatus.FRESH


def test_unknown_when_resets_missing_and_barely_used():
    # F5: FRESH requires resets_at; without it this stays UNKNOWN
    w = Window("claude", "weekly", "週間", 2.0, None, 7 * timedelta(days=1))
    pace = compute_pace(w, [], START + timedelta(hours=3))
    assert pace.status is PaceStatus.UNKNOWN


def test_fresh_pace_carries_burst_fields():
    # F5+F2: FRESH でも直近 2 時間の加速は載る。混合 rate が無いので比較基準
    # は窓全体の平均速度 (2% / 3h = 16/d)。base 0% -> moved 2% -> burst 24/d
    # = 1.5 x 16 で加速とみなす
    now = START + timedelta(hours=3)
    pace = compute_pace(weekly(2.0),
                        [samp(now - timedelta(hours=2), 0.0)], now)
    assert pace.status is PaceStatus.FRESH
    assert pace.rate_per_day is None             # 混合 rate は FRESH のまま None
    assert pace.burst_rate_per_day == pytest.approx(24.0)
    # 98% left at 24/d -> ~4.08d, before the reset (7d - 3h away)
    assert pace.burst_exhausts_at is not None
    assert abs((pace.burst_exhausts_at
                - (now + timedelta(days=98.0 / 24.0))).total_seconds()) < 1


def test_fresh_burst_needs_baseline_ratio():
    # moved 1% -> burst 12/d < 1.5 x 16/d: 平均速度より明らかに速くないので無し
    now = START + timedelta(hours=3)
    pace = compute_pace(weekly(2.0),
                        [samp(now - timedelta(hours=2), 1.0)], now)
    assert pace.status is PaceStatus.FRESH
    assert pace.burst_rate_per_day is None
    assert pace.burst_exhausts_at is None


# --- recent rate ----------------------------------------------------------


def test_recent_rate_ignores_other_period():
    stray = samp(START + timedelta(days=1), 10.0, resets=RESET + timedelta(hours=2))
    own = samp(START + timedelta(days=1, hours=4), 20.0)
    pace = compute_pace(weekly(40.0), [stray, own], NOW)
    # own only: base at now-20h -> (40-20)/(20/24)=24/d, smoothed with 20 -> 22
    assert pace.rate_per_day == pytest.approx(22.0)
    assert pace.projected_end_percent == pytest.approx(150.0)


def test_recent_rate_skipped_when_span_too_short():
    recent = samp(NOW - timedelta(hours=2), 38.0)
    pace = compute_pace(weekly(40.0), [recent], NOW)
    # 2h span < lookback(24h)/2 -> no recent rate, whole-window average only
    assert pace.rate_per_day == pytest.approx(20.0)


def test_recent_rate_short_lookback_for_5h_window():
    # 5h window: start 0%, +1h 6%, now +2h 10%. The correct 1h lookback picks
    # the +1h sample as base -> 108/d. If the lookback were always 24h, the
    # base becomes the start sample -> 120/d; if the cutoff comparison were
    # < instead of <=, the +1h sample is dropped -> also 120/d.
    start = datetime(2026, 10, 24, tzinfo=UTC)
    reset = start + timedelta(hours=5)
    w = Window("codex", "5h", "5時間", 10.0, reset, timedelta(hours=5))
    now = start + timedelta(hours=2)
    at_start = Sample("codex:5h", start, 0.0, reset)
    own = Sample("codex:5h", start + timedelta(hours=1), 6.0, reset)
    # stray from another period at the same time, passed after own; without the
    # period filter it becomes the base (used 0) and the rate changes to 180/d
    stray = samp(start + timedelta(hours=1), 0.0)  # weekly-period sample: ignored
    pace = compute_pace(w, [at_start, own, stray], now)
    # r_win=120/d, r_recent=(10-6)/(1/24)=96/d -> (120+96)/2 = 108
    assert pace.rate_per_day == pytest.approx(108.0)

    # exactly one day must take the 24h lookback branch, not the <1 day 1h one
    start_day = datetime(2026, 10, 24, tzinfo=UTC)
    reset_day = start_day + timedelta(days=1)
    w_day = Window("codex", "daily", "1日", 10.0, reset_day, timedelta(days=1))
    now_day = start_day + timedelta(hours=2)
    base_zero = Sample("codex:daily", start_day, 0.0, reset_day)
    later = Sample("codex:daily", start_day + timedelta(hours=1), 6.0, reset_day)
    pace_day = compute_pace(w_day, [base_zero, later], now_day)
    # 24h branch: lookback 2h, base at start -> r_recent=120/d -> (120+120)/2=120
    # 1h branch (wrong): base at +1h -> r_recent=96/d -> 108
    assert pace_day.rate_per_day == pytest.approx(120.0)


# --- burst rate (F2: 直近 2 時間の加速) ------------------------------------


def bsamp(at, used, resets=None):
    return Sample("claude:weekly", at, used, RESET if resets is None else resets)


def test_burst_rate_when_recent_speed_is_high():
    # no history -> whole-window rate 20/d; last-2h moved 3% -> 36/d >= 1.5x
    pace = compute_pace(weekly(40.0), [bsamp(NOW - timedelta(hours=2), 37.0)], NOW)
    assert pace.burst_rate_per_day == pytest.approx(36.0)
    # 60% left at 36/d -> 1.667d, before the reset (5d away)
    assert pace.burst_exhausts_at is not None
    assert abs((pace.burst_exhausts_at
                - (NOW + timedelta(days=60.0 / 36.0))).total_seconds()) < 1
    assert pace.status is PaceStatus.OVER   # status 判定は変わらない


def test_burst_needs_both_conditions():
    # moved only 0.5% in the last 2h (< 1%): no burst even though 6/d < 30/d
    pace = compute_pace(weekly(40.0), [bsamp(NOW - timedelta(hours=2), 39.5)], NOW)
    assert pace.burst_rate_per_day is None
    assert pace.burst_exhausts_at is None
    # moved 1.5% but 18/d < 1.5 x 20/d: no burst either
    pace = compute_pace(weekly(40.0), [bsamp(NOW - timedelta(hours=2), 38.5)], NOW)
    assert pace.burst_rate_per_day is None
    # moved only 0.5% but the baseline is low (2.5/d): 6/d clears 1.5 x 2.5 = 3.75,
    # so only the "moved >= 1%" guard suppresses it
    pace = compute_pace(weekly(5.0), [bsamp(NOW - timedelta(hours=2), 4.5)], NOW)
    assert pace.burst_rate_per_day is None
    assert pace.burst_exhausts_at is None


def test_burst_exhausts_at_only_before_reset():
    # used 5 -> whole-window rate 2.5/d; last-2h 12/d >= 3.75 but 95% left
    # at 12/d is ~7.9d, past the reset: rate kept, exhaust time dropped
    pace = compute_pace(weekly(5.0), [bsamp(NOW - timedelta(hours=2), 4.0)], NOW)
    assert pace.burst_rate_per_day == pytest.approx(12.0)
    assert pace.burst_exhausts_at is None
    assert pace.status is PaceStatus.SPARE


def test_burst_ignores_other_period_and_sparse_history():
    # sample from another period, and nothing within 2h before now: no base
    stray = bsamp(NOW - timedelta(hours=3), 10.0, resets=RESET + timedelta(hours=2))
    pace = compute_pace(weekly(40.0), [stray], NOW)
    assert pace.burst_rate_per_day is None
    # base exists but is 5h old (> 2x window): the last-2h speed is unknown
    old = bsamp(NOW - timedelta(hours=5), 35.0)
    pace = compute_pace(weekly(40.0), [old], NOW)
    assert pace.burst_rate_per_day is None


# --- daily_used -----------------------------------------------------------

def test_daily_used_values():
    samples = [
        samp(START + timedelta(hours=2), 2.0),
        samp(START + timedelta(hours=27), 10.0),
        samp(START + timedelta(hours=52), 25.0),
        samp(START + timedelta(hours=10), 50.0, resets=RESET + timedelta(hours=3)),  # ignored
    ]
    pace = compute_pace(weekly(30.0), samples, START + timedelta(hours=58))
    assert len(pace.daily_used) == 3
    assert pace.daily_used[0] == pytest.approx(9.04)  # interp at S+24h
    assert pace.daily_used[1] == pytest.approx(13.56)  # interp(S+48h) - interp(S+24h)
    assert pace.daily_used[2] == pytest.approx(7.4)  # now - interp(S+48h)


def test_daily_used_empty_for_5h_window():
    start = datetime(2026, 10, 24, tzinfo=UTC)
    w = Window("codex", "5h", "5時間", 10.0, start + timedelta(hours=5), timedelta(hours=5))
    pace = compute_pace(w, [], start + timedelta(hours=2))
    assert pace.daily_used == []


def test_daily_used_unknown_before_history():
    # history only starts 2 days in: days 1-2 can't be split, so they stay unknown
    pace = compute_pace(
        weekly(9.0), [samp(START + 2 * timedelta(days=1), 8.0)],
        START + 2 * timedelta(days=1, hours=4),
    )
    assert pace.daily_used[:2] == [None, None]
    assert pace.daily_used[2] == pytest.approx(1.0)


def test_daily_used_day1_from_zero():
    # a sample within day 1 makes day 1 exact (window start is 0%)
    pace = compute_pace(
        weekly(6.0), [samp(START + timedelta(hours=20), 3.0), samp(START + timedelta(hours=28), 5.0)],
        START + timedelta(hours=30),
    )
    assert pace.daily_used[0] == pytest.approx(4.0)
    assert pace.daily_used[1] == pytest.approx(2.0)


def test_daily_used_clamps_negative():
    samples = [
        samp(START + timedelta(hours=23), 10.0),
        samp(START + timedelta(hours=25), 1.0),
    ]
    pace = compute_pace(weekly(1.0), samples, START + timedelta(hours=26))
    assert pace.daily_used[0] == pytest.approx(5.5)
    assert pace.daily_used[1] == pytest.approx(0.0)  # negative diff clamped


def test_weekly_high_usage_with_waking_hours_left_is_spare():
    from datetime import time
    reset = datetime(2026, 10, 26, 0, tzinfo=UTC)
    now = reset - timedelta(hours=15)
    win = Window("claude", "weekly", "weekly", 70, reset, timedelta(days=7))
    recent_rate = 48 - 70 * 24 / 97
    samples = [Sample(win.id, now - timedelta(days=1), 70 - recent_rate * 16 / 24, reset)]
    pace = compute_pace(win, samples, now, tz=UTC, sleep=(time(0), time(8)))
    assert pace.projected_end_percent == pytest.approx(85)
    assert pace.projected_leftover == pytest.approx(15)
    assert pace.leftover_tolerance == pytest.approx(2 + 8 * 15 / 112)
    assert pace.status is PaceStatus.SPARE


def test_weekly_20_percent_projected_90_is_spare():
    # Whole-window rate 10/day and recent rate 18/day average to 14/day.
    pace = compute_pace(weekly(20), [samp(NOW - timedelta(days=1), 2)], NOW)
    assert pace.projected_end_percent == pytest.approx(90)
    assert pace.leftover_tolerance == pytest.approx(2 + 8 * 5 / 7)
    assert pace.status is PaceStatus.SPARE


@pytest.mark.parametrize("leftover,expected", [(10, PaceStatus.ON_TRACK),
                                               (5, PaceStatus.TIGHT),
                                               (10.01, PaceStatus.SPARE)])
def test_leftover_boundaries(leftover, expected):
    # Constant tolerances make the boundary exact and independent of rounding.
    pace = compute_pace(weekly((100 - leftover) * 2 / 7), [], NOW,
                        early_tolerance=10, end_tolerance=10)
    assert pace.projected_leftover == pytest.approx(leftover)
    assert pace.status is expected


def test_missing_rate_uses_used_as_projection():
    win = Window("claude", "weekly", "weekly", 20, RESET, timedelta(days=7))
    pace = compute_pace(win, [], START)
    assert pace.rate_per_day is None
    assert pace.projected_end_percent == 20
    # 長い窓の序盤 (経過 1/7 未満) は SPARE にせず ON_TRACK、余り・許容幅も省略
    assert pace.status is PaceStatus.ON_TRACK
    assert pace.projected_leftover is None
    assert pace.leftover_tolerance is None
    # 7 日未満の窓では rate が無いフォールバックは従来どおり SPARE のまま
    daily = Window("claude", "daily", "daily", 20, START + timedelta(days=1),
                   timedelta(days=1))
    fallback = compute_pace(daily, [], START)
    assert fallback.rate_per_day is None
    assert fallback.projected_end_percent == 20
    assert fallback.projected_leftover == 80
    assert fallback.leftover_tolerance == 10
    assert fallback.status is PaceStatus.SPARE


# --- 使用率の端数を見込んだ枯渇見込み --------------------------------------


def test_cautious_exhausts_when_one_more_percent_runs_out():
    """28% は tight だが、実際は最大 29% 使っている。29% のペースならリセット前に尽きる。"""
    pace = compute_pace(weekly(28.0), [], NOW)
    assert pace.status is PaceStatus.TIGHT
    assert pace.exhausts_at is None
    assert pace.cautious_exhausts_at is not None
    assert NOW < pace.cautious_exhausts_at < RESET


def test_no_cautious_exhausts_with_room():
    pace = compute_pace(weekly(27.0), [], NOW)
    assert pace.status is PaceStatus.ON_TRACK
    assert pace.cautious_exhausts_at is None  # 28% ペースでも 98% で届かない


def test_no_cautious_exhausts_for_fractional_or_over():
    assert compute_pace(weekly(27.9), [], NOW).cautious_exhausts_at is None  # 端数あり = 精度十分
    assert compute_pace(weekly(40.0), [], NOW).cautious_exhausts_at is None  # すでに over


def test_no_cautious_exhausts_for_short_window():
    # elapsed 2h, used 40% -> 40 x 5/3 = 100% at the reset exactly, so
    # exhausts_at is None and the +1% correction would reach the reset
    # (41 x 5/2 = 102.5%) unless the length >= 1 day guard blocks it.
    five_h = Window("claude", "5h", "5時間", 40.0, NOW + timedelta(hours=3), timedelta(hours=5))
    pace = compute_pace(five_h, [], NOW)
    assert pace.exhausts_at is None  # the cautious branch is otherwise reachable
    assert pace.cautious_exhausts_at is None


# --- 長い利用枠 (7日以上) のペース線補正 -------------------------------------


def test_long_window_early_leftover_is_not_spare_until_one_seventh():
    # 週間: 経過 23h59m (< 1/7 = 24h) は SPARE にせず ON_TRACK、余りは省略
    early = compute_pace(weekly(2.0), [], START + timedelta(hours=23, minutes=59))
    assert early.status is PaceStatus.ON_TRACK
    assert early.projected_leftover is None
    assert early.leftover_tolerance is None
    # ちょうど 24h = 1/7 から従来どおり SPARE
    edge = compute_pace(weekly(2.0), [], START + timedelta(hours=24))
    assert edge.status is PaceStatus.SPARE
    assert edge.projected_leftover is not None
    assert edge.leftover_tolerance is not None

    # 30 日枠: 経過 4 日 (< 30/7) は ON_TRACK、5 日 (>= 30/7) は SPARE
    reset = START + timedelta(days=30)
    win = Window("codex", "monthly", "月間", 2.0, reset, timedelta(days=30))
    monthly_early = compute_pace(win, [], START + timedelta(days=4))
    assert monthly_early.status is PaceStatus.ON_TRACK
    assert monthly_early.projected_leftover is None
    assert monthly_early.leftover_tolerance is None
    monthly_edge = compute_pace(win, [], START + timedelta(days=5))
    assert monthly_edge.status is PaceStatus.SPARE
    assert monthly_edge.projected_leftover is not None
    assert monthly_edge.leftover_tolerance is not None

    # 7 日未満 (6 日枠) は序盤でも従来どおり SPARE
    shorter = Window("claude", "weekly", "週間", 1.0,
                     START + timedelta(days=6), timedelta(days=6))
    short_early = compute_pace(shorter, [], START + timedelta(hours=12))
    assert short_early.status is PaceStatus.SPARE
    assert short_early.projected_leftover is not None
    assert short_early.leftover_tolerance is not None


def test_early_long_keeps_over_tight_exhausted_and_cautious():
    """週間の序盤 (経過 6h < 1/7) でも OVER / TIGHT / EXHAUSTED と
    cautious_exhausts_at は従来どおり効く。"""
    now = START + timedelta(hours=6)
    # OVER: ペース線 + margin 超え (early_tolerance=4 で margin 約 1.96)
    over = compute_pace(weekly(6.0), [], now,
                        early_tolerance=4.0, end_tolerance=2.0)
    assert over.status is PaceStatus.OVER
    assert over.exhausts_at is not None
    # TIGHT: 残り予測 (leftover 2%) が tolerance/2 以下
    tight = compute_pace(weekly(3.5), [], now)
    assert tight.status is PaceStatus.TIGHT
    assert tight.exhausts_at is None
    # EXHAUSTED: 使用率 100%
    exhausted = compute_pace(weekly(100.0), [], now)
    assert exhausted.status is PaceStatus.EXHAUSTED
    # cautious_exhausts_at: 端数 +1% 込みで尽きる予測は残す
    cautious = compute_pace(weekly(3.0), [], now)
    assert cautious.status is PaceStatus.ON_TRACK
    assert cautious.projected_leftover is None
    assert cautious.cautious_exhausts_at is not None
    assert now < cautious.cautious_exhausts_at < RESET


def test_weekly_above_pace_line_with_recent_rest_is_over():
    """週間: used がペース線を大きく超えていれば、直近の休み (rate_recent が
    低い) で SPARE に逃がさない。補正前は混合 rate が半分 (9.1/d) になって
    leftover > tolerance の SPARE だった。"""
    now = START + timedelta(hours=66)              # 経過 約 39% → ideal 約 39.3
    base = samp(now - timedelta(hours=30), 50.0)   # 直近 30h は used 50 のまま
    pace = compute_pace(weekly(50.0), [base], now)
    assert pace.ideal_used_percent == pytest.approx(66 / (7 * 24) * 100)
    # 直近速度 0 との混合を捨てて、窓全体の平均速度 (50%/2.75日) が下限になる
    assert pace.rate_per_day == pytest.approx(50.0 / (66 / 24))
    assert pace.status is PaceStatus.OVER
    assert pace.exhausts_at is not None
    assert pace.exhausts_at < RESET


def test_weekly_below_pace_line_with_fast_recent_is_not_over():
    """週間: ペース線より下なら、直近が速くても混合の予測だけでは OVER に
    しない。rate を残量速度 (100-used)/t_days で頭打ちにするので、最悪でも
    leftover 0 → TIGHT。補正前は混合 23/d で 1.96 日後に尽きる OVER だった。"""
    now = START + timedelta(days=5)                # 経過 約 71% → ideal 約 71.4
    base = samp(now - timedelta(days=1), 20.0)     # 直近 24h で +35% (速い)
    pace = compute_pace(weekly(55.0), [base], now)
    assert pace.rate_per_day == pytest.approx(45.0 / 2.0)  # 残量速度に頭打ち
    assert pace.status is PaceStatus.TIGHT
    assert pace.exhausts_at is None
    assert pace.cautious_exhausts_at is None  # used+1% の見込みもペース線以下


def test_monthly_below_pace_line_is_not_over():
    """30 日窓: used がペース線よりずっと下なら OVER にしない (補正前は
    直近 1 日の使用量が速度を跳ね上げて OVER になっていた)。
    exhausts_at は必ず None。"""
    start = datetime(2026, 10, 20, tzinfo=UTC)
    reset = start + timedelta(days=30)
    now = start + timedelta(days=14.7)             # 経過 約 49% → ideal 約 49
    win = Window("codex", "monthly", "月間", 29.0, reset, timedelta(days=30))
    samples = [
        Sample("codex:monthly", now - timedelta(days=5), 15.0, reset),
        Sample("codex:monthly", now - timedelta(hours=24), 19.0, reset),
    ]
    pace = compute_pace(win, samples, now)
    assert pace.ideal_used_percent == pytest.approx(49.0)
    assert pace.status is not PaceStatus.OVER
    assert pace.exhausts_at is None


def test_monthly_recent_rate_uses_seventh_of_length_lookback():
    """30 日窓の lookback は 24h ではなく 長さ÷7 (約 4.29 日): 基準点は
    カットオフ (4.29 日前) 以前の最後のサンプル = 5 日前のものになる。
    24h ルックバックなら基準は -24h (19) → recent 10/d になる。"""
    start = datetime(2026, 10, 20, tzinfo=UTC)
    reset = start + timedelta(days=30)
    now = start + timedelta(days=14.7)
    win = Window("codex", "monthly", "月間", 29.0, reset, timedelta(days=30))
    samples = [
        Sample("codex:monthly", now - timedelta(days=5), 15.0, reset),
        Sample("codex:monthly", now - timedelta(hours=24), 19.0, reset),
    ]
    pace = compute_pace(win, samples, now)
    # 基準 -5日 → recent = (29-15)/5d = 2.8/d、窓全体は 29/14.7d
    assert pace.rate_per_day == pytest.approx(0.5 * (29.0 / 14.7) + 0.5 * (14.0 / 5.0))


def test_pace_line_float_error_stays_below_line():
    """used がペース線ちょうどでも、ideal が浮動小数でわずかに小さくなると
    (1.442/7*100 = 20.599999999999998) used <= ideal を外れて誤差帯に落ち、
    直近速度が少し速いだけで OVER になっていた。比較の許容誤差で
    「ペース線以下」側に判定する。"""
    now = START + timedelta(days=1.442)        # ideal は 20.6 のはずが 2e-15 小さい
    base = samp(now - timedelta(hours=24), 6.0)  # 直近 14.6/d (窓平均 14.29/d より少し速い)
    pace = compute_pace(weekly(20.6), [base], now)
    assert pace.ideal_used_percent == pytest.approx(20.6)
    assert pace.rate_per_day == pytest.approx(79.4 / (7 - 1.442))  # 残量速度に頭打ち
    assert pace.status is PaceStatus.TIGHT
    assert pace.exhausts_at is None


def test_cautious_exhausts_when_only_rounded_up_use_exceeds_margin():
    """used は誤差帯 (ideal < used <= ideal + margin) だが used+1% だけ
    ペース線 + margin を越える週間。本体は混合 rate のまま (SPARE) で、
    cautious (used+1%) 側は rate_win に引き上げられてリセット前に尽きる。"""
    base = samp(NOW - timedelta(hours=24), 27.0)   # 直近 5/d → 混合 10.5/d
    pace = compute_pace(weekly(32.0), [base], NOW)
    # 経過 2 日 → ideal 約 28.57、margin 約 3.86: used 32 は帯の中、33 は越える
    assert pace.status is PaceStatus.SPARE
    assert pace.exhausts_at is None
    assert pace.cautious_exhausts_at is not None
    assert NOW < pace.cautious_exhausts_at < RESET


def test_fresh_bypassed_when_over_pace_line_margin():
    """長い窓ではリセット直後でも used が ideal + margin を超えていれば
    FRESH に逃がさない (補正より前の早期 return で判定自体が
    スキップされていた)。early_tolerance=4・end_tolerance=2 の週間開始
    1 時間・used 4: ideal 約 0.60 + margin 約 1.99 を超えるので OVER。"""
    now = START + timedelta(hours=1)
    pace = compute_pace(weekly(4.0), [], now,
                        early_tolerance=4.0, end_tolerance=2.0)
    assert pace.status is PaceStatus.OVER
    assert pace.exhausts_at is not None
    # 超えていなければ従来どおり FRESH: 週間の used 2、および 7 日未満の窓
    assert compute_pace(weekly(2.0), [], now,
                        early_tolerance=4.0, end_tolerance=2.0).status is PaceStatus.FRESH
    shorter = Window("claude", "weekly", "週間", 4.0,
                     START + timedelta(days=6), timedelta(days=6))
    assert compute_pace(shorter, [], now,
                        early_tolerance=4.0, end_tolerance=2.0).status is PaceStatus.FRESH


def test_pace_line_correction_not_applied_below_seven_days():
    """長さが 7 日をわずかに下回る窓には補正が掛からない: 週間と同じ形
    (ペース線超過 + 直近の休み) でも rate は混合のままで OVER にならない。"""
    length = timedelta(days=7) - timedelta(seconds=1)
    reset = START + length
    now = START + timedelta(hours=66)
    win = Window("claude", "weekly", "週間", 50.0, reset, length)
    base = Sample("claude:weekly", now - timedelta(hours=30), 50.0, reset)
    pace = compute_pace(win, [base], now)
    # 補正の掛かる週間なら rate_win (50/2.75d) に引き上げられて OVER になる
    assert pace.rate_per_day == pytest.approx(0.5 * (50.0 / (66 / 24)))
    assert pace.status is PaceStatus.SPARE
    assert pace.exhausts_at is None


def test_tiny_burst_rate_cannot_overflow_datetime():
    from quotacanvas.pacing import _burst_fields
    burst, exhausted = _burst_fields(1e-300, None, 1.0, NOW, RESET)
    assert burst == 1e-300
    assert exhausted is None


def test_burst_at_reset_is_not_before_reset():
    from quotacanvas.pacing import _burst_fields
    burst, exhausted = _burst_fields(20.0, None, 0.0, NOW, RESET)
    assert burst == 20.0
    assert exhausted is None


def test_sleep_prediction_near_maximum_datetime():
    from datetime import time
    now = datetime(9999, 12, 31, 12, tzinfo=UTC)
    reset = datetime(9999, 12, 31, 23, 59, tzinfo=UTC)
    window = Window('codex', 'short', 'Short', 80.0, reset, timedelta(days=1))
    pace = compute_pace(window, [], now, tz=UTC, sleep=(time(0), time(6)))
    assert pace.exhausts_at is None or now <= pace.exhausts_at < reset
