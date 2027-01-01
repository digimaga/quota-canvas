"""`quota-canvas once|run|config|detect|set-key|refresh|pick`: fetch usage, compute pacing, draw it on the TURZX screen."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
import stat
import sys
import threading
import time
import tomllib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import AbstractSet, Any, Callable, Dict, List, Optional, Set, Tuple

from . import app_watchdog, desktop_frame, detect_cache, doctor, gate, history_export, keychain, macpower, providers
from . import purpose_picker, service_status
from .accounts import ApiAccount, account_identity
from .i18n import FALLBACK, LANGUAGE_CHOICES, current_language, detect_system_language, set_language, t, translations
from .providers._base import public_error
from .config import (
    DEFAULT_PATH, PROVIDERS, Sleep, Config, ConfigError, ConfigLossError, _display_config_path, apply_config_changes, brightness_for, config_from_dict,
    config_to_dict, format_toml, load_config, save_config, sleep_for, wants_bedtime,
)
from .atomic import atomic_write, private_mode
from .history import History, _parse_iso
from .hooks import HookRunner
from .lastgood import LastGood
from .cache_pruning import CachePruner, removed_keys, configured_keys
from .models import (CLAUDE_BASE_WINDOW_KEYS, ROUTING_ONLY_WINDOWS, Pace, PaceStatus,
                     ProviderUsage, Window, monthly_base_map)
from .notifications import is_auto_refresh_message
from .platform_support.config_lock import file_lock
from . import refresh as refresh_mod
from .refresh import REFRESH_MIN_GAP, request_refresh, wait_for_wakeup
from .pacing import compute_pace
from .recommend import recommend
from .render import default_separator, render, render_error
from .status import (STATUS_PATH, build_status, credit_in_use, write_frame,
                     write_status)

log = logging.getLogger("quotacanvas")

# 取得に失敗している間は、経過時間に関係なく最後に取得できたデータ
# (last-good.json に永続化、エンジン再起動後も有効) を表示し続け、カードに
# 「取得失敗中」と出す (ProviderUsage.stale_error)。last_good が無いときだけ
# エラーパネルになる。
# After an HTTP 429, leave that provider alone for a while: the server's
# Retry-After clamped to [BACKOFF_MIN, BACKOFF_MAX], or doubling
# 5 -> 10 -> 20 -> 40 -> 60 minutes (capped) when it sends no header.
BACKOFF_MIN = timedelta(minutes=2)
BACKOFF_MAX = timedelta(hours=1)
BACKOFF_BASE = timedelta(minutes=5)
# 429 以外の一時障害 (network error / timeout 等) に対する短期再試行の間隔。
# スリープ復帰やネットワーク切替直後の失敗を poll.interval (15 分) 放置せず
# 該当 provider だけ取り直す。上限回数に達したら通常の poll.interval へ委ねる。
TRANSIENT_RETRY_DELAYS = (
    timedelta(seconds=30),
    timedelta(seconds=60),
    timedelta(seconds=120),
)
# Burn-in protection: shift the whole picture by a few pixels every few minutes.
SHIFT_EVERY = timedelta(minutes=3)
SHIFTS = [(0, 0), (4, 0), (4, 4), (0, 4), (-4, 4), (-4, 0), (-4, -4), (0, -4), (4, -4)]
# ローカル LLM サーバーの並列枠だけは短い間隔で取り直す (「処理中 n / 待ち n」は
# 分単位で変わるため)。他のサービスは poll.interval のまま。
LOCAL_REFRESH = 60  # 秒

PROVIDER_ORDER = {"claude": 0, "codex": 1, "glm": 2, "grok": 3, "gemini": 4, "openrouter": 5, "deepseek": 6, "kimi": 7, "opencode": 8, "devin": 9, "muse": 10, "opendesign": 11, "commandcode": 12, "kimicode": 13, "vercel": 14, "fireworks": 15}

Card = Tuple[ProviderUsage, Optional[Pace]]

# ------------------------------------------------- リセット境界の追加取得
# 取得済みの全窓のうち最も早い resets_at の 30 秒後に、通常の poll.interval を
# 待たずに 1 回だけ取り直す (リセット直後の実値を早く確かめるため)。同じ境界では
# 1 回だけで、複数サービスが同じ境界ならまとめて 1 回。表示は last-good の
# rolled_over (リセット時刻を過ぎた窓を 0% で見せる) のまま変えない。429 の
# バックオフ中のサービスは Poller がスキップし、眠っている間は取得しない。
RESET_FETCH_DELAY = timedelta(seconds=30)
#: 覚えておく取得済みの境界の数 (長く動かしても増え続けないよう古い順に捨てる)。
RESET_ATTEMPT_LIMIT = 64


def _boundary_usages(cfg: Config, usages: List[ProviderUsage]) -> List[ProviderUsage]:
    """リセット境界の対象: 今取得している (= 設定で有効な) サービスの窓だけ。

    表示の絞り込み (display.windows) は判定に使わない (取得は全窓ぶんあるため)。
    """
    enabled = cfg.providers.enabled()
    return [u for u in usages
            if u.provider in enabled or u.provider.startswith("local:")]


def _mark_retried_resets(reset_fetches: "ResetFetches",
                         before: List[ProviderUsage],
                         retried: List[ProviderUsage],
                         now: datetime) -> None:
    """短期再試行で実際に成功した provider だけ、過ぎたリセット境界を完了にする。

    取得していない他 provider の前回値を成功扱いせず、また失敗した短期再試行で
    リセット後 30 秒の追加取得予定を消さない。
    """
    succeeded = [u for u in retried if u.error is None and u.stale_error is None]
    if not succeeded:
        return
    pids = {u.provider for u in succeeded}
    reset_fetches.mark_result([u for u in before if u.provider in pids], succeeded, now)


def _poll_wait(redraw, sleeping, now_mono, mono, now, next_draw,
               deferred_fetch, local_deadline, reset_at, next_fetch,
               retry_at=None):
    """次の描画・延期取得・ローカル取得・境界・一時障害再試行までの待ち時間を返す。"""
    if sleeping:
        return redraw
    waits = [redraw, max(0.0, next_draw - now_mono),
             max(0.0, next_fetch - now_mono)]
    if deferred_fetch is not None:
        waits.append(max(0.0, deferred_fetch - now_mono))
    if local_deadline is not None:
        waits.append(max(0.0, local_deadline - now_mono))
    if reset_at is not None:
        waits.append(max(0.0, (reset_at - now).total_seconds() - (now_mono - mono)))
    if retry_at is not None:
        waits.append(max(0.0, (retry_at - now).total_seconds() - (now_mono - mono)))
    return min(waits)


class ResetFetches:
    """リセット境界ごとの追加取得の予定と記録 (run ループ用)。

    取得済みの窓の resets_at のうち最も早いものの RESET_FETCH_DELAY 秒後に、
    poll.interval を待たずに 1 回だけ取り直すための予定を持つ。

    - next_at(usages): まだ取りに行っていない (provider, 境界) のうち最も早い
      「取得予定時刻」 (境界 + delay)。無ければ None。予定が過ぎていても返す。
    - due(usages, now): 予定が来ている境界があるか。
    - mark_result(before, results, now): 取得の結果を見て、既に過ぎている境界を
      provider ごとに記録する。実際に新しい成功値が返ってきた provider だけを
      「完了」にし、失敗 (429・stale_error 付きの last-good) やバックオフ中の
      スキップは「試したが未完」として残す。

    境界は (provider, resets_at) 単位で覚える。同じ resets_at でも、成功した
    provider だけが完了になる (片方の失敗で、もう片方の取得予定まで消さない)。
    「試したが未完」の境界は予定から外すので、失敗の直後に毎秒ループや全体取得を
    繰り返さない。その provider が次の取得 (通常の poll.interval) で成功したら
    完了にする。実時刻は使わない (now は呼び出し側が渡す) ので単体テストできる。
    """

    def __init__(self, delay: timedelta = RESET_FETCH_DELAY,
                 limit: int = RESET_ATTEMPT_LIMIT):
        self.delay = delay
        self.limit = max(1, limit)
        # (provider, 境界) -> 完了なら True、試したが未完なら False。
        # 挿入順 = 古い順 (上限を超えたら古いものから捨てる)。
        self._state: Dict[Tuple[str, datetime], bool] = {}

    @staticmethod
    def _pairs(usages):
        seen = set()
        for usage in usages:
            for window in usage.windows:
                if window.resets_at is None:
                    continue
                pair = (usage.provider, window.resets_at)
                if pair in seen:
                    continue
                seen.add(pair)
                yield pair

    def _pending(self, usages):
        for pair in self._pairs(usages):
            if pair not in self._state:
                yield pair

    def next_at(self, usages) -> Optional[datetime]:
        """次に取り直す予定時刻 (境界 + delay)。未取得の境界が無ければ None。"""
        best: Optional[datetime] = None
        for _, boundary in self._pending(usages):
            at = boundary + self.delay
            if best is None or at < best:
                best = at
        return best

    def due(self, usages, now: datetime) -> bool:
        at = self.next_at(usages)
        return at is not None and at <= now

    def _remember(self, pair: Tuple[str, datetime], done: bool) -> None:
        if done:
            # 既存のエントリを末尾へ移してから完了にする (古い順の入れ替え)。
            self._state.pop(pair, None)
            self._state[pair] = True
        else:
            # 一度完了した境界を失敗で巻き戻さない。
            self._state.setdefault(pair, False)
        while len(self._state) > self.limit:
            self._state.pop(next(iter(self._state)))

    def mark_result(self, before, results, now: datetime) -> None:
        """取得の結果で、過ぎている境界を記録する (取得の後で呼ぶ)。

        before は取得前の usages (この取得で確かめたはずの境界)、results は
        取得の結果。results でエラー無し・stale_error 無しの provider だけを
        その境界の完了にする。失敗・バックオフ中のスキップは「試したが未完」の
        まま残し、次の成功 (通常の取得) を待つ。
        """
        fresh = {u.provider for u in results
                 if u.error is None and u.stale_error is None}
        pairs = list(self._pairs(before))
        # 一度に観測した境界はすべて保持し、上限から漏れた境界の連続取得を防ぐ。
        self.limit = max(self.limit, len(pairs))
        seen = set()
        for pair in pairs:
            if pair[1] > now:
                continue
            seen.add(pair)
            self._remember(pair, pair[0] in fresh)
        # 以前に試して未完のまま残った境界も、今の成功で完了にする。
        for pair, done in list(self._state.items()):
            if done or pair in seen or pair[1] > now:
                continue
            if pair[0] in fresh:
                self._remember(pair, True)

    def done_pairs(self) -> List[Tuple[str, datetime]]:
        """完了した (provider, 境界) (テスト・調査用)。"""
        return [pair for pair, done in self._state.items() if done]

    def tried_pairs(self) -> List[Tuple[str, datetime]]:
        """試したが未完の (provider, 境界) (テスト・調査用)。"""
        return [pair for pair, done in self._state.items() if not done]


def _window_pace(window, usage: ProviderUsage, history: History, now: datetime,
                 early_tolerance: float, end_tolerance: float, sleep: Optional[Sleep]) -> Pace:
    """窓 1 枚ぶんのペース判定 (build_cards と status.json の windows で共有)。"""
    pace = compute_pace(window, history.samples(window.id), now, early_tolerance=early_tolerance, end_tolerance=end_tolerance,
                        sleep=sleep_for(sleep, usage.provider),
                        bedtime=wants_bedtime(sleep, usage.provider))
    periods = getattr(history, "periods", None)
    if periods is not None:
        prev_used = periods.previous_used(window.id)
        if prev_used is not None:
            # 前回の期間の最終使用率 (F3)。「前回 36% 余り」表示用
            pace.previous_used = prev_used
    return pace


def _window_pace_lookup(history: History, now: datetime, early_tolerance: float,
                        end_tolerance: float, sleep: Optional[Sleep]) -> Callable[[Window, ProviderUsage], Pace]:
    """この周回の表示補正前のペースを、窓とアカウントの取得結果ごとに共有する。"""
    paces: Dict[Tuple[int, int], Pace] = {}

    def pace_for(window: Window, usage: ProviderUsage) -> Pace:
        # 同じ窓 ID が複数あっても、使用率や使用する睡眠設定は異なり得る。
        key = (id(window), id(usage))
        if key not in paces:
            paces[key] = _window_pace(window, usage, history, now, early_tolerance,
                                      end_tolerance, sleep)
        return paces[key]

    return pace_for


def _monthly_base_window(usage: ProviderUsage, window):
    """`window` が 30 日リセットの枠を持つ provider (アカウント) の短期窓なら、
    その 30 日枠を返す (規則は models.monthly_base_map で gate・通知と共有)。"""
    base_id = monthly_base_map(
        (w.id, usage.provider, w.part_of, w.length.total_seconds())
        for w in usage.windows).get(window.id)
    return next((w for w in usage.windows if w.id == base_id), None)


def _rebase_short_pace(pace: Pace, usage: ProviderUsage, base_pace,
                       floor_percent: float = 5.0) -> Pace:
    """30 日リセットの枠を持つ provider (OpenCode Go / Command Code Go など) の
    短期窓 (5 時間・週間) のカードを、振り分け判定と同じく 30 日枠基準で見せる。
    実質の上限は 30 日枠なので、状態とアドバイス行 (このままだと◯%余る・1日 約◯%
    まで) は 30 日枠の Pace で出す (Pace.advice_basis)。短期窓の通常ペースで
    尽きる時刻は「このペースだと〜に尽きる見込み」(burst_exhausts_at) に残す。
    短期窓が使い切り・不明・残りが floor_percent 未満 (gate が stop にする床割れ)
    のとき、30 日枠が不明・使い切りのときはそのまま。表示専用で、
    status.json の windows (gate の材料) は変えない。"""
    if (pace.status in (PaceStatus.EXHAUSTED, PaceStatus.UNKNOWN)
            or 100.0 - pace.window.used_percent < floor_percent):
        return pace
    base = _monthly_base_window(usage, pace.window)
    if base is None:
        return pace
    basis = base_pace(base)
    # 30 日枠の使い切りは寄せない (カードの「30日上限 · 解除まで」表示 =
    # render._blocked_by に任せる。寄せると短期窓自身の上限と区別できない)
    if basis.status in (PaceStatus.UNKNOWN, PaceStatus.EXHAUSTED):
        return pace
    candidates = [at for at in (pace.exhausts_at, pace.burst_exhausts_at) if at is not None]
    return replace(pace, status=basis.status, exhausts_at=None,
                   burst_exhausts_at=min(candidates) if candidates else None,
                   advice_basis=basis)


def build_cards(usages: List[ProviderUsage], history: History, now: datetime,
                order: Optional[List[str]] = None,
                early_tolerance: float = 10.0, end_tolerance: float = 2.0,
                provider_windows: Optional[Dict[str, Set[str]]] = None,
                sleep: Optional[Sleep] = None, floor_percent: float = 5.0, *,
                pace_for: Optional[Callable[[Window, ProviderUsage], Pace]] = None) -> List[Card]:
    """`order` (config display.windows / --only) があれば、その窓 ID の順番どおりに
    並べ、無い窓は出さない。無ければ長い窓を先に（大きいカード）、次に provider 順。
    `provider_windows` (config providers.<p>.windows) があれば、各サービスその窓
    key だけを表示する (空集合 = 全部)。両方あれば両方を満たす窓だけ出す。
    `sleep` (config pacing.sleep) があれば、skip に入っていないサービスの
    ペース判定を「起きている時間」で行う。advice = "bedtime" なら、寝る時刻が
    締切のときに備えて Pace.bedtime_at も載せる。
    `floor_percent` (config routing.floor_percent) は 30 日枠基準の表示に寄せない
    短期窓の残りの下限 (_rebase_short_pace)。
    内訳窓 (part_of 付き) は自分の key/id ではなく「親窓が残るかどうか」で
    残り、並び順も親窓の直後に合わせる。"""
    if pace_for is None:
        def pace_for(window: Window, usage: ProviderUsage) -> Pace:
            return _window_pace(window, usage, history, now, early_tolerance,
                                end_tolerance, sleep)

    pos = {wid: i for i, wid in enumerate(order)} if order else None
    cards: List[Tuple[tuple, Card]] = []
    for u in usages:
        if u.slots is not None:
            # ローカル LLM サーバーは窓 (残量 %) ではなく並列枠 1 枚のカード。
            # 失敗時は slots が None になり、下のエラーカードに渡る。
            cards.append(((1, PROVIDER_ORDER.get(u.provider, 9), u.provider), (u, None)))
            continue
        if u.error and not u.windows:
            if (u.error in translations("providers.no_credentials") or
                    (u.provider in gate.NON_ROUTING_PROVIDERS
                     and u.error in translations("providers.api_key_not_set"))):
                continue  # the service isn't set up on this Mac; nothing to warn about
            cards.append(((1, PROVIDER_ORDER.get(u.provider, 9), ""), (u, None)))
            continue
        if u.balances and not u.windows and not u.error:
            cards.append(((1, PROVIDER_ORDER.get(u.provider, 9), ""), (u, None)))
        allowed = provider_windows.get(u.provider) if provider_windows else None
        for w in u.windows:
            parent = None
            if w.part_of is not None:
                # 親窓 (同じサービスの独立した窓で key が一致するもの)
                parent = next((p for p in u.windows
                               if p.part_of is None and p.key == w.part_of), None)
                if parent is None:
                    continue  # 親が無い内訳は出せない
            sort_w = parent if parent is not None else w
            if sort_w.id in ROUTING_ONLY_WINDOWS and (pos is None or sort_w.id not in pos):
                continue  # 判定専用の窓 (devin:free など) は名指ししない限り表示しない
            if allowed and sort_w.key not in allowed:
                continue  # providers.<p>.windows のフィルタ (表示時に適用)
            if pos is not None and sort_w.id not in pos:
                continue
            pace = _rebase_short_pace(pace_for(w, u), u, lambda b: pace_for(b, u),
                                      floor_percent)
            after = 0 if parent is None else 1  # 内訳は親の直後
            if pos is not None:
                key = (0, pos[sort_w.id], after)
            else:
                long_first = 0 if sort_w.length >= timedelta(days=1) else 1
                key = (long_first, PROVIDER_ORDER.get(u.provider, 9), sort_w.key, after)
            cards.append((key, (u, pace)))
    cards.sort(key=lambda c: c[0])
    return [c for _, c in cards]


def all_window_paces(usages: List[ProviderUsage], history: History, now: datetime,
                     early_tolerance: float = 10.0, end_tolerance: float = 2.0,
                     sleep: Optional[Sleep] = None, *,
                     pace_for: Optional[Callable[[Window, ProviderUsage], Pace]] = None) -> List[Card]:
    """表示フィルタ (display.windows / --only / providers.<p>.windows) をかけずに、
    取得できた全 provider の全窓 (内訳窓 part_of 付きを含む) のペース判定を返す。
    status.json のトップレベル "windows" の材料 (gate の判定はこれを読む)。"""
    if pace_for is None:
        return [(u, _window_pace(w, u, history, now, early_tolerance, end_tolerance, sleep))
                for u in usages for w in u.windows]
    return [(u, pace_for(w, u)) for u in usages for w in u.windows]


def _rolled_usage(usage: ProviderUsage, now: datetime) -> ProviderUsage:
    """usage の窓のうちリセット時刻を過ぎたものをリセット済みにする (Window.rolled_over)。

    再ログイン待ち・未設定の失敗中は、前回値が今の期間のものか分からないので
    リセット時刻を過ぎていても使用 0% に繰り越さない。"""
    if usage.stale_error and usage.error_kind in ("relogin", "unconfigured"):
        return usage
    windows = [w.rolled_over(now) for w in usage.windows]
    if all(a is b for a, b in zip(windows, usage.windows)):
        return usage
    return replace(usage, windows=windows)


def _last_good_expired(usage: ProviderUsage, now: datetime) -> bool:
    """前回の成功値の窓がすべてリセット時刻を過ぎているか (窓なしも True)。"""
    return all(w.resets_at is not None and w.resets_at <= now
               for w in usage.windows)


def _track_claude_short_window(usage: ProviderUsage,
                               previous: Optional[ProviderUsage]) -> ProviderUsage:
    """5h を実測できない間、同じログインで最後に 5h があると分かった時刻を引き継ぐ。

    空ではない 5h (reset だけある・値が崩れている) は、今もある窓として今回の時刻にする。"""
    if (usage.provider.partition("@")[0] != "claude"
            or any(w.key == "5h" for w in usage.windows)):
        return usage
    if "5h" in usage.missing_windows and "5h" not in usage.blank_windows:
        return replace(usage, short_measured_at=usage.fetched_at)
    if previous is None:
        return usage
    # reset だけ分かっていた 5h も見る (short_measured_at の無い、以前の版の前回値のため)
    present = (any(w.key == "5h" for w in previous.windows)
               or previous.missing_windows.get("5h") is not None)
    measured = previous.fetched_at if present else previous.short_measured_at
    return replace(usage, short_measured_at=measured) if measured is not None else usage


def _drop_absent_claude_window(usage: ProviderUsage, history: History,
                               now: datetime) -> ProviderUsage:
    """空の 5h を、契約に無い窓として missing_windows から外す。

    同じ取得で週間枠を実測できていて、直近 1 週間に 5h が無かったと、前回の成功値と
    履歴の両方で確かめられたときだけ。
    最近まで使えていた 5h が空になったときや、履歴を読めない・保持期間が 1 週間に
    満たないときは、欠損として判定を止めたままにする。"""
    if "5h" not in usage.blank_windows or all(w.key != "weekly" for w in usage.windows):
        return usage
    since = now - timedelta(days=7)
    samples = history.samples(usage.provider + ":5h")
    if (history.read_error is not None or history.retention_days < 7
            or (samples and samples[-1].at > since)
            or (usage.short_measured_at is not None and usage.short_measured_at > since)):
        return usage
    return replace(usage, missing_windows={
        key: reset for key, reset in usage.missing_windows.items() if key != "5h"})


def _preserve_claude_exhaustion(usage: ProviderUsage, previous: Optional[ProviderUsage],
                                now: datetime) -> ProviderUsage:
    """同じ契約で利用率が取れない間だけ、実測した枯渇の期限を引き継ぐ。"""
    if (usage.provider.partition("@")[0] != "claude" or previous is None
            or previous.name != usage.name):
        return usage
    old_resets = dict(previous.exhausted_window_resets)
    old_resets.update({w.key: w.resets_at for w in previous.windows
                       if w.key in CLAUDE_BASE_WINDOW_KEYS and w.used_percent >= 100
                       and not w.reset_estimated and w.resets_at is not None})
    measured = {w.key for w in usage.windows}
    held = {key: reset for key, reset in old_resets.items()
            if key not in measured and reset > now
            and usage.missing_windows.get(key) in (None, reset)}
    return replace(usage, exhausted_window_resets=held) if held else usage


def _saved_backoff(path: Path, now: datetime) -> Dict[str, Tuple[datetime, int]]:
    """現在も有効な rate-limit.json の待ち時刻と回数を読む。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    active = {}
    for pid, entry in data.items():
        if not isinstance(entry, dict):
            continue
        try:
            until = _parse_iso(entry.get("until"))
        except OverflowError:
            continue
        if until is None or until <= now:
            continue
        count = entry.get("count")
        # 時計の巻き戻しや手書きの値があっても保存時の上限までに抑える。
        active[pid] = (min(until, now + BACKOFF_MAX),
                       count if isinstance(count, int) and count >= 1 else 1)
    return active


