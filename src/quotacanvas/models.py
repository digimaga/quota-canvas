"""Data shared by providers, pacing and the renderer."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum
import math
from typing import Dict, FrozenSet, Iterable, List, Optional, Tuple


# 振り分け判定 (status.json の "windows") にだけ載せ、パネルのカードには出さない窓の ID。
# display.windows で名指ししたときだけ表示する。
ROUTING_ONLY_WINDOWS = frozenset({"devin:free", "opencode:free"})

CLAUDE_BASE_WINDOW_KEYS = frozenset({"5h", "weekly"})

#: この長さ (秒) 以上の独立した窓を「30 日リセットの枠」とみなす (暦の月 28〜31 日も含む)
MONTHLY_MIN_SECONDS = 28 * 24 * 3600


def monthly_base_map(items: Iterable[Tuple[object, object, object, object]]) -> Dict[str, str]:
    """(窓 ID, provider, part_of, 長さ秒) の並びから {短期窓 ID: 同じ provider の 30 日枠 ID}。

    30 日リセットの枠 (OpenCode Go / Command Code Go の月間プールなど) を持つ
    provider (アカウント込みの ID) では、実質の上限は 30 日枠で、5 時間・週間は
    消費速度の上限にすぎない。カード表示 (cli)・振り分け判定 (gate)・余り通知
    (notifications) がこの対応で短期窓を 30 日枠基準に寄せる。
    内訳窓 (part_of 付き)・判定専用の別枠 (ROUTING_ONLY_WINDOWS)・長さ不明の窓は対象外。"""
    rows = []
    for ident, provider, part_of, length in items:
        if (not isinstance(ident, str) or not isinstance(provider, str) or part_of is not None
                or ident in ROUTING_ONLY_WINDOWS
                # 追加アカウントの判定専用窓 (opencode@work:free など) も別枠として外す
                or "%s:%s" % (provider.split("@", 1)[0], ident.partition(":")[2])
                in ROUTING_ONLY_WINDOWS
                or isinstance(length, bool)
                or not isinstance(length, (int, float)) or not math.isfinite(length)
                or length <= 0):
            continue
        rows.append((ident, provider, float(length)))
    bases: Dict[str, str] = {}
    for ident, provider, length in rows:
        if length >= MONTHLY_MIN_SECONDS:
            bases.setdefault(provider, ident)
    return {ident: bases[provider] for ident, provider, length in rows
            if length < MONTHLY_MIN_SECONDS and provider in bases}


@dataclass
class Window:
    """One rate-limit window of one service, as reported by its API."""

    provider: str          # "claude" | "codex" | "glm"
    key: str               # stable id within the provider, e.g. "weekly", "5h", "weekly_fable"
    label: str             # short display label, e.g. "週間", "5時間", "週間 Fable"
    used_percent: float    # 0-100
    resets_at: Optional[datetime]  # timezone-aware; None if unknown
    length: timedelta      # full window length (7d, 5h, ...)
    part_of: Optional[str] = None  # この窓が内訳として属する親窓の key。None なら独立した枠
    # rolled_over でリセット済みにした窓 (resets_at は推定値か None)。API の値ではない
    reset_estimated: bool = False

    @property
    def id(self) -> str:
        return f"{self.provider}:{self.key}"

    @property
    def remaining_percent(self) -> float:
        return max(0.0, 100.0 - self.used_percent)

    @property
    def starts_at(self) -> Optional[datetime]:
        return self.resets_at - self.length if self.resets_at else None

    def rolled_over(self, now: datetime) -> "Window":
        """リセット時刻を過ぎた窓を、リセット済み (使用 0%・次のリセット時刻) にして返す。

        API が古い期間の値を返し続ける間や、取得失敗で前回値を出している間も、
        リセット時刻を過ぎたら実際には使えるため、上限超過のまま見せない。
        次のリセット時刻は resets_at に窓の長さを足して now より後にした推定値
        (長さが 0 以下なら不明 = None)。reset_estimated で推定であることを示す。
        リセット時刻が未来・不明の窓はそのまま返す。
        """
        if self.resets_at is None or self.resets_at > now:
            return self
        length = self.length.total_seconds()
        if length <= 0:
            nxt = None
        else:
            periods = int((now - self.resets_at).total_seconds() // length) + 1
            nxt = self.resets_at + self.length * periods
        return replace(self, used_percent=0.0, resets_at=nxt, reset_estimated=True)


@dataclass
class ResetCredit:
    """One "rate-limit reset credit": a right to instantly reset the weekly
    window (Codex), or the 5-hour / weekly window (GLM Reset Card). Display
    only; quota-canvas never redeems it."""

    title: str
    granted_at: Optional[datetime]
    expires_at: Optional[datetime]


@dataclass
class Balance:
    currency: str
    amount: float
    label: Optional[str] = None
    text: Optional[str] = None   # 金額の代わりにそのまま出す表示文 (例: "残り 70%")


@dataclass
class LocalSlots:
    """ローカル LLM サーバー 1 台ぶんの並列枠の空き (/metrics)。

    残量 % やリセット時刻の概念は無い。running / waiting はサーバーの
    Prometheus 指標 (ラベル付きの行は合計)、capacity は設定値。
    """

    running: int           # 処理中のリクエスト数
    waiting: int           # 待ち行列に入っているリクエスト数
    capacity: int          # 設定で持つ並列数の上限 (サーバーは返さない)


@dataclass
class ProviderUsage:
    provider: str          # "claude" | "codex" | "glm" | "local:<名前>"
    name: str              # display name, e.g. "Claude Max"
    windows: List[Window] = field(default_factory=list)
    error: Optional[str] = None   # short reason when the fetch failed
    fetched_at: Optional[datetime] = None
    reset_credits: List[ResetCredit] = field(default_factory=list)
    retry_after: Optional[float] = None  # seconds to wait before retrying (HTTP 429 Retry-After)
    stale_error: Optional[str] = None    # current fetch failure while showing last good data
    balances: List[Balance] = field(default_factory=list)
    slots: Optional[LocalSlots] = None   # providers.local.<名前> の並列枠 (成功時)
    # 連続した失敗の開始時刻。成功へ戻るまで進めない。fetched_at は
    # last-good 表示中も成功値の時刻を保つ。
    failed_at: Optional[datetime] = field(default=None, kw_only=True)
    # 最新の失敗試行時刻 (failed_at は失敗開始のまま)。
    last_attempt_at: Optional[datetime] = field(default=None, kw_only=True)
    # 自動更新中の失敗だけが連続している期間の開始時刻。
    auto_refresh_started_at: Optional[datetime] = field(default=None, kw_only=True)
    # 項目はあるが利用率を取得できなかった窓。値はその応答にあるリセット時刻。
    missing_windows: Dict[str, Optional[datetime]] = field(default_factory=dict, kw_only=True)
    # missing_windows のうち、項目の中身がすべて空 (null) か、/usage の画面に見出しごと
    # 無かった窓。契約に無い窓の候補。
    blank_windows: FrozenSet[str] = field(default=frozenset(), kw_only=True)
    # Claude の 5h を実測できない間に引き継ぐ、同じログインで最後に 5h があると分かった時刻。
    short_measured_at: Optional[datetime] = field(default=None, kw_only=True)
    # 今回は見えない窓で、前回の実測で枯渇したことが分かっている期限。
    exhausted_window_resets: Dict[str, datetime] = field(default_factory=dict, kw_only=True)
    account_scope: Optional[str] = field(default=None, kw_only=True, repr=False, compare=False)
    # 失敗の種類 (providers._base.ErrorKind の値の文字列)。status.json の
    # provider_fetches に診断用として載せる。last-good.json には保存しない。
    # 既存の位置引数を壊さないよう末尾に置く。
    error_kind: Optional[str] = None


@dataclass
class Sample:
    """One stored observation of a window (for recent-rate and per-day analysis)."""

    window_id: str
    at: datetime           # timezone-aware
    used_percent: float
    resets_at: Optional[datetime]


class PaceStatus(str, Enum):
    OVER = "over"          # will run out before the reset at the projected rate
    TIGHT = "tight"        # projected to end close to 100%
    ON_TRACK = "on_track"  # roughly uses it up
    SPARE = "spare"        # projected to leave a lot unused
    EXHAUSTED = "exhausted"
    FRESH = "fresh"        # just reset and barely used: the window is open, too early to project
    UNKNOWN = "unknown"    # reset time missing or too little data


@dataclass
class Pace:
    window: Window
    status: PaceStatus
    elapsed_fraction: float             # 0-1 of the window elapsed
    ideal_used_percent: float           # elapsed_fraction * 100
    rate_per_day: Optional[float]       # projected consumption, % per day (smoothed)
    projected_end_percent: Optional[float]   # used at reset if the rate continues (may exceed 100)
    exhausts_at: Optional[datetime]     # when 100% is reached, if before the reset
    sustainable_per_day: Optional[float]     # % per day that uses exactly the rest by the reset
    adjust_percent: Optional[float]     # sustainable/rate - 1, in % (-40 = slow down 40%)
    daily_used: List[Optional[float]] = field(default_factory=list)
    # Per-day consumption (%) for each day of a multi-day window, oldest first, one entry
    # per day elapsed so far (today included). None where history doesn't cover that day.
    burst_rate_per_day: Optional[float] = None   # last-2h rate, only when clearly faster than rate_per_day
    burst_exhausts_at: Optional[datetime] = None  # when 100% is reached at the burst rate, if before the reset
    # (OpenCode Go / Command Code Go の短期窓カードは、30 日枠基準の表示に寄せたとき
    #  通常ペースで尽きる時刻もここに移す: cli._rebase_short_pace)
    previous_used: Optional[float] = None         # final used % of the previous period (filled by cli)
    # advice = "bedtime" のときだけ載る: 次に寝る時刻 (リセットのほうが先なら None、
    # 睡眠中は None = 従来どおりリセット基準の表示)。表示側の締切「寝るまで」用。
    bedtime_at: Optional[datetime] = None
    # 表示用の「1日あたり」の許容量 (%/暦日): (100-used) / リセットまでの壁時計の
    # 日数。sustainable_per_day は起きている時間基準 (pacing.sleep 設定時は暦の
    # 1 日より短い) で rate との比較 (adjust) に使う。表示は暦の 1 日あたりが正しい。
    allowance_per_day: Optional[float] = None
    projected_leftover: Optional[float] = None  # predicted unused percentage points
    leftover_tolerance: Optional[float] = None  # tolerance at this point in the window
    # 1 日以上の窓で、使用率が整数 (端数切り捨て・丸めで最大 1% 低く見えている) のとき、
    # 1% 多く使っていたと仮定してもリセット前に 100% に届く時刻。status が over 以外のときだけ。
    # 振り分け判定 (gate.py) が境界での go を避けるために使う。表示の status は変えない。
    cautious_exhausts_at: Optional[datetime] = None
    # 30 日リセットの枠を持つ provider の短期窓 (5 時間・週間) のカードだけに載る、
    # 同じアカウントの 30 日枠の Pace。アドバイス行 (余る見込み・1日あたり) を
    # この Pace で出す (cli._rebase_short_pace)。表示専用。
    advice_basis: Optional["Pace"] = None