class Poller:
    def __init__(self, history: History, enabled: Optional[Set[str]] = None,
                 last_good_path: Optional[Path] = None, record: bool = True,
                 local: Optional[Dict[str, Any]] = None,
                 backoff_path: Optional[Path] = None,
                 accounts: Optional[Dict[str, ApiAccount]] = None,
                 status_path: Optional[Path] = None,
                 kimicode_region: Optional[str] = None):
        self.history = history
        self.boundary_usages: List[ProviderUsage] = []  # 表示用推定を適用する前の取得結果
        self.enabled = enabled  # None なら全部、集合ならその provider だけ取得
        self.accounts = dict(accounts or {})
        self.kimicode_region = kimicode_region
        # ローカル LLM サーバー ([providers.local.<名前>] の {名前: 設定})。
        # REGISTRY とは別経路で毎回 /metrics を読む (last-good を使わない)。
        self.local: Dict[str, Any] = dict(local) if local else {}
        # record=False で読み取り専用にする (last-good.json / history.jsonl /
        # periods.jsonl に書かない。`pick` など、走行中の run と書き込みを
        # 重ねたくない 1 回きりの計算用)。
        self.record = record
        self.last_good: Dict[str, ProviderUsage] = {}
        # 最後に取得できた利用量を last-good.json に永続化する (規定は history
        # と同じディレクトリ)。再起動後も経過時間に関係なく表示に使う。
        path = Path(last_good_path) if last_good_path is not None \
            else history.path.with_name("last-good.json")
        self.store = LastGood(path)
        self.last_good.update(self.store.data)
        # HTTP 429 バックオフ: provider ごとの次回取得可能時刻と連続 429 回数、
        # 代わりに表示する直近の 429 エラー。次回時刻と回数は rate-limit.json
        # (既定は last-good.json と同じディレクトリ = DATA_DIR) に永続化し、
        # 常駐が起き直しても待ちを守る (壊れた・期限切れのファイルは無視)。
        self._backoff_path = Path(backoff_path) if backoff_path is not None \
            else history.path.with_name("rate-limit.json")
        self._next_attempt: Dict[str, datetime] = {}
        self._rate_limited: Dict[str, int] = {}
        self._last_429: Dict[str, ProviderUsage] = {}
        self._local_backoff: Set[str] = set()
        self._backoff_caps: Dict[str, Tuple[datetime, datetime]] = {}
        self._failure_since: Dict[str, datetime] = {}
        self._last_failure_attempt: Dict[str, datetime] = {}
        self._auto_refresh_since: Dict[str, datetime] = {}
        # 429 以外の一時障害 (network error 等) の短期再試行予定と試行回数。
        self._transient_retry_at: Dict[str, datetime] = {}
        self._transient_attempts: Dict[str, int] = {}
        self.last_retried_boundary: List[ProviderUsage] = []
        # 最後にログ出力した失敗理由の公開文言 (provider ごと)。同じ失敗が
        # 続く間の毎周回の log.warning を抑え、変わったときだけ出す。
        self._last_logged_error: Dict[str, str] = {}
        self._load_failure_state(status_path)
        self._load_backoff()

    def _load_failure_state(self, status_path: Optional[Path]) -> None:
        """既存 status.json から継続中の失敗開始時刻を引き継ぐ。

        エンジン再起動で failed_at が進むと、macOS アプリ側では同じ失敗を別の
        失敗として再通知してしまう。失敗中に書いた直近の status.json だけを見て、
        成功へ戻ったことが分かる古い値は使わない。
        """
        if status_path is None:
            return
        try:
            with status_path.open(encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return
        fetches = payload.get("provider_fetches") if isinstance(payload, dict) else None
        if not isinstance(fetches, dict):
            return
        for pid, entry in fetches.items():
            if not isinstance(pid, str) or not isinstance(entry, dict):
                continue
            error = entry.get("error") or entry.get("stale_error")
            if not error:
                continue
            started = _parse_iso(entry.get("failed_at"))
            attempt = _parse_iso(entry.get("last_attempt_at"))
            last_good = self.last_good.get(pid)
            if (attempt is not None and last_good is not None
                    and last_good.fetched_at is not None and last_good.fetched_at > attempt):
                continue
            if started is not None:
                self._failure_since[pid] = started
            if attempt is not None:
                self._last_failure_attempt[pid] = attempt
            refresh_started = _parse_iso(entry.get("auto_refresh_started_at"))
            if refresh_started is not None and is_auto_refresh_message(error):
                self._auto_refresh_since[pid] = refresh_started

    def _track_failure(self, usage: ProviderUsage, now: datetime) -> ProviderUsage:
        pid = usage.provider
        if not usage.error:
            self._failure_since.pop(pid, None)
            self._last_failure_attempt.pop(pid, None)
            self._auto_refresh_since.pop(pid, None)
            return usage
        attempt = usage.fetched_at or now
        self._last_failure_attempt[pid] = attempt
        since = self._failure_since.setdefault(pid, attempt)
        if is_auto_refresh_message(usage.error):
            self._auto_refresh_since.setdefault(pid, attempt)
        else:
            self._auto_refresh_since.pop(pid, None)
        return replace(usage, failed_at=since, last_attempt_at=attempt,
                       auto_refresh_started_at=self._auto_refresh_since.get(pid))

    # ------------------------------------------------------- 429 backoff

    def _load_backoff(self) -> None:
        """保存済みのバックオフ状態を復元する。壊れた・期限切れのファイルは無視。"""
        for pid, (until, count) in _saved_backoff(
                self._backoff_path, datetime.now(timezone.utc)).items():
            self._next_attempt[pid] = until
            self._rate_limited[pid] = count

    def _save_backoff(
        self, pid: str, now: datetime, usage: Optional[ProviderUsage] = None,
    ) -> Tuple[Optional[datetime], int]:
        """Merge one provider with the latest file and return its resulting wait."""
        local = (self._next_attempt.get(pid), self._rate_limited.get(pid, 0))
        if not self.record:
            self._local_backoff.add(pid)
            return self._update_backoff(local, now, usage)
        updated = None
        try:
            with file_lock(self._backoff_path):
                saved = self._read_backoff_file()
                current = self._backoff_entry(saved.get(pid))
                previous = current
                if pid in self._local_backoff or local[0] is None:
                    if current[0] is None or (local[0] is not None and local[0] > current[0]):
                        previous = local
                updated = self._update_backoff(previous, now, usage)
                until, count = updated
                if updated != current:
                    if until is None:
                        saved.pop(pid, None)
                    else:
                        saved[pid] = {"until": until.isoformat(), "count": count}
                    payload = (json.dumps(saved, ensure_ascii=False) + "\n").encode("utf-8")
                    atomic_write(self._backoff_path, lambda handle: handle.write(payload),
                                 mode=private_mode(self._backoff_path))
            self._local_backoff.discard(pid)
            return updated
        except OSError as exc:
            log.warning("rate-limit.json を更新できません: %s", exc)
            self._local_backoff.add(pid)
            return updated if updated is not None else self._update_backoff(local, now, usage)

    def _read_backoff_file(self) -> Dict[str, Any]:
        try:
            saved = json.loads(self._backoff_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}
        return saved if isinstance(saved, dict) else {}

    @staticmethod
    def _backoff_entry(entry: Any) -> Tuple[Optional[datetime], int]:
        if isinstance(entry, dict):
            try:
                until = _parse_iso(entry.get("until"))
            except OverflowError:
                until = None
            if until is not None:
                count = entry.get("count")
                return until, count if isinstance(count, int) and count >= 1 else 1
        return None, 0

    def _backing_off(self, pid: str, now: datetime) -> bool:
        # Atomic replacement gives a complete snapshot. A request that has
        # already started in another process cannot be stopped by this check.
        until = self._next_attempt.get(pid)
        try:
            saved, count = self._backoff_entry(self._read_backoff_file().get(pid))
        except OSError as exc:
            log.warning("rate-limit.json を読めません: %s", exc)
            return until is not None and now < until
        # Apply the cap once for this deadline. Re-reading a hand-edited
        # deadline each poll must not keep postponing the end of the wait.
        raw, capped = self._backoff_caps.get(pid, (None, None))
        if saved is not None and saved == raw:
            saved = capped
        elif saved is not None and saved > now + BACKOFF_MAX:
            self._backoff_caps[pid] = saved, now + BACKOFF_MAX
            saved = now + BACKOFF_MAX
        else:
            self._backoff_caps.pop(pid, None)
        if (pid in self._local_backoff and until is not None
                and (saved is None or saved < until)):
            return now < until
        if saved is None:
            self._next_attempt.pop(pid, None)
            self._rate_limited.pop(pid, None)
            self._last_429.pop(pid, None)
            return False
        self._next_attempt[pid], self._rate_limited[pid] = saved, count
        return now < saved

    def _clear_backoff(self, pid: str, now: datetime) -> None:
        until, count = self._save_backoff(pid, now)
        if until is None:
            self._next_attempt.pop(pid, None)
            self._rate_limited.pop(pid, None)
            self._last_429.pop(pid, None)
        else:
            self._next_attempt[pid], self._rate_limited[pid] = until, count

    @staticmethod
    def _update_backoff(previous: Tuple[Optional[datetime], int], now: datetime,
                        usage: Optional[ProviderUsage]) -> Tuple[Optional[datetime], int]:
        until, count = previous
        if usage is None:
            # Clear only a wait that had expired when this request started.
            return previous if until is not None and until > now else (None, 0)
        count += 1
        max_seconds = BACKOFF_MAX.total_seconds()
        if usage.retry_after is not None and usage.retry_after > 0:
            delay_seconds = max(BACKOFF_MIN.total_seconds(),
                                min(usage.retry_after, max_seconds))
        else:
            delay_seconds = BACKOFF_BASE.total_seconds()
            remaining = count - 1
            while remaining and delay_seconds < max_seconds:
                delay_seconds = min(delay_seconds * 2, max_seconds)
                remaining -= 1
        deadline = now + timedelta(seconds=delay_seconds)
        return max(until, deadline) if until is not None else deadline, count

    def _start_backoff(self, usage: ProviderUsage, now: datetime) -> None:
        """429 を受けたら Retry-After (または倍々) で次回取得を延期する。"""
        pid = usage.provider
        until, count = self._save_backoff(pid, now, usage)
        assert until is not None
        self._next_attempt[pid], self._rate_limited[pid] = until, count
        self._last_429[pid] = usage
        minutes = max(1, round((until - now).total_seconds() / 60))
        log.warning("%s: HTTP 429、%d 分後に再取得します", pid, minutes)

    def _same_scope_last_good(self, pid: str,
                              account_scope: Optional[str]) -> Optional[ProviderUsage]:
        """Match a previous value to the current login."""
        if account_scope is None and (pid in self.accounts or providers.REGISTRY[pid].needs_key):
            return None  # A missing key fingerprint cannot match a legacy entry.
        good = self.last_good.get(pid)
        return good if good is not None and good.account_scope == account_scope else None

    def _deferred_usage(self, pid: str) -> ProviderUsage:
        """バックオフ中は同じアカウントの前回値か、429 エラーを返す。"""
        err = self._last_429.get(pid)
        if pid in self.accounts or providers.REGISTRY[pid].needs_key:
            # 鍵は読み直さず、このプロセスが 429 を受けた取得時の識別子を使う。
            scope = err.account_scope if err is not None else None
        else:
            scope = providers.local_account_scope(pid)
        good = self._same_scope_last_good(pid, scope)
        if err is not None and err.account_scope != scope:
            err = None
        since = self._failure_since.get(pid)
        attempt = self._last_failure_attempt.get(pid)
        if good is not None:
            return replace(good, stale_error="HTTP 429", error_kind="transient",
                           retry_after=err.retry_after if err else None,
                           failed_at=since, last_attempt_at=attempt)
        if err is not None:
            return err
        entry = self.accounts.get(pid)
        provider = providers.account_provider(entry) if entry else providers.REGISTRY[pid]
        return ProviderUsage(pid, provider.name, [], "HTTP 429",
                             fetched_at=attempt, error_kind="transient",
                             failed_at=since, last_attempt_at=attempt, account_scope=scope)

    # -------------------------------------------------------------- fetch

    def _active_order(self) -> List[str]:
        """現在有効な provider ID を REGISTRY + 追加アカウント順で返す。"""
        enabled = set(self.enabled) if self.enabled is not None else None
        return [pid for pid in (*providers.REGISTRY,
                                *(a.id for a in self.accounts.values() if a.enabled))
                if (enabled is None or pid in enabled)
                and (pid != "kimicode" or self.kimicode_region is not None)]

    def _fetch_options(self) -> Dict[str, Any]:
        options: Dict[str, Any] = {"accounts": self.accounts} if self.accounts else {}
        if self.kimicode_region is not None:
            options["kimicode_region"] = self.kimicode_region
        return options

    @staticmethod
    def _is_transient_retryable(error: Optional[str], error_kind: Optional[str]) -> bool:
        """429 以外かつ自動更新中ではない一時障害なら True。"""
        return (bool(error) and error != "HTTP 429"
                and error_kind == "transient"
                and not is_auto_refresh_message(error))

    def _record_transient_retry(self, pid: str, error: Optional[str],
                                error_kind: Optional[str], now: datetime,
                                *, from_retry: bool) -> None:
        """一時障害の短期再試行予定を更新する (成功・非一時障害でリセット)。

        通常取得 (from_retry=False) の失敗は初回だけ短期再試行を開始し、進行中や
        上限到達済みの予定・回数を上書きしない。短期再試行 (from_retry=True) の
        失敗で段階的に間隔を延ばし、上限回数に達したら予定を外す。
        """
        if self._is_transient_retryable(error, error_kind):
            attempt = self._transient_attempts.get(pid, 0)
            if not from_retry:
                if attempt == 0:
                    self._transient_attempts[pid] = 1
                    self._transient_retry_at[pid] = now + TRANSIENT_RETRY_DELAYS[0]
            elif attempt < len(TRANSIENT_RETRY_DELAYS):
                self._transient_attempts[pid] = attempt + 1
                self._transient_retry_at[pid] = now + TRANSIENT_RETRY_DELAYS[attempt]
            else:
                self._transient_retry_at.pop(pid, None)
        else:
            self._transient_retry_at.pop(pid, None)
            self._transient_attempts.pop(pid, None)

    def next_transient_retry(self) -> Optional[datetime]:
        """現在有効な provider のうち最も早い短期再試行の予定時刻。無ければ None。"""
        active = set(self._active_order())
        times = [at for pid, at in self._transient_retry_at.items() if pid in active]
        return min(times) if times else None

    def due_transient_retries(self, now: datetime) -> Set[str]:
        """期限が来た短期再試行対象の provider ID 集合。"""
        active = set(self._active_order())
        return {pid for pid, at in self._transient_retry_at.items()
                if pid in active and at <= now}

    def _apply_fetched(self, pid: str, u: ProviderUsage, now: datetime,
                       history_windows: list, *, from_retry: bool) -> Tuple[ProviderUsage, bool]:
        """取得 1 件の結果にエラー処理・last-good・履歴収集・再試行判定を適用する。"""
        prev = self._same_scope_last_good(pid, u.account_scope)
        if u.stale_error and not u.error:
            # 表示用の補足値を成功履歴に保存したり、再取得の待機を解いたりしない。
            self._record_transient_retry(pid, u.stale_error, u.error_kind, now, from_retry=from_retry)
            return _preserve_claude_exhaustion(u, prev, now), False
        u = self._track_failure(u, now)
        raw_error, raw_kind = u.error, u.error_kind
        record_history = False
        if u.error:
            if u.error == "HTTP 429":
                self._start_backoff(u, now)  # 警告は 1 回だけこちらで出す
                self._last_logged_error[pid] = "HTTP 429"
            else:
                self._clear_backoff(pid, now)
                public_msg = public_error(u.error, u.error_kind)[0]
                if self._last_logged_error.get(pid) != public_msg:
                    log.warning("%s: %s", u.provider, public_msg)
                    self._last_logged_error[pid] = public_msg
            if (prev is not None
                    and u.error_kind in ("relogin", "unconfigured")
                    and _last_good_expired(prev, now)):
                # 古い前回値はすべて前の期間のもので、今の残量の根拠にならない。
                # 0% に繰り越して見せる代わりに、失敗 (要ログイン等) のカードにする。
                prev = None
            if prev is not None:
                # 失敗中も最後の成功データを表示し続ける (経過時間は問わない)。
                # この周回の失敗情報を添える。保存済みの last_good 本体は成功値のまま。
                u = replace(prev, stale_error=u.error, error_kind=u.error_kind,
                            retry_after=u.retry_after, failed_at=u.failed_at,
                            last_attempt_at=u.last_attempt_at,
                            auto_refresh_started_at=u.auto_refresh_started_at)
        else:
            self._clear_backoff(pid, now)
            if self._last_logged_error.pop(pid, None) is not None:
                log.info("%s: recovered", u.provider)
            u = _drop_absent_claude_window(_track_claude_short_window(u, prev), self.history, now)
            u = _preserve_claude_exhaustion(u, prev, now)
            self.last_good[u.provider] = u
            if self.record:
                reused = (prev.windows if pid == "claude" and prev is not None
                          and u.fetched_at is not None and u.fetched_at == prev.fetched_at else ())
                self.store.set(u)
                self.last_good.update(self.store.data)
                record_history = True
                # 内訳窓 (part_of 付き) は親窓の表示の一部なので履歴は取らない。
                # 判定専用の窓 (devin:free / opencode:free) もペースの材料ではないので取らない
                history_windows.extend(w for w in u.windows if w.part_of is None
                                       and w.id not in ROUTING_ONLY_WINDOWS and w not in reused)
        self._record_transient_retry(pid, raw_error, raw_kind, now, from_retry=from_retry)
        return u, record_history

    @staticmethod
    def _merge_usages(current: List[ProviderUsage],
                      updated: Dict[str, ProviderUsage]) -> List[ProviderUsage]:
        merged = [updated.get(u.provider, u) for u in current]
        existing = {u.provider for u in current}
        for pid, usage in updated.items():
            if pid not in existing:
                merged.append(usage)
        return merged

    def fetch(self, now: datetime) -> List[ProviderUsage]:
        fetch_enabled: Optional[Set[str]] = \
            set(self.enabled) if self.enabled is not None else None
        # fetch_all と同じ順序 (REGISTRY 順) を保つため、枠を先に計算する。
        order = self._active_order()
        deferred: Dict[str, ProviderUsage] = {}
        active: Set[str] = set()
        for pid in order:
            if self._backing_off(pid, now):
                deferred[pid] = self._deferred_usage(pid)
                self._transient_retry_at.pop(pid, None)
                self._transient_attempts.pop(pid, None)
                log.debug("%s: HTTP 429 のバックオフ中のため取得をスキップ", pid)
            else:
                active.add(pid)
        if deferred:
            # バックオフ中のサービスは取りに行かない (enabled を絞る)。
            fetch_enabled = active
        fetched = providers.fetch_all(now, enabled=fetch_enabled, **self._fetch_options())
        by_pid = {u.provider: u for u in fetched}
        result: List[ProviderUsage] = []
        history_windows = []
        record_history = False
        for pid in order:
            if pid in deferred:
                result.append(deferred[pid])
                continue
            u = by_pid.get(pid)
            if u is None:
                continue
            u, recorded = self._apply_fetched(pid, u, now, history_windows, from_retry=False)
            record_history = record_history or recorded
            result.append(u)
        if record_history:
            self.history.record(history_windows, now)
        # Devin / OpenCode の無料枠の利用制限の窓 (devin:free / opencode:free) は
        # API ではなくローカルのファイル由来なので、取得失敗で前回値 (last-good) を
        # 出すときも毎回今のファイルから作り直す (延びた戻る時刻・明けた制限をすぐ反映する)
        result = [providers.opencode.with_free_limit(u, now) for u in result]
        result = [providers.devin.with_free_limit(u, now) for u in result]
        # リセット時刻を過ぎた窓はリセット済みとして返す (保存済みの last-good・
        # 履歴は API の値のまま)。API が古い期間を返し続けても上限超過にしない。
        self.boundary_usages = list(result)
        result = [_rolled_usage(u, now) for u in result]
        if self.local:
            # ローカル LLM サーバーは last-good (通信失敗時の前回値) を使わず、
            # 今の状態または失敗をそのまま返す。空きは分単位で変わるため。
            local = self.fetch_local(now)
            self.boundary_usages.extend(local)
            result.extend(local)
        return result

    def retry_transient(self, now: datetime,
                        usages: List[ProviderUsage]) -> List[ProviderUsage]:
        """期限が来た一時障害 provider だけを取り直し、usages と boundary_usages を更新する。"""
        self.last_retried_boundary = []
        due = self.due_transient_retries(now)
        targets: Set[str] = set()
        for pid in due:
            if self._backing_off(pid, now):
                self._transient_retry_at.pop(pid, None)
                self._transient_attempts.pop(pid, None)
            else:
                targets.add(pid)
        if not targets:
            return list(usages)
        fetched = providers.fetch_all(now, enabled=targets, **self._fetch_options())
        by_pid = {u.provider: u for u in fetched}
        history_windows = []
        record_history = False
        updated_boundary: Dict[str, ProviderUsage] = {}
        updated_rolled: Dict[str, ProviderUsage] = {}
        for pid in targets:
            u = by_pid.get(pid)
            if u is None:
                self._transient_retry_at.pop(pid, None)
                continue
            u, recorded = self._apply_fetched(pid, u, now, history_windows, from_retry=True)
            record_history = record_history or recorded
            u = providers.opencode.with_free_limit(u, now)
            u = providers.devin.with_free_limit(u, now)
            updated_boundary[pid] = u
            updated_rolled[pid] = _rolled_usage(u, now)
        if record_history:
            self.history.record(history_windows, now)
        if not updated_boundary:
            return list(usages)
        self.last_retried_boundary = list(updated_boundary.values())
        self.boundary_usages = self._merge_usages(self.boundary_usages, updated_boundary)
        return self._merge_usages(usages, updated_rolled)

    def fetch_local(self, now: datetime) -> List[ProviderUsage]:
        """ローカル LLM サーバーの並列枠だけを取得する ([providers.local] が
        無ければ空)。run ループが他のサービスと別に LOCAL_REFRESH 秒ごとに呼ぶ。"""
        if not self.local:
            return []
        return [self._track_failure(usage, now)
                for usage in providers.local.fetch_all(self.local, now)]


def _open_screen():
    from turzx import Screen
    try:
        return Screen()
    except RuntimeError as exc:
        log.warning("%s", exc)
        return None


def _send(img, screen) -> bool:
    try:
        if screen.show(img):
            return True
        log.warning("screen did not accept the frame")
    except Exception as exc:  # USB unplugged mid-run, etc.
        log.warning("screen error: %s", exc)
    return False


def _output(img, screen, out: Optional[Path]) -> object:
    """フレームを送り、使い続ける screen を返す (使えなければ None)。

    長いスリープのあとなどで USB 機器がつなぎ直されると、古いハンドルは
    ENODEV で失敗し続ける (turingscreencli は例外を出さず False を返す)。
    送れなかったら機器を開き直して 1 回だけ送り直す。新しく開いた screen を
    返すので、呼び出し側は screen の入れ替わりを見て明るさを設定し直すこと。
    """
    if out:
        img.save(out)
    if screen is None or _send(img, screen):
        return screen
    try:
        import usb.util
        usb.util.dispose_resources(screen.dev)
    except Exception:
        pass
    screen = _open_screen()
    if screen is None:
        return None
    log.info("画面を開き直しました")
    return screen if _send(img, screen) else None


class _DaemonOutput:
    def __init__(self):
        self.failed = False

    def send(self, img, screen, out: Optional[Path]) -> object:
        if out:
            try:
                img.save(out)
            except Exception as exc:  # 補助処理の障害では送画を続ける
                if not self.failed:
                    log.warning(t("cli.daemon_failure.image", path=out, error=exc))
                self.failed = True
            else:
                if self.failed:
                    log.warning(t("cli.daemon_failure.image_recovered", path=out))
                self.failed = False
        return _output(img, screen, None)


def _output_daemon(img, screen, out: Optional[Path]) -> object:
    return _DaemonOutput().send(img, screen, out)


def _watch_retry_delay(failures: int) -> int:
    return min(10 * (2 ** min(max(failures - 1, 0), 8)), 1800)


class _SleepWatchRetry:
    def __init__(self, on_sleep, on_wake):
        self.on_sleep, self.on_wake = on_sleep, on_wake
        self.failed = False
        self.failures = 0
        self.next_attempt = 0.0

    def check(self):
        if self.failed and time.monotonic() < self.next_attempt:
            return
        try:
            start = macpower.retry_watch if self.failed else macpower.start_watch
            ok = bool(start(self.on_sleep, self.on_wake))
        except Exception as exc:
            if not self.failed:
                log.warning(t("cli.daemon_failure.watch_error", error=exc))
            ok = False
        if not ok and not self.failed:
            log.warning(t("cli.daemon_failure.watch"))
        elif ok and self.failed:
            log.warning(t("cli.daemon_failure.watch_recovered"))
        self.failed = not ok
        if ok:
            self.failures = 0
            self.next_attempt = 0.0
        else:
            self.failures += 1
            self.next_attempt = time.monotonic() + _watch_retry_delay(self.failures)


def _read_status_json(path: Path) -> Optional[dict]:
    """前回の status.json を通常ファイルのときだけ読む。

    FIFO・ソケット・シンボリックリンクは開かない。open を O_NONBLOCK /
    O_NOFOLLOW 付きで行い、lstat と fstat の両方で通常ファイルを確かめるので、
    status.json のパスが通常ファイルでなくても run ループは blocking open で
    止まらない。
    """
    try:
        before = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        try:
            info = os.fstat(fd)
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode) \
                or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
            return None
        try:
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                data = json.load(handle)
        except (OSError, ValueError, RecursionError):
            return None
        return data if isinstance(data, dict) else None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _write_app_files(cfg: Config, cards: List[Card], usages: List[ProviderUsage],
                     now: datetime, img, layout=None, recommendation=None,
                     all_windows: Optional[List[Card]] = None, offset=(0, 0),
                     service_status: Optional[List[Dict[str, Any]]] = None,
                     hook_runner: Optional[HookRunner] = None,
                     burn: Optional[Dict[str, Any]] = None,
                     recommendation_mode: Optional[dict] = None,
                     refresh_handled_at: Optional[datetime] = None) -> None:
    """status.json と frame.png を書く (app 連携用、docs/app-contract.md)。
    書けなくても run は止めない。layout は render に渡した配置 (None = 自動配置)、
    recommendation は recommend.recommend の返り値 (None = 推奨なし)、
    all_windows は表示フィルタ前の全窓 (status.json の "windows" の材料)。
    service_status は公式 status 源の状態 (情報提供のみ、None ならキー省略)。
    burn は使い切りモードのスナップショット (None ならここで読む)。"""
    off = None
    previous = None
    old_status = None
    if cfg.routing.enabled:
        if burn is None:
            try:
                burn = gate.load_burn(gate.BURN_PATH, now)
            except Exception as exc:  # routing の失敗で常駐 run は落とさない
                log.warning("routing: %s", exc)
                burn = None
        try:
            off = gate.load_off(gate.OFF_PATH)
        except Exception as exc:
            log.warning("routing off: %s", exc)
            off = None
    if cfg.routing.enabled or (hook_runner is not None and cfg.hooks.enabled):
        loaded_status = _read_status_json(STATUS_PATH)
        if loaded_status is not None:
            old_status = loaded_status
            if cfg.routing.enabled:
                previous = loaded_status.get("routing")
        # 初回・読めない既存ファイル・通常ファイルでないパスは前回状態なし
    desktop_layout = _render_layout(cfg, cards, panels=cfg.desktop.panels)
    try:
        payload = build_status(cfg, cards, usages, now, layout=layout, desktop_layout=desktop_layout,
                               recommendation=recommendation, all_windows=all_windows,
                               burn=burn, previous=previous, off=off,
                               service_status=service_status)
        payload["refresh_handled_at"] = (refresh_handled_at.isoformat(timespec="microseconds")
                                         if refresh_handled_at is not None else None)
        if recommendation_mode is not None:
            payload["recommendation_mode"] = recommendation_mode
        write_status(payload)
    except Exception as exc:  # noqa: BLE001 - 値の異常 (NaN 等) でも常駐は止めない
        log.warning("status.json を書けません: %s", exc)
    else:
        if hook_runner is not None:
            try:
                hook_runner.handle_status(cfg, old_status, payload, now)
            except Exception as exc:  # noqa: BLE001 - hook の失敗で常駐は止めない
                log.warning("外部フックを評価できません: %s", exc)
    if img is not None:
        try:
            write_frame(img)
        except OSError as exc:
            log.warning("frame.png を書けません: %s", exc)
        else:
            try:
                from .render import render_desktop
                desktop_frame.update(lambda width: render_desktop(
                    cards, now, columns=cfg.desktop.columns, target_width=width,
                    gauge=cfg.display.gauge, colors=_brand_colors(cfg), layout=desktop_layout,
                    recommendation=recommendation.text if recommendation else None,
                    percent_colors=cfg.display.percent_colors,
                    separator=cfg.display.separator or default_separator(),
                    week_start=cfg.display.week_start,
                    monitor_only=_monitor_providers(cfg, {pu.provider for pu, _ in cards}),
                    credit_in_use=_credit_in_use(cfg, cards), service_status=service_status,
                    burn_mode=_burn_providers(cfg, now, burn=burn or {},
                                              available={pu.provider for pu, _ in cards})))
            except Exception as exc:
                log.warning("desktop.png を更新できません: %s", exc)


def _monitor_providers(cfg: Config, available=None, off=None) -> frozenset:
    """振り分けで「監視のみ」にした provider 名 (routing 無効・読めないときは空)。
    「今使う先」から外し、カードに「監視のみ」を出すのに使う。
    自動で監視のみの provider (Muse) は routing 無効でも常に入る。"""
    try:
        if off is None and cfg.routing.enabled:
            off = gate.load_off(gate.OFF_PATH)
        return frozenset(gate.off_providers(cfg.routing, off, available))
    except Exception as exc:  # routing の失敗で表示・常駐は落とさない
        log.warning("routing: %s", exc)
        return frozenset()


def _burn_providers(cfg: Config, now: datetime,
                    burn: Optional[Dict[str, Any]] = None, available=None) -> frozenset:
    """使い切りモードのワーカーに紐づく provider 名 (routing 無効・読めないときは空)。
    burn を渡したときはそのスナップショットを使い、渡さないときだけ読む。"""
    if not cfg.routing.enabled:
        return frozenset()
    try:
        if burn is None:
            burn = gate.load_burn(gate.BURN_PATH, now)
        return frozenset(gate.burn_providers(cfg.routing, burn, now=now, available=available))
    except Exception as exc:  # routing の失敗で表示・常駐は落とさない
        log.warning("routing: %s", exc)
        return frozenset()


def _credit_in_use(cfg: Config, cards) -> frozenset:
    """[routing] use_credits の provider のうち、クレジット残高があるもの。
    routing.enabled に関係なく設定があれば効かせる。失敗しても表示は変えない
    (_monitor_providers と同じ扱い)。"""
    try:
        return credit_in_use(cfg, [pu for pu, _pace in cards])
    except Exception as exc:  # routing の失敗で表示・常駐は落とさない
        log.warning("routing: %s", exc)
        return frozenset()


def _render_frame(cards: List[Card], now: datetime, cfg: Config, layout,
                  recommendation: Optional[str] = None, offset=(0, 0), scale=1.0,
                  service_status: Optional[List[Dict[str, Any]]] = None,
                  burn_mode: AbstractSet[str] = frozenset()):
    """1 フレームを描く。recommendation はヘッダに描く推奨 1 行 (F1)。
    cards が空でも配置にカレンダーパネルがあれば通常描画する
    (カレンダーは窓データを必要としない)。service_status は公式 status 源の
    状態で、該当カードに小さな障害印を添える (情報提供のみ)。"""
    if not cards and not (layout
                          and any(p.main == "calendar" for p in layout)):
        return render_error(t("cli.no_usage"), now, scale=scale)
    return render(cards, now, offset=offset, gauge=cfg.display.gauge,
                  colors=_brand_colors(cfg), layout=layout,
                  recommendation=recommendation,
                  percent_colors=cfg.display.percent_colors,
                  separator=cfg.display.separator or default_separator(),
                  week_start=cfg.display.week_start, scale=scale,
                  monitor_only=_monitor_providers(cfg, {pu.provider for pu, _ in cards}),
                  credit_in_use=_credit_in_use(cfg, cards),
                  service_status=service_status, burn_mode=burn_mode)


def _render_layout(cfg: Config, cards: Optional[List[Card]] = None, panels=None):
    """config の layout.panels を render.PanelSpec のリストに変換して返す。

    パネル未指定 (既定) なら None = render 側の自動配置。render 側がまだ
    PanelSpec を用意していない場合は None で描画する互換処理。
    subs を省略した large パネルには、自動配置 (render.auto_layout) と同じく
    同じサービスの表示中の窓を順に最大 3 件付ける。全パネルの main と明示
    subs の窓、先行パネルが自動サブに使った窓は重複しない。small パネルは
    描画側に合わせてサブなし。main = "calendar" (カレンダー) もローカル LLM
    と同じく窓を持たない 1 枚なのでサブなし (明示 subs は無視)。
    main = "" の small パネル (空き枠) はそのまま
    PanelSpec(main="", subs=[], size="small") になり、status.json でも同じ
    形で報告されて列構成を復元できる。
    """
    panels = cfg.layout.panels if panels is None else panels
    if not panels:
        return None
    try:
        from .render import PanelSpec
    except (ImportError, AttributeError):
        log.warning("render に PanelSpec がないため、配置指定を無視して自動配置で描画します")
        return None
    used: Set[str] = set()  # main と明示 subs は自動サブの対象から外す
    for p in panels:
        used.add(p.main)
        # カレンダーの subs は描画しない (下で捨てる) ので予約にも入れない:
        # 入れると他パネルの自動サブからその窓が消えてしまう。
        if p.subs is not None and p.main != "calendar":
            used.update(p.subs)
    # main の窓が今無く同じサービスの別の窓で代わりに描くパネルは、その窓が
    # メインになるので自動サブに入れない (描画側の fallback_mains と同じ割り当て)。
    try:
        from .render import _lookups, fallback_mains
    except (ImportError, AttributeError):
        pass
    else:
        for fb in fallback_mains(_lookups(cards or []), panels):
            if fb is not None:
                used.add(fb[1].window.id)
    shown = [pace.window.id for _, pace in (cards or []) if pace is not None]
    specs = []
    for p in panels:
        if not p.main:  # 空き枠 (small のみ可、config 検証済み)
            specs.append(PanelSpec(main="", subs=[], size=p.size))
            continue
        if p.main == "calendar":
            subs = []  # カレンダーは窓を持たない 1 枚: サブを付けない (明示指定も無視)
        elif p.subs is not None:
            subs = list(p.subs)[:3]  # 描画側も 3 件で切るので status.json もそろえる
        elif p.main.startswith("local:"):
            subs = []  # ローカル LLM は窓を持たないカード 1 枚: サブを付けない
        elif ":" not in p.main or p.size in ("small", "slim"):
            subs = []  # main がサービス全体 (エラーパネル) か small: 自動配置と同様サブなし
        else:
            provider = p.main.split(":", 1)[0]
            from .render import _select_subs
            subs = _select_subs([wid for wid in shown
                                 if wid.split(":", 1)[0] == provider and wid not in used])
            used.update(subs)
        specs.append(PanelSpec(main=p.main, subs=subs, size=p.size,
                               second_bar=p.second_bar,
                               second_window=p.second_window))
    return specs


def _brand_colors(cfg: Config) -> Dict[str, str]:
    """render に渡す色の上書き {provider: "#RRGGBB"}。指定のあるものだけ。
    ローカル LLM サーバーは [providers.local.<名前>].color を
    "local:<名前>" キーで渡す (render._brand_color がここを見る)。"""
    out = {name: color for name, color in cfg.providers.colors.items() if color}
    for name, entry in cfg.providers.local.items():
        if entry.color:
            out["local:" + name] = entry.color
    return out


# ------------------------------------------------------------ config helpers

def _refresh_config(cfg: Config) -> Tuple[Config, bool, str]:
    """run ループ用: 設定ファイルの更新時刻が変わっていたら読み直す。
    読み直しでエラーが出たら、前の設定のまま警告ログ。戻り値は
    (設定, 読み直したか, 表示言語)。言語が前回と違うときは呼び出し側が
    取得済みの文言 (窓ラベル・エラー文) を取り直す。"""
    if not cfg.is_stale():
        return cfg, False, current_language()
    try:
        new = load_config(cfg.path)
    except ConfigError as exc:
        log.warning("設定を再読み込みできなかったため、前の設定を使い続けます: %s", exc)
        cfg.mark_checked()
        return cfg, False, current_language()
    lang = set_language(new.display.language)  # 表示言語も設定に追従させる
    return new, True, lang


def _apply_brightness(screen, cfg: Config, applied: Optional[int]) -> Optional[int]:
    """必要なら Screen.brightness() を呼ぶ。戻り値は適用済みの明るさ。"""
    desired = brightness_for(cfg)
    if screen is None or desired == applied:
        return applied
    try:
        sent = screen.brightness(desired)
    except Exception as exc:  # USB unplugged, etc.
        log.warning("明るさを設定できません: %s", exc)
        return applied
    if not sent:  # 送信自体は成功したが画面が応答しなかった → 次の周回で再試行
        log.warning("画面に明るさを設定できませんでした (応答なし)")
        return applied
    log.info("画面の明るさを %d に設定しました", desired)
    return desired


class _ScreenGuard:
    """画面操作 (フレーム送信 / 明るさ) を run ループとシステムスリープ監視
    スレッド (macpower の on_sleep / on_wake) で直列化するロックと、
    スリープ消灯の状態。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.dimmed = False         # 黒フレーム + 明るさ 0 を送り済みか
        self.system_asleep = False  # システムスリープ報告中 (on_wake で解除)


def _sleep_screen(screen) -> bool:
    """画面を消灯する: まず明るさを 0 にし、その後に黒一色の 1920x462 を送る。

    screen へのアクセスは呼び出し側 (_ScreenGuard.lock) で直列化すること。
    明るさを 0 にできなかったら False を返す (呼び出し側は dimmed を立てない
    ので、次の周回で再試行する)。黒フレームの送信に失敗しても (USB エラーは
    _output が警告だけ出す) 明るさ 0 が済んでいれば消灯済みとして True。
    """
    if screen is None:
        return True  # 画面が無い (--no-screen / 未接続) ときは消すものも無い
    try:
        sent = screen.brightness(0)
    except Exception as exc:  # USB unplugged, etc.
        log.warning("明るさを 0 にできません: %s", exc)
        return False
    if not sent:
        log.warning("明るさを 0 にできません (画面が応答しませんでした)")
        return False
    from PIL import Image

    black = Image.new("RGB", (1920, 462), (0, 0, 0))
    _output(black, screen, None)
    return True


def _window_order(args, cfg: Config) -> Optional[List[str]]:
    """表示する窓の順番/絞り込み。--only が display.windows を上書きする。"""
    only = getattr(args, "only", None)
    if only:
        return list(only)
    return list(cfg.display.windows) or None


def _effective_poll(args, cfg: Config) -> Tuple[int, int]:
    """(interval, redraw)。CLI 引数が設定ファイル (poll) より優先。"""
    interval = getattr(args, "interval", None)
    redraw = getattr(args, "redraw", None)
    return (
        interval if interval is not None else cfg.poll.interval,
        redraw if redraw is not None else cfg.poll.redraw,
    )


def _local_state(usages: List[ProviderUsage]) -> Dict[str, Tuple[Optional[str], Optional[int], Optional[int]]]:
    """ローカル枠の「前回と変わったか」判定用の署名。

    provider ("local:<名前>") ごとに error / running / waiting を持つ。run ループは
    LOCAL_REFRESH 秒ごとのローカル取得の前後でこれを比べ、変わったときだけ redraw を待たずに
    描き直す (USB 送画を無駄に増やさないため)。"""
    state: Dict[str, Tuple[Optional[str], Optional[int], Optional[int]]] = {}
    for u in usages:
        if u.provider.startswith("local:"):
            slots = u.slots
            state[u.provider] = (u.error,
                                 slots.running if slots is not None else None,
                                 slots.waiting if slots is not None else None)
    return state


# ----------------------------------------------------------- config command

def _find_example_file() -> Optional[Path]:
    override = os.environ.get("QUOTA_CANVAS_EXAMPLE_CONFIG")
    if override:
        candidate = Path(override).expanduser()
        return candidate if candidate.is_file() else None
    here = Path(__file__).resolve()
    for base in (here.parents[2], Path.cwd()):  # リポジトリ直下 / 実行ディレクトリ
        candidate = base / "config.example.toml"
        if candidate.is_file():
            return candidate
    return None


def _init_config(target: Optional[Path]) -> int:
    """config.example.toml の内容で設定ファイルを作る。既にあれば上書きしない。"""
    path = Path(target).expanduser() if target else DEFAULT_PATH
    from .platform_support.config_lock import config_lock
    with config_lock(path):
        if path.exists():
            print(t("cli.init.exists", path=path))
            return 0
        example = _find_example_file()
        if example is None:
            print(t("cli.init.no_example"), file=sys.stderr)
            return 1
        path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    print(t("cli.init.created", path=path, example=example))
    return 0


def _cmd_config(args, cfg: Config) -> int:
    """実際に使われる設定（既定値込み）と、現在取得できる窓 ID を表示する。"""
    if getattr(args, "json", False):
        _print_json(config_to_dict(cfg))
        return 0
    print(format_toml(cfg))
    print()
    print(t("cli.config.window_ids"))
    enabled = cfg.providers.enabled()
    options: Dict[str, Any] = {"accounts": cfg.providers.accounts} if cfg.providers.accounts else {}
    if cfg.providers.active_kimicode_region is not None:
        options["kimicode_region"] = cfg.providers.active_kimicode_region
    usages = {u.provider: u for u in providers.fetch_all(
        datetime.now(timezone.utc), enabled=enabled, **options)}
    for name in (*PROVIDERS, *cfg.providers.accounts):
        if name not in enabled:
            print("  %-7s %s" % (name, t("cli.config.disabled", name=name)))
            continue
        usage = usages.get(name)
        if usage is None:
            print("  %-7s %s" % (name, t("cli.config.not_fetched")))
        elif usage.error:
            print("  %-7s %s" % (name, t("cli.config.fetch_error", error=usage.error)))
        else:
            ids = [w.id for w in usage.windows]
            print("  %-7s %s" % (name, "  ".join(ids) if ids else t("cli.config.no_windows")))
    return 0


# ------------------------------------------------------- app 連携コマンド

def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _fail(message: str) -> int:
    """app 連携コマンドの失敗: {"error": ...} を stdout に出して非 0 で終了する。"""
    print(json.dumps({"error": message}, ensure_ascii=False))
    return 1


def _update_detect_cache(usages: List[ProviderUsage], now: datetime) -> None:
    """全体取得した周回に detect-cache.json を更新する (detect --json --cached
    とアプリのサービス/配置タブの材料)。usages に無い provider (無効化中など)
    は前回キャッシュの plan / windows を残す (providers.detect_merge)。
    サービスへの追加の取得はしない。失敗しても常駐ループは止めない (ログだけ)。"""
    try:
        detect_cache.write_cache(
            None, now,
            merge=lambda previous: providers.detect_merge(usages, previous=previous))
    except Exception as exc:  # noqa: BLE001 - キャッシュ失敗で常駐を止めない
        log.warning("detect-cache.json を更新できません: %s", exc)


def _cmd_detect(args) -> int:
    """detect: この Mac で使えるサービスと、そのプラン/窓の一覧。

    実行のたびに全取得して detect-cache.json を書き直す (--cached でない実行)。
    --cached ならそのキャッシュがあれば即返し、無い・壊れているときだけ従来
    どおり全取得してキャッシュを書く。--json --cached の出力は鮮度が分かる
    {"cached_at": ..., "services": [...]} の形 (docs/app-contract.md)。"""
    now = datetime.now(timezone.utc)
    use_cached = getattr(args, "cached", False)
    cached = detect_cache.read_cache() if use_cached else None
    service = getattr(args, "service", None)
    options = {}
    if cached is None and service in (None, "kimicode"):
        try:
            region = load_config(args.config).providers.active_kimicode_region
        except ConfigError:
            # 検出は続ける。無効な設定のときは Kimi Code に通信しない。
            region = None
        if region is not None:
            options["kimicode_region"] = region
    if service:
        payload = detect_cache.payload_for([providers.detect_one(service, now, **options)], now)
    elif cached is not None:
        payload = cached
        if "kimicode" in providers.REGISTRY and not any(
                row["provider"] == "kimicode" for row in cached["services"]):
            # 旧キャッシュを使っても、サービス画面に接続設定を出せるようにする。
            payload = {**cached, "services": [
                *cached["services"], providers.detect_one("kimicode", now),
            ]}
    else:
        payload = detect_cache.payload_for(providers.detect_all(now, **options), now)
        try:
            detect_cache.write_cache(payload["services"], now)
        except OSError as exc:  # キャッシュを書けなくても detect 自体は成功
            log.warning("detect-cache.json を書けません: %s", exc)
    results = payload["services"]
    if getattr(args, "json", False):
        _print_json(payload if use_cached else results)
        return 0
    for r in results:
        head = "%-7s %s" % (r["provider"], r["name"])
        if not r["detected"]:
            print("%s  %s" % (head, t("cli.detect.unusable", error=r["error"])))
            continue
        detail = "plan=%s" % r["plan"] if r["plan"] else t("cli.detect.plan_unknown")
        if r["windows"]:
            detail += "  windows: " + ", ".join(w["key"] for w in r["windows"])
        print(t("cli.detect.ok", head=head, source=r["source"], detail=detail))
    return 0


def _cmd_doctor(args, cfg: Optional[Config]) -> int:
    if cfg is None:
        report = {"error": "Invalid configuration", "error_kind": "permanent"}
        code = 2
    else:
        now = datetime.now(timezone.utc)
        state_path = args.history.expanduser() if args.history else STATUS_PATH
        backoff = _saved_backoff(state_path.with_name("rate-limit.json"), now)
        # Codex の detect は CLI モードのときだけ app-server を候補にする。
        providers.codex.set_token_refresh(cfg.providers.codex_token_refresh)
        report = doctor.build_report(cfg, STATUS_PATH, state_path.with_name("last-good.json"),
                                     {pid: entry[0] for pid, entry in backoff.items()}, now)
        code = 0
    if args.json or args.output is not None:
        rendered = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    elif cfg is None:
        rendered = report["error"]
    else:
        rendered = doctor.format_report(report)
    if args.output is None:
        print(rendered)
    else:
        try:
            with args.output.expanduser().open("x", encoding="utf-8") as handle:
                handle.write(rendered + "\n")
        except (OSError, ValueError, RuntimeError):
            print("Unable to create the diagnostic report file", file=sys.stderr)
            return 1
    return code


def _cmd_config_set_json(args) -> int:
    """config --set-json: stdin の JSON で設定を丸ごと置き換えて保存する。"""
    raw = sys.stdin.read()
    try:
        data = json.loads(raw, object_pairs_hook=_unique_config_keys)
    except ValueError as exc:
        return _fail(t("cli.set_json.bad_json", detail=exc))
    try:
        cfg = config_from_dict(data)
    except ConfigError as exc:
        return _fail(str(exc))
    try:
        save_config(cfg, args.config, accept_loss=args.accept_loss)
    except ConfigLossError as exc:
        return _fail_config_loss(exc)
    except ConfigError as exc:
        return _fail(str(exc))
    except OSError as exc:
        return _fail(t("cli.set_json.save_failed", path=args.config or DEFAULT_PATH,
                       detail=exc.strerror or exc))
    _print_saved_config(cfg)
    return 0



def _cmd_config_apply_json(args) -> int:
    try:
        data = json.loads(sys.stdin.read(), object_pairs_hook=_unique_config_keys)
        if not isinstance(data, dict) or not isinstance(data.get("original"), dict) or not isinstance(data.get("edited"), dict):
            raise ConfigError("original and edited must be JSON objects")
        cfg = apply_config_changes(data["original"], data["edited"], args.config, accept_loss=args.accept_loss)
    except ConfigLossError as exc:
        return _fail_config_loss(exc)
    except (ValueError, ConfigError) as exc:
        return _fail(str(exc))
    except OSError as exc:
        return _fail(t("cli.set_json.save_failed", path=args.config or DEFAULT_PATH,
                       detail=exc.strerror or exc))
    _print_saved_config(cfg)
    return 0


def _fail_config_loss(exc: ConfigLossError) -> int:
    _print_json({"error": str(exc), "code": "config_loss", "lost": exc.lost, "source_hash": exc.source_hash})
    return 1


def _print_saved_config(cfg: Config) -> None:
    result = config_to_dict(cfg)
    if hasattr(cfg, "_backup_path"):
        result["_backup_path"] = _display_config_path(cfg._backup_path)
    _print_json(result)


def _unique_config_keys(pairs: List[Tuple[str, Any]]) -> dict:
    data: Dict[str, Any] = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(t("config.duplicate_key", name=key))
        data[key] = value
    return data


def _cmd_notifications_plan(args) -> int:
    from .notifications import plan, _date
    try:
        data = json.loads(sys.stdin.read())
        if not isinstance(data, dict) or not isinstance(data.get("current"), dict):
            raise ValueError("current must be a JSON object")
        previous = data.get("previous")
        if previous is not None and not isinstance(previous, dict):
            raise ValueError("previous must be an object or null")
        raw_now = data.get("now")
        now = raw_now if isinstance(raw_now, (int, float)) and not isinstance(raw_now, bool) else _date(raw_now)
        keys = data.get("notified")
        if now is None or (isinstance(now, (int, float)) and not math.isfinite(now)) or not isinstance(keys, list) or any(not isinstance(k, str) for k in keys):
            raise ValueError("now must be a finite Unix timestamp or ISO 8601 timestamp; notified must be an array of strings")
        settings = data.get("settings")
        if settings is not None and not isinstance(settings, dict):
            raise ValueError("settings must be an object when present")
        if settings is None:
            try:
                settings = load_config(args.config).notifications.planner_settings()
            except ConfigError as exc:
                print("notifications-plan: invalid config; using defaults: %s" % exc, file=sys.stderr)
                settings = None
        _print_json({"candidates": plan(previous, data["current"], now, set(keys), settings)})
        return 0
    except (ValueError, TypeError, OverflowError) as exc:
        return _fail(str(exc))

def _read_secret(prompt: str) -> str:
    """stdin から 1 行読む。端末のときはエコーしない。argv には絶対に載せない。"""
    if sys.stdin.isatty():
        import getpass
        return getpass.getpass(prompt).strip()
    return sys.stdin.readline().strip()


def _cmd_refresh(args) -> int:
    """refresh: 反映要求ファイルを作るだけ (エンジンが動いていなくてもエラーにしない)。"""
    path = request_refresh()
    if args.json:
        _print_json({"requested": True})
    else:
        print(t("cli.refresh.created", path=path))
    return 0


# ------------------------------------------------------------------ pick

PICK_MAX_AGE = timedelta(minutes=20)   # status.json を「新しい」とみなす上限
# updated_at が未来なのは時計ずれか他の Mac からのコピー。小さなずれだけ許し、
# 許容誤差を超えた未来は古い扱いにする (過去方向の 20 分とは別の判定)。
PICK_FUTURE_SKEW = timedelta(minutes=2)


def _status_recommendation(now: datetime, path: Path = STATUS_PATH,
                           mode: Optional[dict] = None) -> Tuple[bool, Optional[dict]]:
    """status.json の "recommendation" を dict で返す。

    ファイルが無い・壊れている・20 分以上古い・許容誤差を超えて未来のときは
    (False, None) を返す (呼び出し側が 1 回だけ取得して計算し直す)。
    新しいが推奨なしなら (True, None)。
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return False, None
    if not isinstance(data, dict):
        return False, None
    if mode is not None and not _recommendation_mode_matches(data, mode):
        return False, None
    updated = _parse_iso(data.get("updated_at"))
    if (updated is None or (now - updated) >= PICK_MAX_AGE
            or (updated - now) > PICK_FUTURE_SKEW):
        return False, None
    rec = data.get("recommendation")
    return True, rec if isinstance(rec, dict) else None


def _recommendation_mode(cfg: Config, now: datetime, off=None, burn=None) -> dict:
    if not cfg.routing.enabled:
        return {"enabled": False, "workers": {}, "off": [], "burn": []}
    if off is None:
        off = gate.load_off(gate.OFF_PATH)
    if burn is None:
        burn = gate.load_burn(gate.BURN_PATH, now)
    return {"enabled": True, "workers": cfg.routing.workers,
            "off": sorted(off), "burn": sorted(burn)}


def _recommendation_mode_matches(status: dict, current: dict) -> bool:
    return status.get("recommendation_mode") == current


def _cmd_pick(args, cfg: Config) -> int:
    """pick: 今使う先 (F1) を 1 行で出す。status.json が新しいときはその中の
    recommendation を使う。無い・古いときは取得を 1 回して計算する
    (画面には送らず、status.json / history.jsonl / periods.jsonl にも
    書かない読み取り専用の計算)。"""
    now = datetime.now(timezone.utc)
    try:
        fresh, rec = _status_recommendation(now, STATUS_PATH, _recommendation_mode(cfg, now))
    except Exception as exc:
        log.warning("routing: %s", exc)
        fresh, rec = False, None
    if not fresh:
        history = _history_for_read(args, cfg)
        poller = Poller(history, enabled=cfg.providers.enabled(), record=False,
                        kimicode_region=cfg.providers.active_kimicode_region)
        usages = poller.fetch(now)
        found = recommend(usages, history, now, early_tolerance=cfg.pacing.early_tolerance,
                          end_tolerance=cfg.pacing.end_tolerance, sleep=cfg.pacing.sleep,
                          exclude=_monitor_providers(cfg, {u.provider for u in usages}), burn=_burn_providers(cfg, now, available={u.provider for u in usages}))
        rec = found.payload() if found is not None else None
    if args.json:
        _print_json(rec if rec is not None else {"recommendation": None})
    else:
        print(rec["text"] if rec is not None else t("cli.pick.none"))
    return 0


# ------------------------------------------------------- 履歴 export / 週次サマリ
# どちらも保存済みの history.jsonl / periods.jsonl を読むだけで、サービスへの
# 取得 (Poller.fetch) はしない。新しい予測もしない (summary はサンプルから
# 確実に決まる値だけ)。

EXPORT_FORMATS = ("json", "csv")


def _history_for_read(args, cfg: Config) -> History:
    """保存済みの履歴を読むための History (書き込みはしない)。"""
    if args.history:
        return History(args.history, retention_days=cfg.history.retention_days)
    return History(retention_days=cfg.history.retention_days)


def _apply_history_settings(history: History, cfg: Config) -> None:
    """設定の再読み込みで [history] の値を反映する (run ループの設定変更時)。

    History の retention_days は setter が検証し、値が変わったら解析キャッシュ
    と整理のスロットルを捨てる。ここで一度だけ呼ぶことで、設定変更の次の
    record から新しい日数で整理される。"""
    history.retention_days = float(cfg.history.retention_days)


def _warn_unreadable(history: History) -> int:
    """保存済みの履歴が「存在するのに」読めないとき、警告して失敗を返す。

    空の成功として扱うと、スクリプトが「履歴が無い」と誤解したまま先へ進む
    (書き出したファイルが空になる)。ファイルが無いだけ (まだ記録が無い) の
    ときは、これまでどおり空の結果で成功する。"""
    for path, error in ((history.path, history.read_error),
                        (history.periods.path, history.periods.read_error)):
        if error is None:
            continue
        print(t("cli.history.read_failed", path=path,
                detail=error.strerror or error), file=sys.stderr)
        return 1
    return 0


def _same_file(a: Path, b: Path) -> bool:
    """2 つのパスが同じファイルを指すか (存在しない側も比較できるようにする)。"""
    try:
        return a.expanduser().resolve() == b.expanduser().resolve()
    except OSError:
        return False


def _refuse_own_input(history: History, output: Optional[Path]) -> bool:
    """--output に履歴の入力ファイル自身が指定されたら True (上書きしない)。

    export / summary の出力先を history.jsonl や periods.jsonl にすると、
    次回の取得で履歴が壊れる。読み取り専用のコマンドが入力を壊さないよう、
    書き込む前に断る。"""
    if output is None:
        return False
    for own in (history.path, history.periods.path):
        if _same_file(output, own):
            print(t("cli.history.output_is_input", path=own), file=sys.stderr)
            return True
    return False


def _write_or_print(text: str, path: Optional[Path]) -> int:
    """--output があれば原子的に書き、無ければ stdout に出す。"""
    if path is None:
        sys.stdout.write(text)
        return 0
    try:
        history_export.write_text(Path(path).expanduser(), text)
    except OSError as exc:
        print(t("cli.history.write_failed", path=path,
                detail=exc.strerror or exc), file=sys.stderr)
        return 1
    return 0


def _cmd_export(args, cfg: Config) -> int:
    """export: 保存済みの履歴を JSON / CSV で出す (既定は stdout)。

    --format の既定は拡張子から決める (.csv なら CSV)。--output を省略したときは
    標準出力に書くので、パイプやリダイレクトでそのまま使える。入力の
    history.jsonl / periods.jsonl 自身は --output に指定できない (壊さない)。"""
    fmt = getattr(args, "format", None)
    if fmt is None:
        suffix = Path(args.output).suffix.lower() if args.output else ""
        fmt = "csv" if suffix == ".csv" else "json"
    if fmt not in EXPORT_FORMATS:
        print(t("cli.history.export_bad_format"), file=sys.stderr)
        return 2
    history = _history_for_read(args, cfg)
    if _refuse_own_input(history, args.output):
        return 1
    now = datetime.now(timezone.utc)
    payload = history_export.export_payload(history, now)
    if _warn_unreadable(history) != 0:
        return 1  # 読めない履歴を空として書き出さない
    if fmt == "csv":
        # CSV は 1 行 = サンプル 1 件 (kind 列で閉じた期間と区別する)
        text = history_export.payload_to_csv(payload)
    else:
        text = history_export.payload_to_json(payload)
    if args.output is None:
        return _write_or_print(text, None)
    if _write_or_print(text, args.output) != 0:
        return 1
    rows = len(payload["samples"]) + len(payload["periods"])
    print(t("cli.history.export_written", path=Path(args.output).expanduser(), rows=rows))
    return 0


SUMMARY_DAYS_DEFAULT = 7.0
SUMMARY_DAYS_MIN = 1.0
SUMMARY_DAYS_MAX = 366.0


def _cmd_summary(args, cfg: Config) -> int:
    """summary: 直近 N 日の窓ごとの履歴サマリを出す (取得はしない)。

    出すのは保存済みサンプルから確実に決まる値だけ: 最新の使用率、期間内の
    変化量、いまの期間の平均ペース (%/日)、前回の期間の最終使用率、リセット
    時刻までの残り。先の予測 (尽きる時刻など) は作らない。"""
    days = getattr(args, "days", None)
    days = float(SUMMARY_DAYS_DEFAULT if days is None else days)
    # 文言 (1〜366 日) と判定を揃える。1 日未満・非有限・366 日超は受け付けない。
    if not math.isfinite(days) or not (SUMMARY_DAYS_MIN <= days <= SUMMARY_DAYS_MAX):
        print(t("cli.history.bad_days"), file=sys.stderr)
        return 2
    history = _history_for_read(args, cfg)
    if _refuse_own_input(history, args.output):
        return 1
    now = datetime.now(timezone.utc)
    rows = history_export.summarize(history, now, days=days)
    if _warn_unreadable(history) != 0:
        return 1  # 読めない履歴を空のサマリとして出さない
    if args.json:
        text = json.dumps(
            history_export.summary_payload(rows, now, days, history.retention_days),
            ensure_ascii=False, indent=2) + "\n"
    else:
        text = history_export.format_summary(rows, now, days, history.retention_days)
    if args.output is not None:
        if _write_or_print(text, args.output) != 0:
            return 1
        print(t("cli.history.export_written", path=Path(args.output).expanduser(),
                rows=len(rows)))
        return 0
    return _write_or_print(text, None)


# ---------------------------------------------------------------- routing


def _routing_status_paths(args) -> Tuple[Path, Optional[Path]]:
    """(主, 予備) の status.json パス。--status / QUOTA_STATUS_PATH、
    --fallback-status / QUOTA_STATUS_FALLBACK で上書きできる。"""
    primary = getattr(args, "status", None) or os.environ.get("QUOTA_STATUS_PATH") \
        or STATUS_PATH
    fallback = getattr(args, "fallback_status", None) or os.environ.get("QUOTA_STATUS_FALLBACK")
    return Path(primary).expanduser(), Path(fallback).expanduser() if fallback else None


def _primary_first_fetch_empty(data: dict, cfg: Config) -> bool:
    """主の status が初回取得前の空のままか。

    明示的な windows=[] で、停止・取得記録・エラー・カード・残高などの
    取得実績が一切なく、取得するサービスが 1 つでも有効なときだけ True。
    古い形式 (windows キーなし) や少しでも値があれば False にして置換しない。
    """
    if (data.get("windows") != [] or data.get("paused")
            or "provider_fetches" in data):
        return False
    if any(data.get(key) for key in (
            "cards", "balances", "errors", "reset_credits", "recommendation")):
        return False
    return bool(cfg.providers.enabled()) or any(
        entry.enabled for entry in cfg.providers.local.values())


def _load_gate_status(args, cfg: Config) -> Tuple[str, Optional[dict], str, Path]:
    """routing 用に status.json を読む。主が無いか stale_minutes より古いときは
    予備 (--fallback-status / QUOTA_STATUS_FALLBACK) を使う (動いている別の Mac
    からのコピーに切り替えるため)。主が新鮮でも初回取得前の空 status なら、
    新鮮で窓のある予備を使う。どちらもだめなら主の結果を返す。"""
    primary, fallback = _routing_status_paths(args)
    now = gate.now_local()
    stale_minutes = cfg.routing.stale_minutes
    state, data, detail = gate.load_status(primary, stale_minutes, now)
    if fallback is None:
        return state, data, detail, primary
    if state == "ok" and not _primary_first_fetch_empty(data, cfg):
        return state, data, detail, primary
    f_state, f_data, f_detail = gate.load_status(fallback, stale_minutes, now)
    if f_state == "ok" and (state != "ok" or gate.status_windows(f_data)):
        return f_state, f_data, f_detail, fallback
    return state, data, detail, primary


def _stale_stop_workers(data, cfg, now):
    """status が古い・無い・読めないときに line / hook / check に残すワーカー:
    監視のみ (disabled) と、他の AI に使わせない (no_agent) の stop の両方。
    no_agent 対象の合成は evaluate が 1 か所でやるので、status が読めず
    既定ワーカーが空でも gemini の stop はここに来る
    (status が読めないからといって禁止を解除しない)。"""
    off = gate.effective_off(cfg.routing, gate.load_off(gate.OFF_PATH), data)
    result = gate.evaluate(data, cfg.routing, {}, now, off=off, stale_status=True)
    workers = [worker for worker in result.workers
               if worker.reason in ("disabled", "no_agent")]
    for worker in workers:
        worker.stale = True
    return workers


def _stale_line_with_disabled(detail, path, data, cfg, now, lang):
    line = gate.format_stale_line(detail, path, data, now, lang)
    kept = _stale_stop_workers(data, cfg, now)
    if kept:
        line += " " + gate.format_worker_segments(gate.RoutingResult(workers=kept), now, lang)
    return line


def _cmd_routing_line(args, cfg: Config) -> int:
    """routing line: 判定の 1 行サマリ。常に exit 0 (例外でも stderr 1 行)。
    サービスへの取得は絶対にしない (status.json を読むだけ)。"""
    if not cfg.routing.enabled:
        return 0
    try:
        lang = current_language()
        state, data, detail, path = _load_gate_status(args, cfg)
        now = gate.now_local()
        if args.json:
            if state != "ok":
                payload = {"state": "stale", "detail": detail}
                kept = _stale_stop_workers(data, cfg, now)
                if kept:
                    payload["workers"] = [worker.to_dict() for worker in kept]
                _print_json(payload)
            else:
                result = gate.evaluate(data, cfg.routing,
                                       gate.load_burn(gate.BURN_PATH, now), now,
                                       previous=data.get("routing"), off=gate.load_off(gate.OFF_PATH))
                _print_json(result.to_dict())
            return 0
        if state != "ok":
            line = _stale_line_with_disabled(detail, path, data, cfg, now, lang)
            if line:
                print(line)
                model_result = gate.RoutingResult(workers=_stale_stop_workers(data, cfg, now))
                for model_line in gate.format_model_lines(cfg.routing.models, model_result, lang, cfg.routing.prefer):
                    print(model_line)
            return 0
        result = gate.evaluate(data, cfg.routing, gate.load_burn(gate.BURN_PATH, now), now,
                               previous=data.get("routing"), off=gate.load_off(gate.OFF_PATH))
        line = gate.format_line(result, now, lang)
        if line:
            print(line)
        if line or cfg.routing.prefer:
            for model_line in gate.format_model_lines(cfg.routing.models, result, lang, cfg.routing.prefer):
                print(model_line)
    except Exception as exc:  # 判定できないときも起動は止めない (fail-open)
        print("routing: %s" % str(exc).replace("\n", " ").replace("\r", " "), file=sys.stderr)
    return 0


def _cmd_routing_pick(args, cfg: Config) -> int:
    if getattr(args, "list", False):
        return purpose_picker.emit(args)
    if args.group not in cfg.routing.prefer:
        if args.group in purpose_picker.ALIASES:
            return _cmd_purpose_pick(args, cfg)
        return purpose_picker.emit(args)
    if any(getattr(args, option, None) for option in ("parent", "impl", "skip", "json")):
        print("routing pick: 用途のオプションはグループ名に指定できません", file=sys.stderr)
        return 2
    if not cfg.routing.enabled:
        return 3
    try:
        state, data, _detail, _path = _load_gate_status(args, cfg)
        if state != "ok":
            return 3
        now = gate.now_local()
        result = gate.evaluate(data, cfg.routing, gate.load_burn(gate.BURN_PATH, now), now,
                               previous=data.get("routing"), off=gate.load_off(gate.OFF_PATH))
        choices = gate.preferred_models(cfg.routing.prefer[args.group], cfg.routing.models, result)
        for choice in choices:
            print(choice.name)
        return 0 if choices else 3
    except Exception as exc:
        print("routing pick: %s" % str(exc).replace("\n", " ").replace("\r", " "), file=sys.stderr)
        return 3


def _cmd_purpose_pick(args, cfg: Config) -> int:
    if not cfg.routing.enabled:
        return purpose_picker.emit(args, reason="残量による振り分けが無効です")
    state, data, detail, _path = _load_gate_status(args, cfg)
    if state != "ok":
        return purpose_picker.emit(args, reason="status.json から残量を確認できません（%s）" % detail)
    now = gate.now_local()
    result = gate.evaluate(data, cfg.routing, gate.load_burn(gate.BURN_PATH, now), now,
                           previous=data.get("routing"), off=gate.load_off(gate.OFF_PATH))
    return purpose_picker.emit(args, gate.purpose_snapshot(cfg.routing, result), now=now)


def _cmd_routing_check(args, cfg: Config) -> int:
    """routing check <名前>: stop なら exit 3 (stderr 1 行)、reserve は注意 1 行、
    unknown は「判定できない」旨 1 行 (いずれも exit 0)、go / boost は無言。
    名前は KNOWN_PROVIDERS・[routing.workers]・[routing.models] のキーだけ有効で、それ以外は
    status.json の中身に関係なく exit 2。status.json に窓が無い既知名は
    unknown (missing) で exit 0。[routing.models] の enabled = false のモデル名は
    判定を見ずに exit 3 (--json なら verdict=stop, reason=model_disabled)。
    QUOTA_GATE_FORCE=1 なら常に exit 0。"""
    if not cfg.routing.enabled:
        return 0
    if os.environ.get("QUOTA_GATE_FORCE") == "1":
        return 0
    try:
        return _routing_check_impl(args, cfg)
    except Exception as exc:  # fail-open, as with routing line
        print("routing: %s" % str(exc).replace("\n", " ").replace("\r", " "), file=sys.stderr)
        return 0


def _routing_check_impl(args, cfg: Config) -> int:
    """判定で終了コードを確定させてから表示する: 表示の失敗 (非有限値の round
    など) で確定済みのコード (stop の 3) が exit 0 に化けないように分離する。
    判定そのものの失敗は呼び出し側 (_cmd_routing_check) の fail-open で 0。"""
    name = args.name
    lang = current_language()
    known = set(cfg.routing.workers) | set(gate.KNOWN_PROVIDERS)
    model = cfg.routing.models.get(name)
    if model is not None and not model.enabled and name not in known:
        # 設定で使わない扱いのモデルは判定を見ずに stop と同じ exit 3。
        # ワーカー名と衝突するときは従来どおりワーカー名を優先する。
        set_language(lang)
        if args.json:
            _print_json(gate.WorkerResult(name=name, verdict="stop",
                                          reason="model_disabled").to_dict())
        else:
            print(t("routing.check.model_disabled", name=name), file=sys.stderr)
        return 3
    if name not in known and model is None:
        return 2
    state, data, detail, _path = _load_gate_status(args, cfg)
    off = gate.effective_off(cfg.routing, gate.load_off(gate.OFF_PATH),
                             data if isinstance(data, dict) else None)
    now = gate.now_local()
    worker = None
    code: Optional[int] = None
    if name not in known:
        if state == "ok":
            result = gate.evaluate(data, cfg.routing, gate.load_burn(gate.BURN_PATH, now), now,
                                   previous=data.get("routing"), off=off)
        else:
            result = gate.RoutingResult(workers=_stale_stop_workers(data, cfg, now))
        worker = gate.model_verdict(name, model, result)
        code = 3 if worker.verdict == "stop" else 0
    elif state != "ok":
        # status が古い・無い・読めないときも off (disabled) と no_agent (gemini) の
        # stop は exit 3 を保つ。no_agent 対象の stop は evaluate が必ず結果に入れる
        # ので、判定は line / hook と同じ evaluate の結果だけを使う。
        result = gate.evaluate(data, cfg.routing, {}, now, off=off, stale_status=True,
                               named={name})
        found = result.worker(name)
        if found is not None and (name in off or found.reason == "no_agent"):
            worker = found
            worker.stale = True
            code = 3
    if worker is None:
        if state != "ok":  # 無し / 古い / 壊れ → unknown (fail-open、起動は止めない)
            worker = gate.WorkerResult(name=name, verdict="unknown",
                                       reason=gate.stale_reason(detail), stale=True)
            code = 0
        else:
            result = gate.evaluate(data, cfg.routing, gate.load_burn(gate.BURN_PATH, now), now,
                                   previous=data.get("routing"), off=off, named={name})
            worker = result.worker(name)
            if worker is None:
                # そのワーカーの窓もエラーも status に無い → unknown (missing)
                worker = gate.WorkerResult(name=name, verdict="unknown", reason="missing")
            code = 3 if worker.verdict == "stop" else 0
    try:
        if args.json:
            _print_json(worker.to_dict())
        else:
            message = gate.check_message(worker, now, lang)
            if message:
                print(message, file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - 表示に失敗しても確定したコードで終える
        print("routing: %s" % str(exc).replace("\n", " ").replace("\r", " "), file=sys.stderr)
    return code


def _print_hook_context(event: str, context: str) -> None:
    """SessionStart フックの additionalContext を 1 行の JSON で出す。"""
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
                                             "additionalContext": context}},
                     ensure_ascii=False))


def _cmd_routing_hook(args, cfg: Config) -> int:
    """routing hook [--event NAME]: プラグインの SessionStart フック用。
    `routing line` と同じ 1 行に短いルール (locale の routing.hook.rules) を
    続けた additionalContext を、1 行の JSON で stdout に出す。
    status.json が無い・古い・壊れているときは line と同じ stale の 1 行だけ
    入れる (判定できない旨)。enabled=false・ワーカー 0 件・例外のときは
    何も出さない。どんなときも exit 0。サービスへの取得は絶対にしない
    (line と同じ読み取り経路。--status / --fallback-status / 環境変数も同じ)。"""
    if not cfg.routing.enabled:
        return 0
    try:
        lang = current_language()
        state, data, detail, path = _load_gate_status(args, cfg)
        now = gate.now_local()
        if state != "ok":
            line = _stale_line_with_disabled(detail, path, data, cfg, now, lang)
            if line:
                result = gate.RoutingResult(workers=_stale_stop_workers(data, cfg, now))
                lines = [line] + gate.format_model_lines(cfg.routing.models, result, lang, cfg.routing.prefer)
                _print_hook_context(args.event, "\n".join(lines))
            return 0
        result = gate.evaluate(data, cfg.routing, gate.load_burn(gate.BURN_PATH, now), now,
                               previous=data.get("routing"), off=gate.load_off(gate.OFF_PATH))
        line = gate.format_line(result, now, lang)
        if line:
            lines = [line] + gate.format_model_lines(cfg.routing.models, result, lang, cfg.routing.prefer)
            _print_hook_context(args.event, "\n".join(lines) + "\n\n" + t("routing.hook.rules"))
    except Exception:
        pass  # 判定できないときもセッション開始は止めない (fail-open、無出力)
    return 0


def _burn_payload(active: Dict[str, Any]) -> Dict[str, Any]:
    """routing burn --json の応答: 有効な使い切りモードの一覧 (名前順)。"""
    return {"burn": [{"name": name, "until": gate.burn_value(active[name])}
                     for name in sorted(active)]}


def _mode_transition(first_path, first, second, *, keep_off=False):
    """失敗時は off を優先し、burn の変更は戻して off の追加は残す。"""
    gate._strict_state(gate.BURN_PATH, "burn")
    gate._strict_state(gate.OFF_PATH, "off")
    try:
        original = first_path.read_bytes()
    except FileNotFoundError:
        original = None
    first()
    try:
        second()
    except Exception as error:
        if not keep_off:
            try:
                if original is None:
                    first_path.unlink(missing_ok=True)
                else:
                    gate.atomic_write(first_path, lambda handle: handle.write(original),
                                      mode=private_mode(first_path))
            except Exception as rollback_error:
                raise error from rollback_error
        raise


def _cmd_routing_burn_locked(args, cfg: Config) -> int:
    """routing burn: 使い切りモード。期限内はそのワーカーの reserve / go / boost を
    boost とみなす (stop と unknown はそのまま)。--json のときは一覧も on / off の
    実行後も、有効なエントリを {"burn": [{"name", "until"}]} の形で出す
    (--json なしのテキスト出力は従来どおり)。"""
    lang = current_language()
    now = gate.now_local()
    if not args.name:
        active = gate.load_burn(gate.BURN_PATH, now)
        if args.json:
            _print_json(_burn_payload(active))
            return 0
        if not active:
            print(t("routing.burn.none"))
        for name in sorted(active):
            if active[name] == gate.BURN_UNTIL_RESET:
                print(t("routing.burn.entry_until_reset", name=name))
            else:
                print(t("routing.burn.entry", name=name,
                        dt=gate.parse_dt(gate.burn_value(active[name])).strftime("%m/%d %H:%M")))
        return 0
    action = args.action
    known = set(cfg.routing.workers) if cfg.routing.workers else set(gate.KNOWN_PROVIDERS)
    # off は workers / KNOWN_PROVIDERS に無い名前でも、burn 状態にその名前があれば
    # 解除できる (設定から名前を消したあとに残ったエントリを掃除できるように。
    # on の既知チェックはそのまま)。
    active = gate.load_burn(gate.BURN_PATH, now)
    valid = action in ("on", "off") and (args.name in known
                                         or (action == "off" and args.name in active))
    if action == "on" and not gate.routing_worker(args.name, cfg.routing.workers.get(args.name, [])):
        valid = False
    if not valid:
        # 無効な引数は --json の有無に関係なく exit 2 (--json のときは {"error"} を出す)
        if args.json:
            print(json.dumps({"error": t("routing.usage")}, ensure_ascii=False))
        else:
            print(t("routing.usage"), file=sys.stderr)
        return 2
    if action == "on" and gate.local_only_worker(cfg.routing.workers.get(args.name, [])):
        # local 枠だけのワーカーは burn の格上げが効かないので、無効と同じ扱いで断る
        message = t("routing.burn.local_no_effect", name=args.name)
        if args.json:
            print(json.dumps({"error": message}, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 2
    until = None
    if action == "on" and not args.until:
        state, status, _, _ = _load_gate_status(args, cfg)
        until = gate.default_burn_until(status if state == "ok" else None, cfg.routing, args.name, now)
    if action == "on" and args.until:
        parsed = gate.parse_until(args.until, now)
        if parsed is None:
            if args.json:
                print(json.dumps({"error": t("routing.burn.bad_until")}, ensure_ascii=False))
            else:
                print(t("routing.burn.bad_until"), file=sys.stderr)
            return 2
        until = parsed
    if action == "on":
        _mode_transition(gate.BURN_PATH,
                         lambda: gate.store_burn(gate.BURN_PATH, args.name, until, now),
                         lambda: gate.clear_off(gate.OFF_PATH, args.name))
        if not args.json:
            if until == gate.BURN_UNTIL_RESET:
                print(t("routing.burn.set_until_reset", name=args.name))
            else:
                print(t("routing.burn.set", host=os.uname().nodename.split(".")[0],
                        name=args.name, dt=gate.parse_dt(gate.burn_value(until)).strftime("%m/%d %H:%M")))
    else:
        gate.clear_burn(gate.BURN_PATH, args.name, now)
        if not args.json:
            print(t("routing.burn.cleared", host=os.uname().nodename.split(".")[0],
                    name=args.name))
    if args.json:
        _print_json(_burn_payload(gate.load_burn(gate.BURN_PATH, now)))
    return 0


def _cmd_routing_mode_locked(args, cfg: Config) -> int:
    now = gate.now_local()
    burn = gate.load_burn(gate.BURN_PATH, now)
    off = gate.load_off(gate.OFF_PATH)
    known = set(cfg.routing.workers) if cfg.routing.workers else set(gate.KNOWN_PROVIDERS)
    workers_cfg = cfg.routing.workers or {}
    # コーディングに使えない provider (Muse) のワーカーは自動で監視のみ。変更は受け付けない
    auto = gate.auto_monitor_workers(
        {name: workers_cfg.get(name) or [] for name in known | set(burn) | off})
    excluded = {name for name, patterns in workers_cfg.items()
                if not gate.routing_worker(name, patterns)}
    if args.name or args.mode or args.until:
        # local 枠だけのワーカーに burn は効かない (残量の概念が無い) ので断る
        local_only = gate.local_only_worker(workers_cfg.get(args.name) or [])
        if args.name in auto:
            message = t("routing.mode.auto_monitor", name=args.name)
            if args.json:
                _print_json({"error": message})
            else:
                print(message, file=sys.stderr)
            return 2
        valid = (args.name and gate.safe_worker_name(args.name)
                 and (args.name not in excluded or args.mode == "standard")
                 and (args.name not in gate.NON_ROUTING_PROVIDERS
                      or args.mode == "standard"
                      # 残高専用プロバイダと同名でも local 枠だけ束ねるワーカーは可
                      or gate.routing_worker(args.name, workers_cfg.get(args.name) or []))
                 and args.mode in ("standard", "burn", "off")
                 and not (args.mode == "burn" and local_only)
                 and (args.name in known or (args.mode == "standard" and args.name in (set(burn) | off)))
                 and (not args.until or args.mode == "burn"))
        until = None
        if args.mode == "burn":
            if args.until:
                until = gate.parse_until(args.until, now)
            else:
                state, status, _, _ = _load_gate_status(args, cfg)
                until = gate.default_burn_until(status if state == "ok" else None, cfg.routing, args.name, now)
        if not valid or (args.mode == "burn" and until is None):
            if valid and args.mode == "burn" and until is None:
                message = t("routing.burn.bad_until")
            elif args.mode == "burn" and local_only:
                message = t("routing.burn.local_no_effect", name=args.name)
            else:
                message = t("routing.usage")
            if args.json:
                _print_json({"error": message})
            else:
                print(message, file=sys.stderr)
            return 2
        if args.mode == "burn":
            _mode_transition(gate.BURN_PATH,
                             lambda: gate.store_burn(gate.BURN_PATH, args.name, until, now),
                             lambda: gate.clear_off(gate.OFF_PATH, args.name))
        elif args.mode == "off":
            _mode_transition(gate.OFF_PATH,
                             lambda: gate.store_off(gate.OFF_PATH, args.name),
                             lambda: gate.clear_burn(gate.BURN_PATH, args.name, now),
                             keep_off=True)
        else:
            _mode_transition(gate.BURN_PATH,
                             lambda: gate.clear_burn(gate.BURN_PATH, args.name, now),
                             lambda: gate.clear_off(gate.OFF_PATH, args.name))
        burn = gate.load_burn(gate.BURN_PATH, now)
        off = gate.load_off(gate.OFF_PATH)
    names = {name for name in (known | set(burn) | off) - excluded
             # 残高専用プロバイダ名は一覧から外す。ただし local 枠を束ねる
             # ワーカーとして設定にあるものだけは残す (deepseek = ["local:myserver"])。
             if name not in gate.NON_ROUTING_PROVIDERS
             or gate.routing_worker(name, workers_cfg.get(name) or [])}
    modes = [{"name": name,
              "mode": "off" if name in off or name in auto
              else "burn" if name in burn else "standard",
              "until": (gate.burn_value(burn[name])
                        if name in burn and name not in off and name not in auto else None),
              **({"auto": True} if name in auto else {})}
             for name in sorted(names) if gate.safe_worker_name(name)]
    if args.json:
        _print_json({"modes": modes})
    else:
        for item in modes:
            # local 枠だけのワーカーは burn が効かないので一覧でも分かるように
            note = (" " + t("routing.burn.local_note")
                    if gate.local_only_worker(workers_cfg.get(item["name"]) or []) else "")
            if item.get("auto"):
                note = " " + t("routing.mode.auto_note")
            mode = (t("routing.mode.mode_burn_until_reset")
                    if item["until"] == gate.BURN_UNTIL_RESET else item["mode"])
            suffix = " (~%s)" % item["until"] if item["until"] and item["until"] != gate.BURN_UNTIL_RESET else ""
            print("%s: %s%s%s" % (item["name"], mode, suffix, note))
    return 0


def _cmd_routing_state(args, cfg: Config, operation) -> int:
    try:
        with gate.routing_state_lock():
            return operation(args, cfg)
    except OSError as exc:
        message = t("routing.state_error", detail=" ".join(str(exc).splitlines()))
        if args.json:
            _print_json({"error": message})
        else:
            print(message, file=sys.stderr)
        return 2


def _cmd_routing_local_check(args, cfg: Config) -> int:
    """routing local-check <名前>: ラッパーの起動直前チェック。

    status.json を読まずに /metrics を取りに行き、gate.judge_local と同じ
    判定を今この瞬間に対して行う。boost / reserve → exit 0、
    stop (待ちあり・届かない) → exit 3。理由は stderr に 1 行。
    routing mode (burn / off) には影響されない (起動可否のみを見る)。
    """
    entry = cfg.providers.local.get(args.name)
    if entry is None or not entry.enabled:
        print(t("cli.local_check.unknown", name=args.name), file=sys.stderr)
        return 2
    if os.environ.get("QUOTA_GATE_FORCE") == "1":
        print("quota-canvas: local:%s=boost(%s)" % (args.name, t("routing.local.forced")),
              file=sys.stderr)
        return 0
    now = datetime.now(timezone.utc)
    usage = providers.local.fetch_one(args.name, entry, now)
    if usage.error:
        print("quota-canvas: local:%s=stop(%s)" % (args.name, t("routing.local.unreachable")),
              file=sys.stderr)
        return 3
    verdict, _reason = gate.judge_local(providers.local.window_entry(usage))
    slots = usage.slots
    detail = "%s,%s" % (
        t("routing.local.slots", running=slots.running, capacity=slots.capacity),
        t("routing.local.waiting", waiting=slots.waiting))
    print("quota-canvas: local:%s=%s(%s)" % (args.name, verdict, detail), file=sys.stderr)
    return 3 if verdict == "stop" else 0


def _cmd_routing(args, cfg: Config) -> int:
    if args.routing_cmd == "local-check":
        return _cmd_routing_local_check(args, cfg)
    if args.routing_cmd == "line":
        return _cmd_routing_line(args, cfg)
    if args.routing_cmd == "pick":
        return _cmd_routing_pick(args, cfg)
    if args.routing_cmd == "check":
        return _cmd_routing_check(args, cfg)
    if args.routing_cmd == "mode":
        return _cmd_routing_state(args, cfg, _cmd_routing_mode_locked)
    if args.routing_cmd == "burn":
        return _cmd_routing_state(args, cfg, _cmd_routing_burn_locked)
    if args.routing_cmd == "hook":
        return _cmd_routing_hook(args, cfg)
    print(t("routing.usage"), file=sys.stderr)
    return 2


def _cmd_set_key(args) -> int:
    """set-key: API キーを login キーチェーンに保存 / --delete で削除する。

    ローカル LLM サーバーは REGISTRY に無いが `local:<名前>` を受け付ける
    (アカウント名は設定の [providers.local.<名前>] と同じ local:<名前>。
    名前の規則も設定と同じ gate.WORKER_NAME_RE で検証する)。
    """
    if args.provider.startswith("local:"):
        return _set_local_key(args.provider[len("local:"):], args)
    identity = account_identity(args.provider)
    if identity:
        base, name, pid = identity
        provider = providers.account_provider(ApiAccount(base, name, pid))
    else:
        provider = providers.REGISTRY.get(args.provider)
    if provider is None:
        return _fail(t("cli.set_key.unknown_provider", provider=args.provider,
                       choices=" / ".join(providers.REGISTRY)))
    if args.delete:
        # --delete は needs_key に関わらず受け付ける（要らなくなったキーを
        # 掃除できるように。項目が無ければ no-op）
        try:
            keychain.delete(provider.id)
        except keychain.KeychainError as exc:
            return _fail(str(exc))
        if args.json:
            _print_json({"provider": provider.id, "deleted": True})
        else:
            print(t("cli.set_key.deleted", name=provider.shown_name))
        return 0
    if not provider.needs_key:
        return _fail(t("cli.set_key.no_key_needed", name=provider.shown_name))
    key = _read_secret(t("cli.set_key.prompt", name=provider.shown_name))
    if not key:
        return _fail(t("cli.set_key.empty_key"))
    try:
        keychain.write(provider.id, key)
    except keychain.KeychainError as exc:
        return _fail(str(exc))
    if args.json:
        _print_json({"provider": provider.id, "stored": True})
    else:
        print(t("cli.set_key.stored", name=provider.shown_name,
                service=keychain.SERVICE, account=provider.id))
    return 0


def _cmd_muse_action_id(args) -> int:
    """muse-action-id: 解決済みの Action ID を 1 行で出す (app 連携)。"""
    from .providers import muse
    try:
        chunks = sys.stdin.read().splitlines() if args.chunks_stdin else None
        print(muse.action_id(refresh=args.refresh, chunks=chunks))
    except Exception as exc:  # noqa: BLE001 - 短い理由に変える
        return _fail(str(exc) or exc.__class__.__name__)
    return 0


def _cmd_muse_ingest(args) -> int:
    """muse-ingest: アプリの WebKit で取った応答を muse-usage.json に保存する。"""
    from .providers import muse
    if args.clear:
        try:
            muse.clear_usage_file()
        except OSError as exc:
            return _fail(str(exc))
        _print_json({"ok": True, "cleared": True})
        return 0
    if args.failure is not None:
        try:
            muse.ingest_failure(args.failure)
        except (OSError, ValueError) as exc:
            return _fail(str(exc))
        _print_json({"ok": True, "result": "failure"})
        return 0
    if args.status is None:
        return _fail(t("cli.muse_ingest.status_required"))
    body = sys.stdin.read(muse.INGEST_BODY_LIMIT + 1)
    if len(body) > muse.INGEST_BODY_LIMIT:
        return _fail(t("cli.muse_ingest.too_large"))
    try:
        kind = muse.ingest_usage(args.status, body)
    except OSError as exc:
        return _fail(str(exc))
    _print_json({"ok": True, "result": kind})
    return 0


def _set_local_key(name: str, args) -> int:
    """set-key local:<名前>: ローカル LLM サーバーのキーを保存 / --delete で削除。

    名前は [providers.local.<名前>] と同じ規則 (gate.WORKER_NAME_RE) で検証する。
    設定にまだ書いていない名前でも保存できる (先にキーを入れてから設定する)。
    """
    from .gate import WORKER_NAME_RE

    account = "local:" + name
    if not name or not WORKER_NAME_RE.fullmatch(name):
        return _fail(t("cli.set_key.bad_local_name", name=account))
    if args.delete:
        try:
            keychain.delete(account)
        except keychain.KeychainError as exc:
            return _fail(str(exc))
        if args.json:
            _print_json({"provider": account, "deleted": True})
        else:
            print(t("cli.set_key.deleted", name=account))
        return 0
    key = _read_secret(t("cli.set_key.prompt", name=account))
    if not key:
        return _fail(t("cli.set_key.empty_key"))
    try:
        keychain.write(account, key)
    except keychain.KeychainError as exc:
        return _fail(str(exc))
    if args.json:
        _print_json({"provider": account, "stored": True})
    else:
        print(t("cli.set_key.stored", name=account,
                service=keychain.SERVICE, account=account))
    return 0


# --------------------------------------------------------------------- main

def _add_config_arg(parser: argparse.ArgumentParser, default=argparse.SUPPRESS) -> None:
    parser.add_argument("--config", type=Path, default=default, metavar="PATH",
                        help=t("cli.help.config", default=DEFAULT_PATH))


def _early_language(argv) -> str:
    """main 冒頭の表示言語。設定ファイル (既定パス、または argv の --config)
    を tomllib で生読みし、display.language が "auto"/"ja"/"en" ならそれを
    使う。読めない・無い・不正なときは "auto" (macOS の言語設定)。これで
    設定を読む前に return する detect / set-key / refresh と、設定の検証
    エラー文も設定の言語で出る。"""
    args = sys.argv[1:] if argv is None else list(argv)
    path = DEFAULT_PATH
    for i, arg in enumerate(args):
        if arg == "--config" and i + 1 < len(args):
            path = Path(args[i + 1])
            break
        if arg.startswith("--config="):
            path = Path(arg.split("=", 1)[1])
            break
    try:
        with path.expanduser().open("rb") as fh:
            display = tomllib.load(fh).get("display", {})
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return "auto"
    lang = display.get("language") if isinstance(display, dict) else None
    return lang if lang in LANGUAGE_CHOICES else "auto"


def _sigterm_system_exit(signum, frame) -> None:
    raise SystemExit(128 + signum)


def cmd_claude_statusline() -> int:
    """Claude Code のステータスラインの JSON を stdin で受け取り、利用枠だけを残す。

    ステータスラインの表示を乱さないよう、stdout には何も出さない (結果は stderr)。
    """
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        result = providers.claude.ingest_statusline(raw, datetime.now(timezone.utc))
    except providers.CredentialError as exc:
        result = str(exc)
    except (ValueError, OSError, RecursionError) as exc:  # 入力の中身は出さない
        result = type(exc).__name__
    print("claude-statusline: %s" % result, file=sys.stderr)
    return 0 if result in ("saved", "unchanged", "stale", "no-data") else 1


def main(argv=None) -> int:
    early_choice = _early_language(argv)  # 本読みの前に argv の --config だけ拾う
    lang = detect_system_language() if early_choice == "auto" else early_choice
    set_language(lang or FALLBACK)
    parser = argparse.ArgumentParser(prog="quota-canvas", description="AI quota pacing on the TURZX screen")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--out", type=Path, help="also save each frame as this PNG")
    parser.add_argument("--no-screen", action="store_true", help="don't touch the USB screen")
    parser.add_argument("--history", type=Path, help="history file (default: ~/Library/Application Support/quota-canvas/history.jsonl)")
    parser.add_argument("--only", nargs="+", metavar="ID", help=t("cli.help.only"))
    _add_config_arg(parser, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    _add_config_arg(sub.add_parser("once", help="fetch, draw and exit"))
    p = sub.add_parser("run", help="keep the screen updated")
    p.add_argument("--interval", type=int, default=None,
                   help="seconds between usage fetches (default: config poll.interval, 900)")
    p.add_argument("--redraw", type=int, default=None,
                   help="seconds between redraws (default: config poll.redraw, 60)")
    _add_config_arg(p)
    p_config = sub.add_parser("config", help="show the effective config and available window ids")
    p_config.add_argument("--init", action="store_true",
                          help="create the config file from config.example.toml (never overwrites)")
    config_flags = p_config.add_mutually_exclusive_group()
    config_flags.add_argument("--json", action="store_true",
                              help=t("cli.help.json_config"))
    config_flags.add_argument("--set-json", action="store_true", dest="set_json",
                              help="read a full config object as JSON from stdin and save it")
    config_flags.add_argument("--apply-json", action="store_true", dest="apply_json",
                              help="merge original/edited JSON into the latest config")
    p_config.add_argument("--accept-loss", nargs="?", const=True, default=False, help="accept discarded config data and save a backup; optionally bind to source hash")
    _add_config_arg(p_config)
    p_notifications = sub.add_parser("notifications-plan", help="read notification snapshot JSON from stdin")
    _add_config_arg(p_notifications)
    p_detect = sub.add_parser("detect", help=t("cli.help.detect"))
    _add_config_arg(p_detect)
    detect_mode = p_detect.add_mutually_exclusive_group()
    detect_mode.add_argument("--service", choices=sorted(providers.REGISTRY),
                          help="detect only the named service without updating the cache")
    p_detect.add_argument("--json", action="store_true", help="print the result as JSON")
    detect_mode.add_argument("--cached", action="store_true",
                          help='answer from detect-cache.json when present '
                               '(with --json, prints {"cached_at", "services"})')
    p_doctor = sub.add_parser("doctor", help="diagnose saved fetch results and local credentials")
    p_doctor.add_argument("--json", action="store_true", help="print the diagnostic report as JSON")
    p_doctor.add_argument("--output", type=Path, metavar="PATH",
                          help="write the JSON report to a new file")
    p_doctor.add_argument("--config", type=Path, default=argparse.SUPPRESS, metavar="PATH",
                          help="read settings from this configuration file")
    p_key = sub.add_parser("set-key", help=t("cli.help.set_key"))
    p_key.add_argument("provider", metavar="PROVIDER", help="service id, e.g. glm")
    p_key.add_argument("--delete", action="store_true", help="remove the stored key")
    p_key.add_argument("--json", action="store_true", help="print the result as JSON")
    sub.add_parser("claude-statusline",
                   help="read Claude Code status line JSON from stdin and keep its rate_limits")
    p_mid = sub.add_parser("muse-action-id", help=t("cli.help.muse_action_id"))
    p_mid.add_argument("--refresh", action="store_true",
                       help="re-resolve the id instead of using the cache")
    p_mid.add_argument("--chunks-stdin", action="store_true",
                       help="read newline-separated chunk paths from stdin "
                            "and resolve from them without fetching the page HTML")
    p_ingest = sub.add_parser("muse-ingest", help=t("cli.help.muse_ingest"))
    ingest_mode = p_ingest.add_mutually_exclusive_group()
    ingest_mode.add_argument("--status", type=int, default=None, metavar="N",
                             help="HTTP status of the fetched response")
    ingest_mode.add_argument("--clear", action="store_true",
                             help="delete the stored usage file")
    ingest_mode.add_argument("--failure", default=None, metavar="STAGE",
                             help="record an app-side fetch failure stage")
    p_refresh = sub.add_parser("refresh",
                               help=t("cli.help.refresh", path=refresh_mod.REFRESH_REQUEST_PATH))
    p_refresh.add_argument("--json", action="store_true", help='print {"requested": true} as JSON')
    p_pick = sub.add_parser("pick", help=t("cli.help.pick"))
    p_pick.add_argument("--json", action="store_true",
                        help="print the recommendation as JSON (no recommendation: {\"recommendation\": null})")
    # export / summary: 保存済みの history.jsonl / periods.jsonl を読むだけ
    # (サービスへの取得はしない)。--history は全コマンド共通のグローバル引数。
    p_export = sub.add_parser("export", help=t("cli.help.export"))
    p_export.add_argument("--format", choices=EXPORT_FORMATS, default=None,
                          help=t("cli.help.export_format"))
    p_export.add_argument("--output", type=Path, default=None, metavar="PATH",
                          help=t("cli.help.export_output"))
    p_summary = sub.add_parser("summary", help=t("cli.help.summary"))
    p_summary.add_argument("--days", type=float, default=None, metavar="N",
                           help=t("cli.help.summary_days"))
    p_summary.add_argument("--json", action="store_true",
                           help="print the summary as JSON")
    p_summary.add_argument("--output", type=Path, default=None, metavar="PATH",
                           help=t("cli.help.export_output"))
    # routing: status.json だけを読む軽いコマンド (サービスへの取得はしない)。
    # 重い準備 (Poller / 画面) をしないよう、サブコマンドは共通の親パーサで受ける。
    p_routing = sub.add_parser("routing", help=t("cli.help.routing"))
    routing_common = argparse.ArgumentParser(add_help=False)
    routing_common.add_argument("--status", type=Path, default=None, metavar="PATH",
                                help=t("cli.help.routing_status", default=STATUS_PATH))
    routing_common.add_argument("--fallback-status", type=Path, default=None, metavar="PATH",
                                help=t("cli.help.routing_fallback", var="QUOTA_STATUS_FALLBACK"))
    routing_subs = p_routing.add_subparsers(dest="routing_cmd", required=True)
    p_line = routing_subs.add_parser("line", parents=[routing_common],
                                     help=t("cli.help.routing_line"))
    p_line.add_argument("--json", action="store_true", help="print the result as JSON")
    p_pick = routing_subs.add_parser("pick", parents=[routing_common],
                                     help="pick a model by purpose or list an existing group")
    purpose_picker.add_arguments(p_pick)
    p_check = routing_subs.add_parser("check", parents=[routing_common],
                                      help=t("cli.help.routing_check"))
    p_check.add_argument("name", metavar="NAME", help="worker name, e.g. glm")
    p_check.add_argument("--json", action="store_true", help="print the worker result as JSON")
    p_burn = routing_subs.add_parser("burn", help=t("cli.help.routing_burn"))
    p_burn.add_argument("name", nargs="?", default=None, metavar="NAME",
                        help="worker name, e.g. glm")
    p_burn.add_argument("action", nargs="?", default=None, metavar="ON|OFF",
                        help='"on" or "off"')
    p_burn.add_argument("--until", default=None, metavar="HH:MM|ISO",
                        help="burn until this time (default: next reset or manual off)")
    p_burn.add_argument("--json", action="store_true",
                        help='print the active entries as {"burn": [...]} as JSON')
    p_mode = routing_subs.add_parser("mode", help=t("cli.help.routing_mode"))
    p_mode.add_argument("name", nargs="?", metavar="NAME")
    p_mode.add_argument("mode", nargs="?", metavar="standard|burn|off")
    p_mode.add_argument("--until", default=None, metavar="HH:MM|ISO")
    p_mode.add_argument("--json", action="store_true")
    p_hook = routing_subs.add_parser("hook", parents=[routing_common],
                                     help=t("cli.help.routing_hook"))
    p_hook.add_argument("--event", default="SessionStart", metavar="NAME",
                        help="hookEventName to report (default: SessionStart)")
    # local-check だけは status.json ではなくサーバー本体に取りに行くので
    # routing_common (既定の status パス) を付けない。
    p_local = routing_subs.add_parser("local-check",
                                      help=t("cli.help.routing_local_check"))
    p_local.add_argument("name", metavar="NAME",
                         help="local server name, e.g. myserver")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s")

    # 常駐エンジンを起動しないコマンドを先に処理する
    if args.command == "notifications-plan":
        return _cmd_notifications_plan(args)
    if args.command == "detect":
        return _cmd_detect(args)
    if args.command == "set-key":
        return _cmd_set_key(args)
    if args.command == "muse-action-id":
        return _cmd_muse_action_id(args)
    if args.command == "claude-statusline":
        return cmd_claude_statusline()
    if args.command == "muse-ingest":
        return _cmd_muse_ingest(args)
    if args.command == "refresh":
        return _cmd_refresh(args)
    if args.command == "config":
        if args.init:
            return _init_config(args.config)
        if args.set_json:
            return _cmd_config_set_json(args)
        if args.apply_json:
            return _cmd_config_apply_json(args)

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        if args.command == "doctor":
            return _cmd_doctor(args, None)
        if args.command == "routing" and getattr(args, "routing_cmd", None) == "hook":
            # 壊れた設定でもセッション開始は止めない (fail-open、無出力)
            return 0
        if args.command == "config" and args.json:
            return _fail(str(exc))
        print(t("cli.config_error", detail=exc), file=sys.stderr)
        return 2

    if lang is None or cfg.display.language != early_choice:
        lang = set_language(cfg.display.language)  # ここから先の文言は display.language に従う
    if args.command == "config":
        return _cmd_config(args, cfg)
    if args.command == "doctor":
        return _cmd_doctor(args, cfg)
    if args.command == "pick":
        return _cmd_pick(args, cfg)  # 画面も status.json も触らないので先行して抜ける
    if args.command == "export":
        return _cmd_export(args, cfg)  # 保存済みの履歴を読むだけ (取得しない)
    if args.command == "summary":
        return _cmd_summary(args, cfg)  # 同じく保存済みの履歴だけを読む
    if args.command == "routing":
        # status.json を読むだけ (取得・描画なし) のため Poller / 画面の準備前に抜ける
        return _cmd_routing(args, cfg)

    history = History(args.history, retention_days=cfg.history.retention_days) \
        if args.history else History(retention_days=cfg.history.retention_days)
    poller = Poller(history, enabled=cfg.providers.enabled(), local=cfg.providers.local,
                    accounts=cfg.providers.accounts, status_path=STATUS_PATH,
                    kimicode_region=cfg.providers.active_kimicode_region)
    screen = None if args.no_screen else _open_screen()
    applied_brightness = _apply_brightness(screen, cfg, None)

    if args.command == "once":
        now = datetime.now(timezone.utc)
        usages = poller.fetch(now)
        cards = build_cards(usages, history, now, order=_window_order(args, cfg),
                            early_tolerance=cfg.pacing.early_tolerance, end_tolerance=cfg.pacing.end_tolerance,
                            provider_windows={name: cfg.providers.windows_for(name)
                                              for name in cfg.providers.windows},
                            sleep=cfg.pacing.sleep,
                            floor_percent=cfg.routing.floor_percent)
        try:
            burn = gate.load_burn(gate.BURN_PATH, now) if cfg.routing.enabled else {}
        except Exception as exc:
            log.warning("routing: %s", exc)
            burn = {}
        burning = _burn_providers(cfg, now, burn=burn,
                                  available={u.provider for u in usages})
        rec = recommend(usages, history, now, early_tolerance=cfg.pacing.early_tolerance,
                        end_tolerance=cfg.pacing.end_tolerance, sleep=cfg.pacing.sleep,
                        exclude=_monitor_providers(cfg, {u.provider for u in usages}), burn=burning)
        img = _render_frame(cards, now, cfg, _render_layout(cfg, cards),
                            recommendation=rec.text if rec else None, burn_mode=burning)
        _output(img, screen, args.out)
        return 0 if cards else 1

    usages: List[ProviderUsage] = []
    boundary_usages: List[ProviderUsage] = []
    next_fetch = 0.0
    next_draw = 0.0  # 次の描画期限 (monotonic)。ローカル枠の変化時は待たずに描く
    last_fetch: Optional[float] = None  # 最後に利用量を取り直した monotonic 時刻
    last_local_fetch: Optional[float] = None  # 最後にローカル枠だけを取り直した monotonic 時刻
    deferred_fetch: Optional[float] = None  # 延期した反映要求で取り直す monotonic 時刻
    refresh_handled_at: Optional[datetime] = None
    reset_fetches = ResetFetches()  # リセット境界ごとの追加取得の予定 (1 回だけ)
    # 公式 status 源 (Claude / Codex / Gemini) の障害情報。利用量の取得とは
    # 別の間隔 (service_status.STATUS_INTERVAL = 30 分、失敗時は 5 分) で
    # バックグラウンド取得し、描画・status.json には情報として添えるだけ
    # (routing / gate の判定は変えない)。[service_status].enabled = false なら
    # 取得も表示もしない。
    status_monitor: Optional[service_status.ServiceStatusMonitor] = \
        service_status.ServiceStatusMonitor() if cfg.service_status.enabled else None
    hook_runner = HookRunner()  # 実行は status.json 保存成功後だけ。hook 自体はバックグラウンド

    wake = ""  # 前回の待ちを打ち切った理由 ("refresh" / "config" / "display" / "" = 満了)
    started = time.monotonic()

    # --- Mac スリープ連携 (display.sleep_with_mac) ---------------------------
    # IOKit の on_sleep / on_wake は別スレッドから来るので、画面へのアクセスは
    # guard.lock で直列化する。再読み込み後の cfg は current 経由で共有する。
    guard = _ScreenGuard()
    current: Dict[str, Config] = {"cfg": cfg}

    def on_system_sleep() -> None:
        # システムスリープの直前 (監視スレッド): 明るさ 0 + 黒 1 枚で消灯する。
        # ここが戻るまで実際のスリープは始まらないので短く済ませる。ロックは
        # USB 操作のあいだだけ借りる。すぐ取れないときは消灯を諦める (スリープ
        # 自体は macpower 側が必ず IOAllowPowerChange で許可し、run ループが
        # 次の周回で再試行する)。
        try:
            cfg_now = current["cfg"]
            if not cfg_now.display.sleep_with_mac or cfg_now.display.paused:
                return
            if not guard.lock.acquire(timeout=5):
                log.warning("画面が使用中のためスリープ前の消灯を諦めます")
                return
            try:
                guard.system_asleep = True
                if not guard.dimmed:
                    guard.dimmed = _sleep_screen(screen)
            finally:
                guard.lock.release()
        except Exception:
            log.exception("スリープ前の画面消灯に失敗しました")

    def on_system_wake() -> None:
        # スリープからの復帰 (監視スレッド): 報告を解除するだけ。明るさの
        # 再設定と再描画は run ループ側が行う (guard.dimmed はループ側で解除)。
        try:
            with guard.lock:
                guard.system_asleep = False
        except Exception:
            log.exception("スリープ復帰の処理に失敗しました")

    def _sleep_mismatch() -> bool:
        # 待ち打ち切り用: 「眠っているか」と「消灯済みか」が食い違えば True。
        # ループを回した直後は必ず一致するので、ディスプレイのスリープ/復帰や
        # システムスリープからの復帰 (on_sleep で消灯済み → 起きた) で変化する。
        with guard.lock:
            system_asleep, dimmed = guard.system_asleep, guard.dimmed
        sleeping = current["cfg"].display.sleep_with_mac and (
            system_asleep or macpower.display_asleep())
        return bool(sleeping) != dimmed

    sleep_watch = _SleepWatchRetry(on_system_sleep, on_system_wake)
    daemon_output = _DaemonOutput()

    providers.claude.set_token_refresh(cfg.providers.claude_token_refresh)
    providers.codex.set_token_refresh(cfg.providers.codex_token_refresh)
    providers.grok.set_token_refresh(cfg.providers.grok_token_refresh,
                                     explicit=cfg.providers.grok_token_refresh_explicit)
    providers.gemini.set_token_refresh(cfg.providers.gemini_token_refresh)
    previous_sigterm = None
    if threading.current_thread() is threading.main_thread():
        previous_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _sigterm_system_exit)
    cache_pruner = CachePruner() if args.config is None and args.history is None else None
    first_cycle = True
    try:
        while True:
            sleep_watch.check()
            state_before_refresh = cfg._state
            cfg, reloaded, now_lang = _refresh_config(cfg)
            if cache_pruner is not None:
                if reloaded or (first_cycle and cfg._state == state_before_refresh):
                    cache_pruner.schedule(cfg)
                elif cache_pruner.run_if_stable(cfg, poller.store.path):
                    for key in removed_keys(poller.last_good, configured_keys(cfg)):
                        poller.last_good.pop(key, None)
            first_cycle = False
            if reloaded:
                hook_runner.invalidate()
                poller.enabled = cfg.providers.enabled()
                poller.local = cfg.providers.local
                poller.accounts = cfg.providers.accounts
                poller.kimicode_region = cfg.providers.active_kimicode_region
                # 保持期間を変えたときは、次の整理から新しい日数を使う
                # (値が変わったら解析キャッシュと整理のスロットルも捨てる)
                _apply_history_settings(poller.history, cfg)
                providers.claude.set_token_refresh(cfg.providers.claude_token_refresh)
                providers.codex.set_token_refresh(cfg.providers.codex_token_refresh)
                providers.grok.set_token_refresh(cfg.providers.grok_token_refresh,
                                                 explicit=cfg.providers.grok_token_refresh_explicit)
                providers.gemini.set_token_refresh(cfg.providers.gemini_token_refresh)
            current["cfg"] = cfg
            app_watchdog.check()  # 予期せず終了したメニューバーアプリの起動し直し (macOS のみ、失敗しても止まらない)
            now = datetime.now(timezone.utc)
            interval, redraw = _effective_poll(args, cfg)
            mono = time.monotonic()
            due = mono >= next_fetch
            # リセット境界の追加取得: 取得済みの窓の最も早い resets_at の
            # RESET_FETCH_DELAY 秒後は、通常の poll.interval を待たずに取り直す。
            # 同じ境界では 1 回だけ (ResetFetches が記録する)。生の usages を使う
            # (rolled_over をかけた表示用の値だと、境界を過ぎた瞬間に次の期間へ
            # 繰り越されてしまい、境界を検出できないため)。
            if reset_fetches.due(_boundary_usages(cfg, boundary_usages), now):
                due = True
            if now_lang != lang:
                # 表示言語が変わった周回: 取得済みの窓ラベルやエラー文が古い言語
                # のままなので、描き直しだけでなく取得間隔を待たずに取り直す
                # (429 のバックオフ中のサービスは poller が従来どおり延期する)。
                due = True
            lang = now_lang
            # 反映要求: 前回の取得から 30 秒以上あいていれば取り直す (HTTP 429 対策)。
            # 30 秒未満なら捨てずに、前回の取得の 30 秒後まで延期する (トークン更新の
            # 直後の要求が、後ろのサービスの取得時間ぶん早く届いても取りこぼさない)。
            # 設定変更だけのときは取り直さず、手元の利用量で描き直す。
            requested = wake == "refresh" and (last_fetch is None or mono - last_fetch >= REFRESH_MIN_GAP)
            if wake == "refresh" and not requested:
                deferred_fetch = last_fetch + REFRESH_MIN_GAP
                log.info("前回の取得から 30 秒未満のため、取り直しを 30 秒後まで延期します")
            if deferred_fetch is not None and mono >= deferred_fetch:
                requested = True
            # Mac が眠っている間 (sleep_with_mac のとき) は利用量を取りに行かない (各社 API
            # への無駄な問い合わせを避ける)。next_fetch はそのまま残すので、起きた直後の
            # ループで期限切れなら取り直す。
            with guard.lock:
                system_asleep = guard.system_asleep
            sleeping = cfg.display.sleep_with_mac and (
                system_asleep or macpower.display_asleep())
            if requested and sleeping and deferred_fetch is None:
                deferred_fetch = mono  # 眠っていて取れなかった要求は、起きた周回で取り直す
            # [service_status] を無効にした設定に切り替わったら取得も止める。
            if not cfg.service_status.enabled:
                status_monitor = None
            elif status_monitor is None:
                status_monitor = service_status.ServiceStatusMonitor()
            if not sleeping and status_monitor is not None:
                # 公式 status 源は利用量とは別の間隔でバックグラウンド取得する
                # (HTTP 待ちで描画を止めない。眠っている間は取りに行かない)。
                status_monitor.poll(now)
            service_entries = status_monitor.entries() \
                if status_monitor is not None else None
            fetched = False
            if (due or requested) and not sleeping:
                # 取得前の usages (この取得で確かめたはずの境界) を控えておき、
                # 取得の結果を見てから provider ごとに完了にする。失敗 (429・
                # stale_error 付きの last-good) やバックオフ中のスキップは完了に
                # しないので、その provider は次の成功まで境界を残す。
                reset_before = _boundary_usages(cfg, boundary_usages)
                usages = poller.fetch(now)
                if requested or deferred_fetch is not None:
                    refresh_handled_at = datetime.now(timezone.utc)
                boundary_usages = poller.boundary_usages
                reset_fetches.mark_result(reset_before, boundary_usages, now)
                last_fetch = time.monotonic()
                last_local_fetch = last_fetch  # 全体取得にはローカル枠も含まれる
                next_fetch = last_fetch + interval  # 取り直したら定期取得もそこから interval 後へ
                deferred_fetch = None
                fetched = True
                _update_detect_cache(usages, now)  # この周回の usages だけで更新 (追加取得なし)
            elif not sleeping and poller.due_transient_retries(now):
                # 一時的な通信失敗 (network error 等) の provider だけ短期再試行する。
                # 境界完了の記録は今回実際に成功した provider に限る。
                reset_before = _boundary_usages(cfg, boundary_usages)
                usages = poller.retry_transient(now, usages)
                boundary_usages = poller.boundary_usages
                if poller.last_retried_boundary:
                    _mark_retried_resets(reset_fetches, reset_before,
                                         poller.last_retried_boundary, now)
                    fetched = True
                    _update_detect_cache(usages, now)
            # ローカル LLM サーバーの並列枠だけは LOCAL_REFRESH 秒ごとに取り直す。
            # 他のサービスは poll.interval のまま。眠っている間は取りに行かない。
            local_changed = False
            if not poller.local:
                # [providers.local] を全部外したら、残っている古いローカル枠も消す
                usages = [u for u in usages if not u.provider.startswith("local:")]
            elif not sleeping and (
                    last_local_fetch is None or mono - last_local_fetch >= LOCAL_REFRESH):
                before = _local_state(usages)
                fresh = poller.fetch_local(now)
                last_local_fetch = time.monotonic()
                # provider が "local:" で始まるものだけを新しい結果に置き換える
                # (全体取得と同じく末尾に並べる)。
                usages = [u for u in usages if not u.provider.startswith("local:")] + fresh
                boundary_usages = [u for u in boundary_usages if not u.provider.startswith("local:")] + fresh
                local_changed = before != _local_state(usages)
            # local:<名前> は providers.<名前> の有効判定とは別 ([providers.local]
            # 側の enabled で fetch_all が既に絞っている) のでそのまま通す。
            # 取得の合間にリセット時刻をまたいでも、この周回の now でリセット済みにする
            enabled = cfg.providers.enabled()
            visible_usages = [_rolled_usage(u, now) for u in usages
                              if u.provider in enabled
                              or u.provider.startswith("local:")]
            pace_for = _window_pace_lookup(history, now, cfg.pacing.early_tolerance,
                                           cfg.pacing.end_tolerance, cfg.pacing.sleep)
            cards = build_cards(visible_usages, history, now, order=_window_order(args, cfg),
                                provider_windows={name: cfg.providers.windows_for(name)
                                                  for name in cfg.providers.windows},
                                floor_percent=cfg.routing.floor_percent, pace_for=pace_for)
            # status.json の "windows" (表示フィルタ前の全窓) 用。判定材料なので
            # [routing].enabled に関係なく毎周回作る (compute_pace は純粋計算だけ)。
            windows_all = all_window_paces(visible_usages, history, now, pace_for=pace_for)
            burn = None
            mode_valid = True
            if cfg.routing.enabled:
                try:
                    burn = gate.load_burn(gate.BURN_PATH, now)
                except Exception as exc:
                    log.warning("routing: %s", exc)
                    burn = {}
                    mode_valid = False
                if burn:
                    try:
                        status_for_check = build_status(cfg, cards, visible_usages, now, all_windows=windows_all, burn={})
                        expired = gate.reset_expired_burns(status_for_check, cfg.routing, burn, now)
                        clear_targets = {name: burn[name] for name in expired}
                        lock_targets = {}
                        for name, value in burn.items():
                            if value == gate.BURN_UNTIL_RESET:
                                target = gate.default_burn_until(status_for_check, cfg.routing, name, now)
                                if isinstance(target, gate.BurnTarget):
                                    lock_targets[name] = target
                        if clear_targets or lock_targets:
                            burn = gate.reconcile_burn(gate.BURN_PATH, clear_targets, lock_targets, now)
                    except Exception as exc:
                        log.warning("routing: %s", exc)
            off = None
            if cfg.routing.enabled:
                try:
                    off = gate.load_off(gate.OFF_PATH)
                except Exception as exc:
                    log.warning("routing off: %s", exc)
                    off = set()
                    mode_valid = False
            rec_mode = _recommendation_mode(cfg, now, off, burn) if mode_valid else None
            rec = recommend(visible_usages, history, now, pace_for=pace_for,
                            exclude=_monitor_providers(cfg, {u.provider for u in visible_usages}, off), burn=_burn_providers(cfg, now, burn=burn,
                                                 available={u.provider for u in visible_usages}))
            layout = _render_layout(cfg, cards)
            # 描画・送画・status.json は redraw 秒ごと。ただしローカル枠が変わった
            # 周回は redraw を待たずに描き直す。wake で起きた周回 (設定変更・反映
            # 要求・スリープ状態の変化) は従来どおり即描画する。
            draw = (sleeping or fetched or local_changed or wake != ""
                    or mono >= next_draw)
            if draw:
                if cfg.display.paused:
                    # 一時停止中: 画面には何も送らず status.json だけ更新する (frame.png はそのまま)
                    _write_app_files(cfg, cards, visible_usages, now, None, layout=layout,
                                     recommendation=rec, all_windows=windows_all,
                                     service_status=service_entries, hook_runner=hook_runner, burn=burn, recommendation_mode=rec_mode,
                                     refresh_handled_at=refresh_handled_at)
                elif sleeping:
                    # Mac が眠っている: 黒 1 枚と明るさ 0 を送ってからは黙る
                    # (frame.png はそのまま、status.json は更新し続ける)
                    with guard.lock:
                        if not guard.dimmed:
                            guard.dimmed = _sleep_screen(screen)
                    _write_app_files(cfg, cards, visible_usages, now, None, layout=layout,
                                     recommendation=rec, all_windows=windows_all,
                                     service_status=service_entries, hook_runner=hook_runner, burn=burn, recommendation_mode=rec_mode,
                                     refresh_handled_at=refresh_handled_at)
                else:
                    # ロックは USB 操作 (_open_screen / 明るさ / 送画) の短い区間だけで
                    # 使う。render と status.json への書き込みはロックの外で行う。
                    shift = SHIFTS[int((time.monotonic() - started) // SHIFT_EVERY.total_seconds()) % len(SHIFTS)]
                    img = _render_frame(cards, now, cfg, layout,
                                        recommendation=rec.text if rec else None,
                                        offset=shift, service_status=service_entries,
                                        burn_mode=_burn_providers(cfg, now, burn=burn or {},
                                                                  available={pu.provider for pu, _ in cards}))
                    sent = img
                    with guard.lock:
                        # ロックを取る直前に眠り始めたかもしれない: もう一度取り直して
                        # から送る。まだ眠っているなら dimmed を戻さず、通常フレームも
                        # 送らない (黒で消したままにする)。
                        if cfg.display.sleep_with_mac and (
                                guard.system_asleep or macpower.display_asleep()):
                            if not guard.dimmed:
                                guard.dimmed = _sleep_screen(screen)
                            sent = None
                        else:
                            if guard.dimmed:
                                # スリープから復帰: 明るさを設定し直してすぐ描き直す
                                guard.dimmed = False
                                applied_brightness = None
                            if screen is None and not args.no_screen:
                                screen = _open_screen()
                                if screen is not None:
                                    applied_brightness = None  # 新しく開いた画面には明るさを設定し直す
                            applied_brightness = _apply_brightness(screen, cfg, applied_brightness)
                            sent_to = daemon_output.send(img, screen, args.out)
                            if sent_to is not screen:
                                # 開き直した (または失った) 画面には明るさを設定し直す
                                applied_brightness = _apply_brightness(sent_to, cfg, None)
                            screen = sent_to
                    # 送ったフレームだけ frame.png に書く (黒で消したときはそのまま)
                    _write_app_files(cfg, cards, visible_usages, now, sent, layout=layout,
                                     recommendation=rec, all_windows=windows_all, offset=shift,
                                     service_status=service_entries, hook_runner=hook_runner, burn=burn, recommendation_mode=rec_mode,
                                     refresh_handled_at=refresh_handled_at)
                next_draw = time.monotonic() + redraw
            # 待ち時間を 1 秒刻みに分け、設定変更・反映要求・スリープ状態の変化を監視する。
            # 次の描画期限・次のローカル取得時刻・延期した取り直しの最も早いものまで待つ
            # (眠っている間はローカル取得も延期分も縮めない = 従来どおり redraw のまま)。
            now_mono = time.monotonic() if not sleeping else mono
            local_deadline = (last_local_fetch + LOCAL_REFRESH
                              if poller.local and last_local_fetch is not None else None)
            at = reset_fetches.next_at(_boundary_usages(cfg, boundary_usages)) if not sleeping else None
            retry_at = poller.next_transient_retry() if not sleeping else None
            wait = _poll_wait(redraw, sleeping, now_mono, mono, now, next_draw,
                              deferred_fetch, local_deadline, at, next_fetch,
                              retry_at=retry_at)
            wake = wait_for_wakeup(cfg, wait, _sleep_mismatch)
    finally:
        try:
            hook_runner.close()
        finally:
            if previous_sigterm is not None:
                signal.signal(signal.SIGTERM, previous_sigterm)



if __name__ == "__main__":
    sys.exit(main())
