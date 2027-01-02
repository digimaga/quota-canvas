"""PIL renderer: AI-service quota + pace panels for the 1920x462 TURZX canvas.

Depends only on Pillow and the shared dataclasses in ``quotacanvas.models``.
Pacing lives in ``pacing``; the caller computes one ``Pace`` per window and
passes ``(ProviderUsage, Pace)`` pairs already sorted in display order.
A provider whose fetch failed is passed with ``pace=None`` and is drawn as a
compact gray error panel.

Layout is slot based (``PanelSpec``): panels are assembled into equal-width
columns (``group_columns`` -- the same rule the config validator uses), at
most 5 columns for manual placement (``MAX_COLUMNS``); ``auto_layout`` keeps
its 4-column layout (``AUTO_COLUMNS``). A large panel fills one column; a
small panel goes into the bottom
row of the previous column when that column is a half-filled small column,
otherwise it starts a new column as its top row. A small slot with
``main=""`` (or an id that cannot be resolved) stays empty and keeps its
position. A panel is one main frame (a Window + its Pace) plus up to 3 sub
frames (large panels only). ``main = "calendar"`` (manual placement only)
draws the current month with per-service reset-day marks instead
(``_draw_calendar``).
"""

from __future__ import annotations

import calendar as _cal
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, AbstractSet, Collection, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .accounts import account_identity, base_provider
from .platform_support import appearance
from .i18n import t
from .models import Balance, Pace, PaceStatus, ProviderUsage, Window

if TYPE_CHECKING:
    from PIL import Image, ImageFont

__all__ = ["render", "render_error", "advice_text", "auto_layout", "group_columns",
           "PanelSpec", "BRAND_COLORS", "CANVAS_W", "CANVAS_H",
           "MAX_COLUMNS", "MAX_SERVICES", "CALENDAR_MAIN", "WEEK_STARTS",
           "weekday_column", "weekday_columns", "month_weeks", "calendar_marks"]


@dataclass
class PanelSpec:
    """Placement of one panel, as coming from the config."""

    main: str               # window id ("claude:weekly"), provider id
                            # ("gemini"; error display / auto main pick) or
                            # CALENDAR_MAIN ("calendar"; 月間カレンダー 1 枚)
    subs: List[str] = field(default_factory=list)   # window ids, large only
    size: str = "large"     # "large" | "small" | desktop-only "slim"
    # small のときだけ: 2 本目のバー (5 時間・日次など短い窓) を出すか。
    # None = 自動 (SECOND_BAR_AUTO のサービスだけ)、True = 出す、False = 出さない
    second_bar: Optional[bool] = None
    # 2 本目に出す窓 ID (同じサービス)。None = 自動 (_resolve_second)
    second_window: Optional[str] = None

CANVAS_W = 1920
CANVAS_H = 462

#: layout.panels の main の特別値: 今日の属する月のカレンダーを描くパネル。
#: 窓を持たない 1 枚なので subs は持たない (指定されても無視)。
CALENDAR_MAIN = "calendar"
WEEK_STARTS = ("sunday", "monday")   # display.week_start の値

# --------------------------------------------------------------- palette ----

BG = (11, 13, 18)          # #0B0D12
CARD_BG = (21, 24, 33)     # #151821
TRACK = (38, 43, 56)       # empty bar track
DIVIDER = (37, 42, 55)
TEXT = (233, 236, 244)
TEXT_DIM = (154, 160, 172)
TEXT_FAINT = (108, 114, 126)
WHITE = (246, 248, 252)
BLACK = (0, 0, 0)

RED = (240, 97, 109)       # OVER / EXHAUSTED
YELLOW = (250, 178, 25)    # burst (直近の加速) の警告 / 取得失敗中表示
PURPLE = (116, 102, 224)   # ON_TRACK / TIGHT
GREEN = (163, 230, 53)     # SPARE  #A3E635 (lime; distinct from codex green)
BURN = (21, 128, 61)
BURN_TEXT = (34, 197, 94)
GRAY = (138, 143, 152)     # UNKNOWN
# 監視のみ (振り分けで使わないと決めたサービス)。赤 (超過) でも緑 (余裕) でも
# 紫 (順調) でも灰 (判定待ち) でもない、くすんだ鋼青。「使う候補ではない」ことを
# 状態語の代わりに示すので、残量が余裕でもペース超過でも同じ色にする。
MONITOR = (107, 136, 168)  # #6B88A8

# Per-service theme colors used for gauge fills and the name dot.
# State colors stay reserved for badge / advice / left band / prediction hatch
# (and red / green on the % numbers when over / spare,
# unless percent_colors is off).
BRAND_COLORS = {
    "claude": "#D97757",
    "codex": "#10A37F",
    "glm": "#3B82F6",
    "grok": "#E5E7EB",
    "gemini": "#8E75F0",
    "openrouter": "#8B5CF6",
    "deepseek": "#4D6BFE",
    "kimi": "#18A999",
    "kimicode": "#586DEB",
    "opencode": "#EC4899",
    "devin": "#0EA5E9",
    "muse": "#F59E0B",
    "opendesign": "#84CC16",
    "commandcode": "#F97316",
    "vercel": "#FFFFFF",
    "fireworks": "#FF4D2E",
    # ローカル LLM サーバー (providers.local.<名前>、provider id "local:<名前>")
    # は窓と違って状態色 (空き/満杯/待ち) が主体なので、名前のドットは落ち着いた
    # シアン 1 色に寄せる。[providers.local.<名前>].color で台ごとに上書き可
    # (cli._brand_colors が "local:<名前>" キーで渡してくる)。
    "local": "#22D3EE",
}
_BRAND_DEFAULT = (154, 163, 175)  # #9CA3AF for unknown services


def _hex_color(h):
    # type: (str) -> tuple
    """'#RRGGBB' (or 'RRGGBB') -> (r, g, b)."""
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


# 内訳 (Window.part_of 付きの窓) の固定パレット。parts の並び順で割り当て、
# 足りなくなったら先頭に戻って繰り返す。
_PART_COLORS = [_hex_color(h) for h in ("#A78BFA", "#F59E0B", "#22D3EE")]


def _brand_color(colors, provider):
    # type: (Optional[dict], str) -> tuple
    """Theme color for `provider`: caller override first, then BRAND_COLORS,
    then the neutral gray default. local:<名前> は個別指定が無ければ "local"
    の色 (ローカルサーバーは名前が設定依存なので 1 色に統一)。"""
    base = base_provider(provider)
    c = (colors or {}).get(provider) or (colors or {}).get(base) or BRAND_COLORS.get(base)
    if c is None and provider.startswith("local:"):
        c = BRAND_COLORS.get("local")
    if c is None:
        return _BRAND_DEFAULT
    if isinstance(c, str):
        return _hex_color(c)
    return tuple(c)

# 描画時に言語が決まる文字列はモジュール読み込み時に確定させない:
# 定数は文言キーだけ持ち、描画時に t() で解決する
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
           "sep", "oct", "nov", "dec")


def _weekday(dt):
    # type: (datetime) -> str
    """ローカル曜日名 (ja: 月..日 / en: Mon..Sun)。"""
    return t("render.weekday." + _WEEKDAYS[dt.weekday()])


_STATUS_COLOR = {
    PaceStatus.OVER: RED,
    PaceStatus.EXHAUSTED: RED,
    PaceStatus.TIGHT: PURPLE,  # 予測使い残しが許容幅の半分以下
    PaceStatus.ON_TRACK: PURPLE,
    PaceStatus.SPARE: GREEN,
    PaceStatus.FRESH: GREEN,   # リセット直後で枠が開いている: spare と同じ緑系
    PaceStatus.UNKNOWN: GRAY,
}
# 値は文言キー (render.badge.*)。status.py も同じキーを使う
_STATUS_BADGE = {
    PaceStatus.OVER: "render.badge.over",
    PaceStatus.EXHAUSTED: "render.badge.exhausted",
    PaceStatus.TIGHT: "render.badge.tight",
    PaceStatus.ON_TRACK: "render.badge.on_track",
    PaceStatus.SPARE: "render.badge.spare",
    PaceStatus.FRESH: "render.badge.fresh",
    PaceStatus.UNKNOWN: "render.badge.unknown",
}


# 残り% (使用%) の数字の色: 超過・枯渇は赤、余裕ありは緑、
# それ以外 (tight / on_track / fresh / unknown) は白。
# render(percent_colors=False) なら全部白
_NUM_COLOR = {
    PaceStatus.OVER: RED,
    PaceStatus.EXHAUSTED: RED,
    PaceStatus.SPARE: GREEN,
}


def _num_color(s, st, default=WHITE):
    # type: (_S, PaceStatus, tuple) -> tuple
    if not s.percent_colors:
        return default
    return _NUM_COLOR.get(st, default)


def _badge(st):
    # type: (PaceStatus) -> str
    """ステータスバッジの文言 (現在の言語)。"""
    return t(_STATUS_BADGE[st])


def _badge_short(st):
    # type: (PaceStatus) -> str
    """サブ行の状態の短い文言 (全角 2 文字)。"""
    return t(_STATUS_BADGE[st].replace("badge.", "badge_short.", 1))


def _sub_status(st):
    # type: (PaceStatus) -> PaceStatus
    """サブ行ではリセット直後を余裕ありとして扱う (文言・色とも)。"""
    return PaceStatus.SPARE if st == PaceStatus.FRESH else st


#: 公式 status 源の障害を、サービス名の横に小さく添える印の色。unknown と
#: operational は印を出さない (render が service_status を見て判断する)。
_SERVICE_MARK_COLOR = {"degraded": YELLOW, "outage": RED}
_SERVICE_MARK_TRI = 11        # 三角形の幅 (px)
_SERVICE_MARK_TEXT_GAP = 4    # 三角形と文言の間
_SERVICE_MARK_LABEL_GAP = 6   # 印と窓ラベルの最低限の隙間 (px)
_SERVICE_MARK_FONT = ("w6", 11)


def _service_mark(s, provider):
    # type: (_S, str) -> Optional[tuple]
    """provider の障害印 (色, 文言) を返す。印を出さない状態なら None。

    前回の成功値のまま (stale) のときは色を淡くする: 値が古いことを、
    印の形を変えずに示す (状態語は前回取得時のまま)。"""
    state = s.service_status.get(provider)
    color = _SERVICE_MARK_COLOR.get(state)
    if color is None:
        return None
    if provider in s.service_status_stale:
        color = _mix(color, CARD_BG, 0.55)
    return color, t("render.service_status." + state)


def _service_mark_width(s, mark):
    # type: (_S, Optional[tuple]) -> float
    """印の全幅 (前の余白を含む)。名前に使える幅を先に詰めるために使う。"""
    if mark is None:
        return 0.0
    _color, label = mark
    font = F(*_SERVICE_MARK_FONT)
    return (s.lead_gap(6) + _SERVICE_MARK_TRI + _SERVICE_MARK_TEXT_GAP
            + s.textlength(label, font=font))


def _draw_service_mark(s, x, cy, mark):
    # type: (_S, float, float, tuple) -> None
    """サービス名の右に、上向きの小さな三角形と短い文言を状態色で描く。"""
    color, label = mark
    tri = _SERVICE_MARK_TRI
    s.polygon([(x, cy + 5), (x + tri / 2.0, cy - 5), (x + tri, cy + 5)],
              fill=color)
    font = F(*_SERVICE_MARK_FONT)
    s.text((x + tri + _SERVICE_MARK_TEXT_GAP, cy), label, font=font,
           fill=color, anchor="lm")


# ----------------------------------------------------------------- fonts ----

_font_cache = {}  # type: dict


def F(weight, size):
    # type: (str, int) -> ImageFont.FreeTypeFont
    """Load a Hiragino Kaku Gothic face, cached."""
    key = (weight, size)
    font = _font_cache.get(key)
    if font is not None:
        return font
    from PIL import ImageFont

    font = None
    for path in appearance.font_paths(weight):
        try:
            font = ImageFont.truetype(path, size)
            break
        except OSError:
            continue
    if font is None:
        font = ImageFont.load_default()
    _font_cache[key] = font
    return font


# ---------------------------------------------------------------- painter ---

#: 文言の中の区切り。描くときに render(separator=...) へ置き換える。
SEP = " · "


def default_separator():
    # type: () -> str
    """表示言語の既定の区切り (日本語「／」、英語「 · 」)。"""
    return t("render.separator")


class _S(object):
    """ImageDraw wrapper applying a global pixel offset (burn-in shift)."""

    def __init__(self, img, offset, scale=1.0):
        # type: (Image.Image, Tuple[int, int], float) -> None
        from PIL import ImageDraw

        self.d = ImageDraw.Draw(img)
        self.percent_colors = True  # % の数字を状態色にするか (render が設定)
        self.sep = None  # 文の区切り。None なら文言の " · " のまま (render が設定)
        self.monitor_only = frozenset()  # 監視のみの provider (render が設定)
        self.burn_mode = frozenset()
        self.credit_in_use = frozenset()  # クレジット残高で使える provider (render が設定)
        self.service_status = {}  # 公式 status 源の状態 {provider: state} (render が設定)
        self.service_status_stale = frozenset()  # 前回値のままの provider (render が設定)
        self.ox = int(offset[0])
        self.oy = int(offset[1])
        self.scale = scale
        self.scaled_fonts = {}
        self.text_widths = {}

    def _font(self, font):
        if self.scale == 1.0 or not hasattr(font, "font_variant"):
            return font
        if font not in self.scaled_fonts:
            self.scaled_fonts[font] = font.font_variant(size=max(1, round(font.size * self.scale)))
        return self.scaled_fonts[font]

    def _p(self, xy):
        n = len(xy)
        if n == 2:
            return ((xy[0] + self.ox) * self.scale, (xy[1] + self.oy) * self.scale)
        return tuple((v + (self.ox if i % 2 == 0 else self.oy)) * self.scale
                     for i, v in enumerate(xy))

    def _b(self, box):
        return self._p(box)

    def _t(self, txt):
        """文言の区切り " · " (先頭の "· " も) を self.sep に置き換える。"""
        if self.sep is None or self.sep == SEP:
            return txt
        if txt.startswith(SEP.lstrip()):
            return self.sep.lstrip() + txt[len(SEP.lstrip()):].replace(SEP, self.sep)
        return txt.replace(SEP, self.sep)

    def lead_gap(self, gap):
        """"· 週間" のように区切りで始まる文字列の前の余白。区切りが空白で
        始まらない (全角「／」など) ときは文字自体に余白があるので詰める。"""
        if self.sep is None or self.sep.startswith(" "):
            return gap
        return 2

    def text(self, xy, txt, font, fill, anchor=None):
        self.d.text(self._p(xy), self._t(txt), font=self._font(font), fill=fill,
                    anchor=anchor)

    def textlength(self, txt, font):
        txt = self._t(txt)
        font = self._font(font)
        # _fit_text は1文字ずつ省略する。長文の途中経過をすべて保持しない。
        if len(txt) > 128:
            return self.d.textlength(txt, font=font) / self.scale
        key = (txt, font)
        if key not in self.text_widths:
            self.text_widths[key] = self.d.textlength(txt, font=font) / self.scale
        return self.text_widths[key]

    def line(self, box, fill, width=1):
        self.d.line(self._p(box), fill=fill, width=max(1, round(width * self.scale)))

    def rectangle(self, box, fill=None, outline=None, width=1):
        self.d.rectangle(self._b(box), fill=fill, outline=outline, width=max(1, round(width * self.scale)))

    def polygon(self, pts, fill=None, outline=None):
        self.d.polygon([self._p(p) for p in pts], fill=fill, outline=outline)

    def rrect(self, box, radius=0, fill=None, outline=None, width=1, corners=None):
        try:
            self.d.rounded_rectangle(self._b(box), radius=radius * self.scale, fill=fill,
                                     outline=outline, width=max(1, round(width * self.scale)), corners=corners)
        except TypeError:  # Pillow < 9.1 has no `corners`
            self.d.rounded_rectangle(self._b(box), radius=radius * self.scale, fill=fill,
                                     outline=outline, width=max(1, round(width * self.scale)))


def _text_bbox(s, xy, txt, font, anchor):
    # type: (_S, Tuple[float, float], str, ImageFont.FreeTypeFont, str) -> Tuple[float, float, float, float]
    """bbox of `txt` as s.text would draw it (global offset removed, so the
    result is in the caller's local coordinates)."""
    bb = s.d.textbbox(s._p(xy), s._t(txt), font=s._font(font),
                      anchor=anchor)
    return (bb[0] / s.scale - s.ox, bb[1] / s.scale - s.oy,
            bb[2] / s.scale - s.ox, bb[3] / s.scale - s.oy)


# ------------------------------------------------------------- primitives ---

def _mix(c1, c2, t):
    return tuple(int(round(c1[k] * (1.0 - t) + c2[k] * t)) for k in range(3))


def _dim(color, t=0.55):
    """Blend a state color toward the background."""
    return _mix(color, BG, t)


# カレンダーパネルの土日 (日曜=赤系 / 土曜=青系)。控えめに: 状態色 (RED など)
# そのものではなく通常の数字に近い色に少し乗せる。曜日見出しはさらに薄める。
_CAL_SUN = _mix(RED, WHITE, 0.40)
_CAL_SAT = _mix((74, 128, 240), WHITE, 0.30)
_CAL_HEAD_SUN = _mix(_CAL_SUN, TEXT_FAINT, 0.30)
_CAL_HEAD_SAT = _mix(_CAL_SAT, TEXT_FAINT, 0.30)


def _on(color):
    """Readable text color on top of `color`."""
    luma = 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]
    return (20, 21, 26) if luma > 150 else WHITE


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _fit_font(s, text, weight, size, max_w, min_size=12):
    # type: (_S, str, str, int, float, int) -> ImageFont.FreeTypeFont
    """Largest font <= `size` whose rendering of `text` fits `max_w`."""
    size = int(size)
    while size > min_size:
        font = F(weight, size)
        if s.textlength(text, font=font) <= max_w:
            return font
        size -= 1
    return F(weight, min_size)


def _fit_text(s, text, weight, size, max_w, min_size=11):
    # type: (_S, str, str, int, float, int) -> Tuple[ImageFont.FreeTypeFont, str]
    """Shrink, then ellipsize, so `text` fits `max_w`.

    残り幅が「…」1 文字にも満たない (0 以下を含む) ときは空文字を返す。
    「1 文字 + …」を必ず返すと、狭い列でカードの端を越えてしまうため。"""
    font = _fit_font(s, text, weight, size, max_w, min_size)
    if s.textlength(text, font=font) <= max_w:
        return font, text
    if max_w <= 0 or s.textlength("…", font=font) > max_w:
        return font, ""
    while len(text) > 1 and s.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    shown = text + "…"
    return (font, shown) if s.textlength(shown, font=font) <= max_w \
        else (font, "")


# ------------------------------------------------------------ text format ---

def _local(dt):
    return dt.astimezone() if dt is not None else None


def _fmt_clock(dt):
    """Header date and time in the display language."""
    return _fmt_dt(dt)


def _fmt_dt(dt):
    l = _local(dt)
    return t("render.date.full", weekday=_weekday(l),
             month=t("render.month." + _MONTHS[l.month - 1]), day=l.day,
             hour=l.hour, minute=l.minute)


def _fmt_span(td):
    """5日 2時間 / 2時間13分 / 45分"""
    if td is None:
        return "--"
    sec = max(0, int(td.total_seconds()))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d > 0:
        return t("render.span.dh", d=d, h=h) if h > 0 \
            else t("render.span.d", d=d)
    if h > 0:
        return t("render.span.hm", h=h, m=m) if m > 0 \
            else t("render.span.h", h=h)
    return t("render.span.m", m=m)


def _finite(x):
    # type: (object) -> bool
    """True if `x` can be treated as a finite number (NaN / inf are not)."""
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


def _fmt_num(x):
    # type: (float) -> str
    if not _finite(x):
        return "?"              # 不明 (NaN / inf) を 0 などの正常値に見せない
    s = "%.1f" % float(x)
    if s.endswith(".0"):
        s = s[:-2]
    return s


def _round(x):
    # type: (float) -> Optional[int]
    """Round half up; None for a non-finite value (relative to _fmt_num)."""
    if not _finite(x):
        return None
    return int(math.floor(float(x) + 0.5))


def _num(x):
    # type: (float) -> str
    """Percentage body for "{pct}%" templates ("?" when unknown)."""
    v = _round(x)
    return "?" if v is None else str(v)


def _pct(x):
    # type: (float) -> str
    """Whole percentage for display ("?" when unknown)."""
    v = _round(x)
    return "?" if v is None else "%d%%" % v


def _window_pct(win, gauge):
    # type: (Window, str) -> str
    """Window percentage for display; unknown if used_percent is non-finite.

    Window.remaining_percent は max(0, 100 - NaN) で 0 になるため、NaN を
    「0% 残り」と描かないよう元の used_percent を見る。"""
    if not _finite(win.used_percent):
        return "?"
    return _pct(win.remaining_percent if gauge == "remaining"
                else win.used_percent)


# --------------------------------------------------------- reset credits ---
# Codex の「リセット権」(週間枠を即リセットできる権利) の表示。閲覧のみで、
# 権利を使う (消費する) 操作はこのアプリには存在しない。

_CREDIT_MAX_ROWS = 2    # 詳しく並べるのは期限の近い 2 件まで (残りは「ほか N 回」、総数は見出し)


def _tz_label(now):
    # type: (datetime) -> str
    """見出しの括弧内に入れるローカルタイムゾーン略称 (例 "JST")。
    略称が取れないときは UTC±HH:MM。"""
    l = _local(now)
    try:
        name = l.tzname()
    except Exception:
        name = None
    if name:
        return str(name)
    off = l.utcoffset() or timedelta()
    minutes = int(round(off.total_seconds() / 60.0))
    return "UTC%+03d:%02d" % (minutes // 60, abs(minutes) % 60)


def _fmt_dt_short(dt):
    """10/30 03:45 (曜日なしの短い形、コンパクト表示用)"""
    l = _local(dt)
    return t("render.date.short", month=t("render.month." + _MONTHS[l.month - 1]),
             day=l.day, hour=l.hour, minute=l.minute)


def _fmt_time_short(dt, now=None):
    # type: (datetime, Optional[datetime]) -> str
    """_fmt_dt_short の日付省略形: `dt` が `now` と同じ日 (ローカル) なら
    "21:52" だけ、違う日なら "10/26 03:45"。burst の尽きる時刻など、今から
    数時間以内の見込み時刻の表示に使う (リセット権など既存の表示は変更しない)。"""
    l = _local(dt)
    if now is not None:
        ln = _local(now)
        if (l.year, l.month, l.day) == (ln.year, ln.month, ln.day):
            return "%02d:%02d" % (l.hour, l.minute)
    return _fmt_dt_short(dt)


def _credit_row(credit, now):
    # type: (object, datetime) -> Tuple[str, tuple]
    """1 権利ぶんの行 "(10/30 (木) 03:45 まで · あと 5日5時間", 色)。
    色: 残り 24 時間未満は赤、2 日未満は黄。"""
    if credit.expires_at is None:
        return t("render.credit.no_expiry"), TEXT_FAINT
    rem = credit.expires_at - now
    if rem < timedelta(hours=24):
        col = RED
    elif rem < timedelta(days=2):
        col = YELLOW
    else:
        col = TEXT
    return t("render.credit.row", dt=_fmt_dt(credit.expires_at),
             span=_fmt_span(rem)), col


def _credit_compact(credits):
    # type: (Sequence[object]) -> str
    """1 行に縮めた形 "リセット権 2回 · 最短 10/30 03:45"。"""
    txt = t("render.credit.count", n=len(credits))
    first = credits[0]
    if first.expires_at is not None:
        txt += " " + t("render.credit.next", dt=_fmt_dt_short(first.expires_at))
    return txt


def _credit_rows(credits, now):
    # type: (Sequence[object], datetime) -> List[Tuple[str, tuple]]
    """見出しの下に並べる行 (期限の近いものから最大 _CREDIT_MAX_ROWS 行 + 残り数)。"""
    rows = [_credit_row(c, now) for c in credits[:_CREDIT_MAX_ROWS]]
    rest = len(credits) - len(rows)
    if rest > 0:
        rows.append((t("render.credit.more", n=rest), TEXT_FAINT))
    return rows


def _draw_reset_credits(s, tx0, cw, gap_top, limit, credits, now):
    # type: (_S, float, float, float, float, Sequence[object], datetime) -> None
    """ゲージの下〜アドバイス行 (またはサブ行) の上の空き帯 [gap_top, limit]
    にリセット権を描く。見出し + 最大 2 行 + 「ほか N 回」が入らないときは
    1 行のコンパクト表示 ("リセット権 2回 · 最短 10/30 03:45") に縮める。"""
    rows = _credit_rows(credits, now)
    n_lines = 1 + len(rows)  # + 見出し
    avail = limit - gap_top
    lh = avail / float(n_lines)
    if lh < 19.0 or avail < 24.0:
        # 入りきらない: 見出し 1 行だけに縮める
        if avail >= 22.0:
            cf, shown = _fit_text(s, _credit_compact(credits), "w6", 15, cw,
                                  min_size=10)
            s.text((tx0, gap_top + 11.0), shown, font=cf,
                   fill=TEXT_DIM, anchor="lm")
        return
    lh = min(lh, 26.0)
    cy = gap_top + lh / 2.0   # 上詰め (サブ行と同じくゲージの直下から)
    head = t("render.credit.head", n=len(credits), tz=_tz_label(now))
    hf, head = _fit_text(s, head, "w6", 15, cw, min_size=11)
    s.text((tx0, cy), head, font=hf, fill=TEXT, anchor="lm")
    for txt, col in rows:
        cy += lh
        f, shown = _fit_text(s, txt, "w4", 14, cw, min_size=10)
        s.text((tx0, cy), shown, font=f, fill=col, anchor="lm")


# ------------------------------------------------------------ pace helpers --

def _elapsed_line(mp, now, total=True):
    """経過の表示 "1時間経過 / 7日" (total=False なら "1時間経過")。"0日" の
    ような空の単位は出さない (_fmt_span)。経過は壁時計 (pacing.sleep 設定時の
    elapsed_fraction は起きている時間ベースなので表示には使わない)。"""
    win = mp.window
    if win.resets_at is not None:
        elapsed = min(max(now - win.starts_at, timedelta(0)), win.length)
    else:
        # リセット不明: 従来どおり。非有限 (NaN / inf) なら経過 0 として描く
        fraction = mp.elapsed_fraction if _finite(mp.elapsed_fraction) else 0.0
        elapsed = win.length * max(0.0, fraction)
    e = _fmt_span(elapsed)
    if not total:
        return t("render.elapsed.short", e=e)
    return t("render.elapsed.of", e=e, total=_fmt_span(win.length))

def _prev_line(mp, gauge):
    # type: (Pace, str) -> Optional[str]
    """F3: 前回の期間の結果の短い文言 ("前回 36% 余り" / gauge="used" なら
    "前回 64% 使用")。previous_used が無ければ None。"""
    prev = getattr(mp, "previous_used", None)
    if prev is None:
        return None
    if gauge == "used":
        return t("render.card.prev_used", pct=_num(prev))
    return t("render.card.prev_left", pct=_num(100.0 - prev))


def _sub_state(s, pace, blocked=None):
    # type: (_S, Pace, Optional[Pace]) -> Tuple[PaceStatus, str]
    """サブ行・2 本目のバーの (色に使う状態, 短い文言)。上限到達でも
    クレジット残高で使える provider (credit_in_use、監視のみ以外) は
    go 相当の色と「クレ」にする。"""
    sst = _sub_status(blocked.status if blocked is not None else pace.status)
    provider = pace.window.provider
    if (sst is PaceStatus.EXHAUSTED and provider in s.credit_in_use
            and provider not in s.monitor_only):
        return PaceStatus.TIGHT, t("render.badge_short.credits")
    if _sub_burn(s, pace, blocked):
        return sst, t("render.badge_short.burn")
    return sst, _badge_short(sst)


def _sub_burn(s, pace, blocked=None):
    return (blocked is None
            and pace.window.provider in s.burn_mode
            and pace.window.provider not in s.monitor_only
            and pace.status is not PaceStatus.EXHAUSTED)


def _sub_note(mp, subs, now=None, on_credits=False):
    # type: (Pace, Sequence[dict], Optional[datetime]) -> Optional[str]
    """F2 後半: 同じサービスの独立サブ窓 (5時間など) が主窓より先に尽きる
    ときの注記 ("5時間枠が 15:30 に尽きる見込み")。複数あるときは最も早く
    尽きる (尽きている) ずつを 1 つだけ。内訳窓 (part_of 付き) と別サービス
    のサブは対象外。時刻は当日なら "21:52" 形式。"""
    win = mp.window
    best = None   # (尽きる時刻の目安, 文言)
    for sub in subs:
        sp = sub["pace"]
        sw = sp.window
        if sw.provider != win.provider or sw.part_of is not None:
            continue
        if on_credits and sp.status is PaceStatus.EXHAUSTED:
            continue  # クレジットで使い続けている上限到達は注記しない
        critical = sp.status in (PaceStatus.OVER, PaceStatus.EXHAUSTED)
        earlier = (sp.exhausts_at is not None
                   and (mp.exhausts_at is None or sp.exhausts_at < mp.exhausts_at))
        if not (critical or earlier):
            continue
        at = sp.exhausts_at or sw.resets_at
        if best is not None and at is not None and best[0] is not None \
                and at >= best[0]:
            continue
        if sp.exhausts_at is not None:
            txt = t("render.card.sub_exhaust_at", label=sub["label"],
                    dt=_fmt_time_short(sp.exhausts_at, now))
        else:
            txt = t("render.card.sub_exhausted", label=sub["label"])
        best = (at, txt)
    return best[1] if best is not None else None


# 窓 key のうち期間だけを表す名前 (5h・1d・30d・1.5h・weekly など)。
# providers/_base.py の _window_identity と各 provider の固定 key が作る形。
_PERIOD_KEY_RE = re.compile(r"^(?:\d+(?:\.\d+)?[hdwm]|daily|weekly|monthly)$")


def _pool(win):
    # type: (Window) -> str
    """窓が数えられる利用枠の名前。同じサービスの中で、この値が同じ窓どうし
    だけが 1 つの利用枠を共有する (遮断の判定に使う)。

    期間だけの key ("5h"・"weekly"・"4h" など) は共通枠 ""。"<系統>_<期間>"
    は "<系統>" (Gemini の claude_5h → "claude")。それ以外 (Claude の
    weekly_fable、Gemini の argon・claude など) は key そのもので、特定モデル
    専用や別系統の枠 (part_of=None でも共通枠とは別に数える)。"""
    key = win.key
    if _PERIOD_KEY_RE.match(key):
        return ""
    head, sep, tail = key.rpartition("_")
    if sep and head and _PERIOD_KEY_RE.match(tail):
        return head
    return key


def _blocked_by(main_pace, candidates, now):
    # type: (Pace, Sequence[Pace], datetime) -> Optional[Pace]
    """長い窓に止められている短いメイン窓について、止めている側の Pace を返す。

    メイン窓の長さが 1 日以下で、同じサービス・同じ利用枠 (_pool) のもっと
    長い窓 (part_of 無し) が EXHAUSTED かつリセットが未来のとき、
    その Pace。複数あればリセットが最も遅いもの。メイン自身が尽きている
    (EXHAUSTED、またはリセット不明で状態が出なくても使用 100% 以上) なら
    None (従来の表示のまま)。"""
    win = main_pace.window
    used = win.used_percent
    pool = _pool(win)
    if win.length > timedelta(days=1) \
            or main_pace.status is PaceStatus.EXHAUSTED \
            or (used is not None and math.isfinite(used) and used >= 100.0):
        return None
    best = None  # type: Optional[Tuple[Pace, datetime]]
    for c in candidates:
        cw = c.window
        ra = cw.resets_at
        if cw.provider != win.provider or cw.part_of is not None \
                or cw.length <= win.length or _pool(cw) != pool \
                or c.status is not PaceStatus.EXHAUSTED \
                or ra is None or ra <= now:
            continue
        if best is None or ra > best[1]:
            best = (c, ra)
    return best[0] if best is not None else None


def _blocked_line(blocked, now):
    # type: (Pace, datetime) -> str
    """止められている表示の 1 行: 「週間上限 · 解除まで 3日」。リセットまでの
    表示の代わりに、止めている窓のラベルと解除までの時間を出す。"""
    ra = blocked.window.resets_at
    span = _fmt_span(ra - now) if ra is not None else "--"
    return t("render.card.blocked_by",
             label=blocked.window.label or blocked.window.key, span=span)


def advice_color(pace):
    # type: (Pace) -> tuple
    """アドバイス行の色。F2 の「このペースだと … に尽きる見込み」
    (burst_exhausts_at、OVER 以外で出る) のときは spare / on_track / fresh
    でも黄 (YELLOW) で警告する。バッジ・帯・ゲージは status 色のまま。"""
    if pace.burst_exhausts_at is not None and pace.status not in (
            PaceStatus.OVER, PaceStatus.EXHAUSTED, PaceStatus.UNKNOWN):
        return YELLOW
    return _STATUS_COLOR[pace.status]


def _daily_allowance(pace):
    # type: (Pace) -> Optional[float]
    """1日以上の窓の表示用「1日あたり」の許容量。Pace.allowance_per_day
    (暦の 1 日あたり。pacing.sleep 設定のときは起きている時間基準の
    sustainable_per_day より小さくなる) を使う。未計算の Pace では
    sustainable_per_day に落ちる (sleep 未設定なら両者は同じ値)。"""
    if pace.allowance_per_day is not None:
        return pace.allowance_per_day
    return pace.sustainable_per_day


def _daily_usage(pace):
    # type: (Pace) -> Optional[float]
    """今の使用ペースを _daily_allowance と同じ「暦の 1 日あたり」で返す。
    rate_per_day は pacing.sleep 設定時に起きている時間基準なので、許容量と
    同じ比率 (allowance / sustainable) で換算する。"""
    allowance = _daily_allowance(pace)
    if pace.rate_per_day is None or allowance is None or not pace.sustainable_per_day:
        return None
    return pace.rate_per_day * allowance / pace.sustainable_per_day


def _short_left_advice(head, pct, left_in, bedtime_in):
    # type: (Optional[str], Union[int, str], Optional[timedelta], Optional[timedelta]) -> str
    """1日未満の窓 (5時間枠など) のアドバイス行: 「{head} · 残り91% · あと4時間」。
    1時間あたりの許容量ではなく残量と締切までの時間をそのまま出す。締切は
    advice = "bedtime" のとき「寝るまで{span}」、それ以外はリセット基準の
    「あと{span}」。head が None (順調 / 余裕あり) なら状態語はバッジと重なるので
    頭を付けない。"""
    key = "render.advice.short_left" if head is not None \
        else "render.advice.short_left_bare"
    if bedtime_in is not None:
        key += "_bedtime"
    return t(key, head=head, pct=pct, span=_fmt_span(left_in))


def advice_text(pace, compact=False, now=None, on_credits=False):
    # type: (Pace, bool, Optional[datetime], bool) -> str
    """One-line advice for a card. All wording lives here: compact=False is
    the big-card sentence, compact=True the short small-card one.
    on_credits: 上限到達でもクレジット残高で使い続けられる provider のとき
    (card 描画が credit_in_use のカードでだけ True にする)。文言を
    「クレジット使用中 · リセットまで あと …」に置き換える。"""
    if now is None:
        now = datetime.now().astimezone()
    st = pace.status
    win = pace.window
    reset_in = (win.resets_at - now) if win.resets_at is not None else None
    # advice = "bedtime" で寝る時刻が締切 (Pace.bedtime_at) のときは、アドバイス
    # 行の残り時間を「寝るまで」に置き換える。EXHAUSTED の「リセットまで」と
    # カード上部のリセット表示はそのまま (ここでは last_unit / compact のみ)。
    bedtime_in = None
    if pace.bedtime_at is not None:
        bedtime_in = max(timedelta(0), pace.bedtime_at - now)
    left_in = bedtime_in if bedtime_in is not None else reset_in

    if st is PaceStatus.UNKNOWN:
        return t("render.advice.no_data")
    if st is PaceStatus.EXHAUSTED:
        if on_credits:
            if reset_in is not None:
                return t("render.advice.credits_reset", span=_fmt_span(reset_in))
            return t("render.advice.credits")
        if reset_in is not None:
            return t("render.advice.exhausted_reset", span=_fmt_span(reset_in))
        return _badge(st)

    # F2: 直近 2 時間の加速でリセット前に尽きる見込み。OVER のときは通常の
    # 「ペースを落とす」advice のほうが強いのでそちらを優先する。FRESH でも出す
    if pace.burst_exhausts_at is not None and st is not PaceStatus.OVER:
        dt = _fmt_time_short(pace.burst_exhausts_at, now)
        return t("render.advice.burst_compact" if compact
                 else "render.advice.burst", dt=dt)

    if pace.advice_basis is not None:
        # 30 日リセットの枠を持つ provider の短期窓: 余る見込み・1日あたりは
        # 30 日枠で計算した文を「30日枠: 」付きで出す (cli._rebase_short_pace)
        basis = pace.advice_basis
        return t("render.advice.basis", label=basis.window.label,
                 text=advice_text(basis, compact, now, on_credits))

    if st is PaceStatus.FRESH:
        # F5: リセット直後で使用もまだ少ない。枠は開いている旨だけ伝える (状態語はバッジにある)
        return t("render.advice.fresh_compact") if compact \
            else t("render.advice.fresh")

    # Less than one unit (1h / 1 day) to the deadline: a per-unit allowance would
    # exceed what is left (75% in 18 min = "244%/h"), so talk about the rest.
    # 締切は advice = "bedtime" のとき「寝るまで」、それ以外はリセット。
    hourly = win.length < timedelta(days=1)
    unit_len = timedelta(hours=1) if hourly else timedelta(days=1)
    last_unit = left_in is not None and left_in < unit_len
    sust = _daily_allowance(pace)
    # リセットまで 1 日以上 2 日未満: 残り日数 (1.4 日など) で割ると 2 日分で残量を
    # 超えて読めるので、2 日分として割って切り捨てる。1% に満たなければ残りを伝える。
    two_days = not hourly and not last_unit and reset_in is not None \
        and reset_in < timedelta(days=2)
    if two_days and sust is not None and math.isfinite(win.used_percent):
        sust = math.floor((100.0 - win.used_percent) / 2)
        last_unit = sust < 1
    left = _round(100.0 - win.used_percent)
    left = "?" if left is None else max(0, left)

    # 順調 / 余裕あり はカード右上のバッジと同じ状態語を行頭に繰り返さない。
    # 状態語の代わりに、余裕ありなら「このままだと約◯%余る」から始める。
    # 英語の文言は区切りの後に続く形 (小文字始まり) なので行頭だけ大文字にする。
    quiet = st in (PaceStatus.ON_TRACK, PaceStatus.SPARE)
    # ペース超過・適正ペースもカード右上のバッジに出るので、compact のアドバイス行
    # には状態語を繰り返さない (残量・締切だけ。それしか無いときはバッジと別の言い方
    # 「ペースを落とす」「ほぼ使い切れる見込み」にする)。
    if st is PaceStatus.OVER:
        no_badge_fallback = t("render.advice.slow_down")
    elif st is PaceStatus.TIGHT:
        no_badge_fallback = t("render.advice.tight")
    else:
        no_badge_fallback = None
    no_badge = no_badge_fallback is not None

    def with_spare_forecast(text):
        if st is PaceStatus.SPARE and pace.projected_leftover is not None:
            forecast = t("render.advice.spare_forecast", pct=_num(pace.projected_leftover))
            text = forecast + " · " + text if text else forecast
        text = text or _badge(st)
        return text[:1].upper() + text[1:]

    if compact:  # narrow card: status word + tail
        if hourly and not last_unit:
            # 1日未満の窓 (5時間枠など) は許容量ではなく残量と締切までの時間を
            # そのまま出す。リセット時刻不明 (実データでは UNKNOWN で先に返る)
            # は状態語だけ。
            if left_in is not None:
                head = None if quiet or no_badge else _badge(st)
                return with_spare_forecast(_short_left_advice(head, left, left_in, bedtime_in))
            if no_badge:
                return no_badge_fallback
            return with_spare_forecast(None) if quiet else _badge(st)
        if last_unit:
            key = "render.advice.bedtime_compact_reset" if bedtime_in is not None \
                else "render.advice.compact_reset"
            tail = t(key, span=_fmt_span(left_in))
        elif sust is not None:
            tail = t("render.advice.compact_per_day", pct=_num(sust))
        else:
            tail = None
        if quiet:
            return with_spare_forecast(tail)
        if no_badge:
            return (tail[:1].upper() + tail[1:]) if tail else no_badge_fallback
        label = _badge(st)
        return "%s · %s" % (label, tail) if tail else label

    if reset_in is None:
        return t("render.advice.no_reset", label=_badge(st))
    if last_unit:
        span = _fmt_span(left_in)
        # bedtime のときだけ文言を「寝るまで」版に差し替える (数値の考えかたは同じ)
        pre = "bedtime_" if bedtime_in is not None else ""
        if st is PaceStatus.OVER:
            return t("render.advice.%sover_last_unit" % pre, span=span, pct=left)
        if st is PaceStatus.TIGHT:
            return t("render.advice.%stight_last_unit" % pre, span=span)
        if st is PaceStatus.ON_TRACK:
            return with_spare_forecast(t("render.advice.%son_track_last_unit" % pre, span=span, pct=left))
        if st is PaceStatus.SPARE:
            return with_spare_forecast(t("render.advice.%sspare_last_unit" % pre, span=span, pct=left))
        return _badge(st)
    if hourly:
        # 1日未満の窓 (5時間枠など) も compact と同じ形で残量と締切までの時間を
        # そのまま出す。頭は OVER なら「ペースを約◯%落とす」、TIGHT は
        # 「ほぼ使い切れる見込み」、順調 / 余裕あり は頭なし。
        if st is PaceStatus.OVER:
            slow = _round(-pace.adjust_percent) if pace.adjust_percent is not None else None
            head = t("render.advice.slow_down_pct", pct=slow) if slow \
                else t("render.advice.slow_down")
        elif st is PaceStatus.TIGHT:
            head = t("render.advice.tight")
        else:
            head = None
        return with_spare_forecast(_short_left_advice(head, left, left_in, bedtime_in))
    # Windows of a day or longer (weekly etc.) talk in the per-day allowance.
    # 表示は暦の 1 日あたり (pacing.sleep 設定時は sustainable_per_day より
    # 小さくなる)。
    unit = t("render.advice.unit_day")
    per_unit = _round(sust) if sust is not None else None
    unit_txt = t("render.advice.allowance", unit=unit, pct=per_unit) \
        if per_unit is not None else None
    rem_txt = t("render.advice.rem_days", d=2 if two_days else max(0, reset_in.days))
    if st is PaceStatus.OVER:
        if unit_txt:
            current = _round(_daily_usage(pace))
            # 丸めて許容量と並ぶと減らす必要が伝わらないので、そのときは数字なし
            head = t("render.advice.current_usage", unit=unit, pct=current) \
                if current is not None and current > per_unit \
                else t("render.advice.slow_down")
            return t("render.advice.slow_down_plan", head=head, rem=rem_txt,
                     allowance=unit_txt)
        return t("render.advice.over_generic")
    if st is PaceStatus.TIGHT:
        return t("render.advice.tight_plan", allowance=unit_txt) if unit_txt \
            else t("render.advice.tight")
    if st is PaceStatus.ON_TRACK:
        return with_spare_forecast(t("render.advice.on_track_plan", allowance=unit_txt)
                                   if unit_txt else None)
    if st is PaceStatus.SPARE:
        return with_spare_forecast(t("render.advice.spare_plan", unit=unit, pct=per_unit) \
            if per_unit is not None else None)
    return _badge(st)


# ----------------------------------------------------------------- layout ---

HEADER_H = 40
MARGIN = 16
GAP = 16
AREA_TOP = HEADER_H + 12
AREA_BOTTOM = CANVAS_H - 8
CARD_RADIUS = 14

MAX_SERVICES = 8        # auto_layout keeps at most this many services
AUTO_COLUMNS = 4        # auto_layout が使う列数 (手動配置の上限とは別)
MAX_COLUMNS = 5         # 列の上限 (large 1 枚 / small 2 枚で 1 列、small だけなら最大 10 枚)
#: second_bar が自動 (None) のとき、小パネルに 2 本目のバーを出すサービス。
SECOND_BAR_AUTO = ("opencode", "opendesign", "gemini", "devin", "kimicode", "vercel", "fireworks")
DESKTOP_MAX_COLUMNS = 6
DESKTOP_MAX_CELLS = 30
DESKTOP_CELL_W = 540
CELL_H = AREA_BOTTOM - AREA_TOP
SMALL_H = (CELL_H - GAP) // 2
SLIM_H = 104
NARROW_W = 520          # below this a panel switches to the compact layout

_STATUS_RANK = {
    PaceStatus.EXHAUSTED: 5,
    PaceStatus.OVER: 4,
    PaceStatus.TIGHT: 3,
    PaceStatus.ON_TRACK: 2,
    PaceStatus.SPARE: 1,
    PaceStatus.FRESH: 1,     # 枠は開いている: spare 相当
    PaceStatus.UNKNOWN: 0,
}


def _main_rank(win):
    """Main-window preference: longest window, ties broken by key=="weekly".
    内訳窓 (part_of 付き) はどの窓より劣る最低順位で、絶対にメイン候補に
    ならない。"""
    if win.part_of is not None:
        return (-1.0, 0)
    return (win.length.total_seconds(), 1 if win.key == "weekly" else 0)


def _sub_label(main_win, sub_win):
    """Sub-window label: its own label minus the main label ("週間 Fable" ->
    "Fable" when the main window is "週間")."""
    lab = sub_win.label or sub_win.key
    m = main_win.label or ""
    if m and lab.startswith(m):
        lab = lab[len(m):]
    lab = lab.strip(" ·・-")
    return lab or sub_win.key


# ------------------------------------------------------------- slot layout --

def _group_services(cards):
    # type: (Sequence[Tuple[ProviderUsage, Optional[Pace]]]) -> List[dict]
    """Group a flat (ProviderUsage, Pace) list into one entry per service
    (provider), keeping first-seen order. Each group keeps its usable
    windows, its best main window (longest, weekly preferred) and, while the
    engine keeps showing the provider's last good data during fetch failures,
    a "stale" tuple (reason, last successful fetched_at) for the card mark."""
    order = []  # type: List[dict]
    groups = {}  # type: dict
    for pu, pace in cards:
        g = groups.get(pu.provider)
        if g is None:
            g = {"provider": pu.provider, "name": pu.name or pu.provider,
                 "error": None, "stale": None, "items": []}
            groups[pu.provider] = g
            order.append(g)
        if pu.error and g["error"] is None:
            g["error"] = pu.error
        if pu.stale_error and g["stale"] is None:
            g["stale"] = (pu.stale_error, pu.fetched_at)
        g["items"].append((pu, pace))
    for g in order:
        g["usable"] = [(pu, p) for (pu, p) in g["items"]
                       if p is not None and not pu.error]
        best = None
        for it in g["usable"]:
            if best is None or _main_rank(it[1].window) > _main_rank(best[1].window):
                best = it
        g["best"] = best
    return order


def group_columns(specs):
    # type: (Sequence[PanelSpec]) -> List[List[PanelSpec]]
    """PanelSpec を列に組み立てる (config 検証と render の共通規則)。

    panels を先頭から順に見る。size="large" はその 1 枚で 1 列。size="small"
    は直前の列が small 列でまだ 1 枚しか入っていなければその下段に入り、
    そうでなければ新しい small 列 (上段) になる。読み取るのは ``.size`` だけ
    なので、config 側の Panel (main/subs/size) もそのまま渡せる。
    """
    columns = []  # type: List[List[PanelSpec]]
    for spec in specs:
        prev = columns[-1] if columns else None
        if (spec.size == "small" and prev is not None
                and prev[0].size == "small" and len(prev) == 1):
            prev.append(spec)               # 直前の small 列の下段
        else:
            columns.append([spec])          # large 列 / 新しい small 列の上段
    return columns


def _select_subs(candidates):
    # type: (Sequence[str]) -> List[str]
    """候補全体から 5 時間枠を優先し、最大 3 件を順序を保って選ぶ。"""
    return sorted(candidates, key=lambda wid: not wid.endswith(":5h"))[:3]


def auto_layout(cards):
    # type: (Sequence[Tuple[ProviderUsage, Optional[Pace]]]) -> List[PanelSpec]
    """Default placement: one panel per service (main = its best window,
    subs = the service's remaining windows, small panels have none). Up to 4
    services all get large panels; with 5-8 the right side becomes 2-row
    small columns so everything fits in AUTO_COLUMNS columns (n=5: large3+
    small2, ..., n=8: small8). More than MAX_SERVICES services are dropped.
    An error service becomes a panel with main = provider id."""
    groups = _group_services([(pu, pace) for pu, pace in cards
                              if account_identity(pu.provider) is None])[:MAX_SERVICES]
    n = len(groups)
    n_large = n if n <= AUTO_COLUMNS else MAX_SERVICES - n   # n=5..8 -> 3, 2, 1, 0
    # Balance-only panels occupy small slots; retain the old layout otherwise.
    if any(g["best"] is None and not g["error"] for g in groups):
        groups.sort(key=lambda g: g["best"] is None and not g["error"])
        normal = sum(g["best"] is not None or bool(g["error"]) for g in groups)
        n_large = min(normal, MAX_SERVICES - n, AUTO_COLUMNS)
    specs = []  # type: List[PanelSpec]
    for i, g in enumerate(groups):
        size = "large" if i < n_large else "small"
        if g["best"] is not None:
            main_id = g["best"][1].window.id
            subs = _select_subs([it[1].window.id for it in g["usable"]
                                 if it is not g["best"]]) \
                if size == "large" else []
        else:
            main_id, subs = g["provider"], []
        specs.append(PanelSpec(main=main_id, subs=subs, size=size))
    return specs


def auto_desktop_layout(cards):
    """Place detailed services first and single-window services afterwards."""
    specs = []
    for g in _group_services(cards)[:DESKTOP_MAX_CELLS]:
        subs = _select_subs([it[1].window.id for it in g["usable"] if it is not g["best"]])
        detailed = bool(subs) or any(pu.reset_credits or pu.balances for pu, _ in g["items"])
        size = "large" if detailed or g["best"] is None else "small"
        main = g["best"][1].window.id if g["best"] is not None else g["provider"]
        specs.append(PanelSpec(main=main, subs=subs if size == "large" else [], size=size))
    return sorted(specs, key=lambda spec: spec.size != "large")


def _resolve_subs(by_win, sub_ids, main_id):
    # type: (dict, Sequence[str], str) -> List[tuple]
    """Look up sub window ids; unknown ids and the main window itself are
    ignored, at most 3 subs are kept."""
    subs = []
    for sid in sub_ids:
        if len(subs) >= 3:
            break
        found = by_win.get(sid)
        if found is None or sid == main_id:
            continue
        subs.append(found)          # (group, ProviderUsage, Pace)
    return subs


def _lookups(cards):
    # type: (Sequence[Tuple[ProviderUsage, Optional[Pace]]]) -> Tuple[dict, dict]
    """(by provider id, by window id) lookup tables over the service groups."""
    groups = _group_services(cards)
    by_prov = {g["provider"]: g for g in groups}
    by_win = {}  # type: dict
    for g in groups:
        for pu, p in g["usable"]:
            by_win[p.window.id] = (g, pu, p)
    return by_prov, by_win


def _resolve_parts(g, main_win, sub_ids=None):
    # type: (dict, Window, Optional[Sequence[str]]) -> List[Tuple[Window, tuple]]
    """メイン窓の内訳: 同じサービスの usable 窓のうち part_of がメイン窓の
    key に等しいものを並び順どおりに集め、固定パレットの色を割り当てる。
    (Claude の weekly_fable のように part_of が None の窓は対象外。)

    ``mcp_`` で始まる窓 (GLM の MCP 時間枠) は part_of を持っていても親バーの
    色分け区間には使わない。MCP は Coding Plan 窓の使用内訳ではないため、親の
    使用済み区間を MCP 色で塗り替えない。行情報としては sub に残る。
    sub_ids が渡されたとき (config の layout で subs が明示) は、その中に
    入る内訳だけに絞る。None / 空なら全内訳 (自動配置と同じ)。"""
    restrict = set(sub_ids) if sub_ids else None
    parts = []  # type: List[Tuple[Window, tuple]]
    for _pu, p in g["usable"]:
        w = p.window
        if w.id != main_win.id and w.part_of == main_win.key \
                and not w.key.startswith("mcp_") \
                and (restrict is None or w.id in restrict):
            parts.append((w, _PART_COLORS[len(parts) % len(_PART_COLORS)]))
    return parts


def _resolve_second(g, main_win, spec):
    # type: (dict, Window, PanelSpec) -> Optional[tuple]
    """小パネルの 2 本目のバーになる窓 (g, pu, p)。出さないなら None。

    spec.second_bar が False なら出さない。spec.second_window があればその窓
    (同じサービスの窓。メイン自身・見つからない窓は出さない)。無ければ自動:
    SECOND_BAR_AUTO のサービスだけ (second_bar = True ならどのサービスでも)、
    メインが 1 日未満の短い窓なら 1 日以上でいちばん短い窓 (週間など)、そうで
    なければメインより短い窓 (ちょうど 5 時間があればそれ、なければ最短)。
    内訳窓 (part_of) は対象外。"""
    if spec.size != "small" or spec.second_bar is False:
        return None
    others = [(pu, p) for pu, p in g["usable"]
              if p.window.part_of is None and p.window.id != main_win.id]
    wanted = getattr(spec, "second_window", None)
    if wanted:
        for pu, p in others:                 # 内訳窓・メイン自身は選べない
            if p.window.id == wanted:
                return (g, pu, p)
        return None
    if spec.second_bar is None and base_provider(g["provider"]) not in SECOND_BAR_AUTO:
        return None
    day = timedelta(days=1)
    if main_win.length < day:
        cands = [c for c in others if c[1].window.length >= day]
        pick = min(cands, key=lambda it: it[1].window.length) if cands else None
    else:
        cands = [c for c in others if c[1].window.length < main_win.length]
        pick = min(cands, key=lambda it: (it[1].window.length != timedelta(hours=5),
                                          it[1].window.length)) if cands else None
    return (g,) + pick if pick else None


def _fallback_main(g, taken=()):
    # type: (dict, Collection[str]) -> Optional[tuple]
    """main の窓 id が今の取得結果に無いときの代わりのメイン窓 (pu, p)。

    プラン変更で窓が無くなる (Devin Max は日次枠を hideDailyQuota で隠す) と
    パネルごと消えるので、同じサービスの usable 窓から _main_rank が最も高い
    ものを選ぶ。内訳窓と、ほかのパネルが使う窓 (taken) は選ばない (同じ窓の
    パネルが 2 枚にならないように)。無ければ None。"""
    best = None
    for it in g["usable"]:
        w = it[1].window
        if w.part_of is not None or w.id in taken:
            continue
        if best is None or _main_rank(w) > _main_rank(best[1].window):
            best = it
    return best


def fallback_mains(lookups, specs):
    # type: (Tuple[dict, dict], Sequence[PanelSpec]) -> List[Optional[tuple]]
    """specs と同じ並びで、main の窓 id が今無いパネルの代わりのメイン窓
    (pu, p) を返す (代わりが要らない・選べないパネルは None)。

    先に、今ある窓 id の main と、サービス ID の main が実際に使う窓を予約し、
    代わりの窓は先頭のパネルから順に予約していく。同じ消えた窓 id を複数の
    パネルに置いたときは先頭の 1 枚だけを代わりに描く (アプリは main ごとに
    main_window を 1 つしか持てないため)。描画・status.json・自動サブ
    の割り当てがみな同じ結果を使うよう、ここ 1 か所で決める。読むのは
    ``.main`` だけなので config 側の Panel も渡せる。"""
    by_prov, by_win = lookups
    taken = set()
    for sp in specs:
        main = sp.main or ""
        if main in by_win:
            taken.add(main)
        elif main in by_prov and by_prov[main]["best"] is not None:
            taken.add(by_prov[main]["best"][1].window.id)
    out = []  # type: List[Optional[tuple]]
    substituted = set()
    for sp in specs:
        main = sp.main or ""
        fb = None
        if ":" in main and main not in by_win and main not in substituted:
            substituted.add(main)
            g = by_prov.get(main.split(":", 1)[0])
            if g is not None and not (g["error"] and g["best"] is None):
                fb = _fallback_main(g, taken)
                if fb is not None:
                    taken.add(fb[1].window.id)
        out.append(fb)
    return out


def _resolve_panel(lookups, spec, fallback=None):
    # type: (Tuple[dict, dict], PanelSpec, Optional[tuple]) -> Optional[dict]
    """Turn one PanelSpec into a drawable panel. Returns None when ``main``
    cannot be resolved (the caller decides: a large column disappears, a
    small slot stays empty). main = provider id auto-picks the service's
    best window; a failed service (provider id, or a window id whose group
    has an error and no usable window) becomes an error panel (main=None).
    main = 窓 id がその窓を今持たない (プラン変更など) ときは、fallback
    (fallback_mains が選んだ同じサービスの別の窓 (pu, p)) で代わりに描く。
    main = CALENDAR_MAIN は窓を持たないカレンダー 1 枚 (subs は無視、
    local:<名前> と同じ扱い)。
    The panel dict also carries the main window's breakdown ("parts"):
    spec.subs が空 (自動) なら全内訳、明示ならその中の内訳だけ。"""
    by_prov, by_win = lookups
    if spec.main == CALENDAR_MAIN:
        return {"spec": spec, "g": None, "main": None, "subs": [], "parts": [],
                "calendar": True}
    g = by_prov.get(spec.main)
    if g is not None:                       # provider id
        mi = g["best"]
        subs = _resolve_subs(by_win, spec.subs,
                             mi[1].window.id) if mi is not None else []
        parts = _resolve_parts(g, mi[1].window, spec.subs) \
            if mi is not None else []
        second = _resolve_second(g, mi[1].window, spec) \
            if mi is not None else None
        return {"spec": spec, "g": g, "main": mi, "subs": subs, "parts": parts,
                "second": second}
    else:
        found = by_win.get(spec.main)       # window id
        if found is None:
            g = by_prov.get(spec.main.split(":", 1)[0])
            if g is not None and g["error"] and g["best"] is None:
                return {"spec": spec, "g": g, "main": None, "subs": [],
                        "parts": []}
            mi = fallback
            if mi is None or g is None:
                return None                 # unknown id: not drawable
        else:
            g, mi = found[0], (found[1], found[2])
        subs = _resolve_subs(by_win, spec.subs, mi[1].window.id)
        parts = _resolve_parts(g, mi[1].window, spec.subs)
    return {"spec": spec, "g": g, "main": mi, "subs": subs, "parts": parts,
            "second": _resolve_second(g, mi[1].window, spec)}


def _layout_columns(cards, specs, limit=MAX_COLUMNS, preserve_empty=False):
    # type: (Sequence[Tuple[ProviderUsage, Optional[Pace]]], Sequence[PanelSpec]) -> List[Tuple[str, List[Optional[dict]]]]
    """Assemble specs into drawable columns via group_columns(), capped to
    MAX_COLUMNS. Each column is ("large", [panel]) or ("small", [top, bottom])
    where a slot is None when it stays empty (main="" / unknown id). A failed
    service keeps its error panel; a column vanishes only when nothing can be
    drawn in it (unresolvable large column, or both small rows empty)."""
    lookups = _lookups(cards)
    # group_columns は specs の並びを保つので、列を先頭から辿る順に割り当てを使う
    # (同じ PanelSpec を 2 回置いても位置ごとの割り当てになるよう id() では引かない)。
    fallbacks = iter(fallback_mains(lookups, specs))
    cols = []  # type: List[Tuple[str, List[Optional[dict]]]]
    for column in group_columns(specs)[:limit]:
        if column[0].size == "large":
            fallback = next(fallbacks)
            p = _resolve_panel(lookups, column[0], fallback) if column[0].main else None
            if p is not None:
                cols.append(("large", [p]))
            elif preserve_empty:
                cols.append(("empty", []))
        else:
            slots = [_resolve_panel(lookups, sp, fb) if sp.main else None
                     for sp, fb in [(sp, next(fallbacks)) for sp in column]]
            if any(slot is not None for slot in slots) or preserve_empty:
                cols.append(("small", slots))
    return cols


# ----------------------------------------------------------- calendar panel --
# main = "calendar" のパネル: 今日 (now のローカル日付) が属する月を 7 列の
# マス目で描く。週の始まりは display.week_start ("sunday" | "monday")。
# 1 日以上の窓はリセット日 (resets_at から length 間隔) にサービス色の点を
# 打つ (1 日未満の 5 時間枠などには打たない)。

def weekday_columns(week_start="sunday"):
    # type: (str) -> Tuple[str, ...]
    """週の始まりに合わせた 7 列の曜日キー (_WEEKDAYS と同じ "mon".."sun")。"""
    if week_start == "monday":
        return _WEEKDAYS                       # 月 火 水 木 金 土 日
    return ("sun",) + _WEEKDAYS[:6]            # 日 月 火 水 木 金 土


def weekday_column(day, week_start="sunday"):
    # type: (Union[date, datetime], str) -> int
    """`day` が week_start で始まる 7 列のカレンダーの何列目 (0-6) に来るか。
    day.weekday() は 月=0 ... 日=6。"""
    wd = day.weekday()
    return wd if week_start == "monday" else (wd + 1) % 7


def month_weeks(year, month, week_start="sunday"):
    # type: (int, int, str) -> List[List[Optional[date]]]
    """1 か月ぶんのカレンダー行。各行 7 マスで、マスは月内の日付または
    None (前月・翌月の日は描かない)。行数は 4〜6。"""
    n_days = _cal.monthrange(year, month)[1]
    lead = weekday_column(date(year, month, 1), week_start)
    cells = [None] * lead + [date(year, month, d) for d in range(1, n_days + 1)]
    while len(cells) % 7:
        cells.append(None)
    return [cells[i:i + 7] for i in range(0, len(cells), 7)]


def calendar_marks(cards, year, month):
    # type: (Sequence[Tuple[ProviderUsage, Optional[Pace]]], int, int) -> List[Tuple[str, str, List[date]]]
    """カレンダーに印を付けるリセット日。cards の各窓のうち長さ 1 日より
    長いものについて、resets_at を起点に length 間隔で前後に展開し、(year, month)
    に入るローカル日付をすべて集める (リセット時刻不明・1 日以下の窓は対象外)。
    同じサービスの複数窓・複数回のリセットは 1 つの印にまとめる。
    間隔の加算は UTC で行う (ZoneInfo への timedelta 加算は壁時計基準なので
    DST 境界で日付がずかる。実際のリセットは実時間間隔)。
    戻り値はサービスの cards 内 初出順: (provider, 表示名, 日付昇順 の list)。"""
    n_days = _cal.monthrange(year, month)[1]
    order = []  # type: List[Tuple[str, str]]
    found = {}  # type: Dict[str, set]
    for pu, pace in cards:
        if pace is None or account_identity(pu.provider):
            continue
        win = pace.window
        if win.resets_at is None or win.length <= timedelta(days=1):
            continue
        if win.provider not in found:
            found[win.provider] = set()
            order.append((win.provider, pu.name or win.provider))
        # 月の範囲 [1 日 0 時, 翌月 1 日 0 時) をカバーする k の範囲を求めて
        # 開く。タイムゾーンのオフセット差 (DST など) は前後 1 回ぶんの余裕で吸収。
        base = win.resets_at.astimezone(timezone.utc)
        tz = win.resets_at.tzinfo
        lo = datetime(year, month, 1, tzinfo=tz)
        hi = datetime(year, month, n_days, tzinfo=tz) + timedelta(days=1)
        k0 = int(math.floor((lo - win.resets_at) / win.length)) - 1
        k1 = int(math.ceil((hi - win.resets_at) / win.length)) + 1
        for k in range(k0, k1 + 1):
            d = _local(base + k * win.length).date()
            if d.year == year and d.month == month:
                found[win.provider].add(d)
    out = []
    for prov, name in order:
        days = sorted(found.get(prov) or ())
        if days:
            out.append((prov, name, days))
    return out


_PROVIDER_BADGES = {
    "claude": "Cl",
    "codex": "Cx",
    "gemini": "Ge",
    "glm": "Gl",
    "devin": "Dv",
    "grok": "Gr",
    "opencode": "OC",
    "opendesign": "OD",
    "commandcode": "CC",
    "vercel": "Vc",
    "fireworks": "Fw",
    "muse": "Mu",
    "deepseek": "DS",
    "kimi": "Ki",
    "kimicode": "KC",
    "openrouter": "OR",
}


def _provider_badge(provider, name=""):
    # type: (str, str) -> str
    """カレンダーの 2 文字カラーバッジ表記。既知サービスは固定略称、
    それ以外は表示名または識別子の先頭 2 文字を使う。"""
    base = base_provider(provider)
    if base in _PROVIDER_BADGES:
        return _PROVIDER_BADGES[base]
    source = (name or provider).strip()
    if source.startswith("local:"):
        source = source[6:].strip() or "Lc"
    alnum = "".join(ch for ch in source if ch.isalnum())
    token = alnum or source or "?"
    return token[:2]


def _badge_text_color(rgb):
    # type: (tuple) -> tuple
    """WCAG 相対輝度に基づき、黒と白のうちコントラスト比が高い文字色を選ぶ。"""
    def _lin(c):
        v = c / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    lum = 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])
    return BLACK if lum > 0.179 else WHITE


def _draw_provider_badge(s, label, x0, y0, x1, y1, color, font):
    # type: (_S, str, float, float, float, float, tuple, object) -> None
    """角丸の色付きチップに 2 文字略称を中央描画する。"""
    radius = min(3.5, max(1.0, (y1 - y0) * 0.25))
    s.rrect((x0, y0, x1, y1), radius=radius, fill=color)
    s.text(((x0 + x1) / 2.0, (y0 + y1) / 2.0 + 0.5), label, font=font,
           fill=_badge_text_color(color), anchor="mm")


def _calendar_legend_rows(s, legend, max_w, font, badge_w, gap=4.0, item_gap=8.0, max_rows=2):
    # type: (_S, Sequence[Tuple[str, str, str, tuple]], float, object, float, float, float, int) -> Tuple[List[List[Tuple[str, str, str, tuple, float]]], bool]
    """凡例項目を max_w に収まるよう最大 max_rows 行に折り返す。
    戻り値は (行リスト, 全件収まったか)。"""
    rows = []
    cur = []
    used = 0.0
    truncated = False
    for prov, badge, name, col in legend:
        w = badge_w + gap + s.textlength(name, font=font)
        if cur and used + item_gap + w > max_w:
            if len(rows) + 1 >= max_rows:
                truncated = True
                break
            rows.append(cur)
            cur = [(prov, badge, name, col, w)]
            used = w
        else:
            used = (used + item_gap + w) if cur else w
            cur.append((prov, badge, name, col, w))
    if cur:
        rows.append(cur)
    return rows, not truncated


def _fit_calendar_legend(s, legend, max_w):
    # type: (_S, Sequence[Tuple[str, str, str, tuple]], float) -> Tuple[List[List[Tuple[str, str, str, tuple, float]]], object, object, float, float, float, float]
    """凡例が 2 行に全件収まるようフォントとバッジ幅を段階的に調整する。"""
    candidates = (
        (11, 8, 18.0, 12.0, 4.0, 8.0),
        (10, 8, 16.0, 11.0, 3.5, 6.0),
        (9, 7, 15.0, 10.0, 3.0, 5.0),
        (8, 7, 14.0, 9.5, 2.5, 4.0),
    )
    best = None
    for fsz, bfsz, bw, bh, gap, item_gap in candidates:
        font = F("w5", fsz)
        bfont = F("w7", bfsz)
        rows, fits = _calendar_legend_rows(s, legend, max_w, font, bw,
                                           gap=gap, item_gap=item_gap, max_rows=2)
        best = (rows, font, bfont, bw, bh, gap, item_gap)
        if fits:
            return best
    return best


def _draw_calendar(s, box, cards, colors, now, week_start="sunday", small=False):
    # type: (_S, Tuple[int, int, int, int], Sequence[Tuple[ProviderUsage, Optional[Pace]]], Optional[dict], datetime, str, bool) -> None
    """カレンダーパネル本体。見出し (年月) + 曜日見出し行 + 7 列 × 週数の
    マス目 + (large のみ) 印のあるサービスの凡例 (最大 2 行折り返し)。
    large ではサービスごとの 2 文字カラーバッジを描き、3 個以上重なる日は
    2 段に折り返す。small では凡例を省き色丸ドットで描く。"""
    x0, y0, x1, y1 = box
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=TEXT_FAINT,
            corners=(True, False, False, True))
    pad = 10 if small else 16
    tx0 = x0 + 6 + pad + 2
    tx1 = x1 - pad
    cw = tx1 - tx0
    lnow = _local(now)
    weeks = month_weeks(lnow.year, lnow.month, week_start)
    today = lnow.date()

    marks = calendar_marks(cards, lnow.year, lnow.month)
    mark_color = {prov: _brand_color(colors, prov) for prov, _n, _d in marks}
    mark_badge = {prov: _provider_badge(prov, name) for prov, name, _d in marks}
    day_marks = {}  # type: dict
    for prov, _name, days in marks:
        for d in days:
            day_marks.setdefault(d.day, []).append(prov)

    # -- 見出し (年月) と曜日見出し行 ---------------------------------------
    title = t("render.calendar.title", year=lnow.year,
              month=t("render.month." + _MONTHS[lnow.month - 1]))
    tf = _fit_font(s, title, "w7", 17 if small else 20, cw, min_size=11)
    head_cy = y0 + (19 if small else 24)
    s.text((tx0, head_cy), title, font=tf, fill=TEXT, anchor="lm")
    tb = _text_bbox(s, (tx0, head_cy), title, tf, "lm")
    cols = weekday_columns(week_start)
    wf = F("w6", 10 if small else 13)
    wd_off = _text_bbox(s, (0, 0), t("render.weekday.mon"), wf, "mm")
    wd_cy = tb[3] + (5 if small else 7) - wd_off[1]
    col_w = cw / 7.0
    head_colors = {"sun": _CAL_HEAD_SUN, "sat": _CAL_HEAD_SAT}
    for i, key in enumerate(cols):
        s.text((tx0 + col_w * (i + 0.5), wd_cy), t("render.weekday." + key),
               font=wf, fill=head_colors.get(key, TEXT_FAINT), anchor="mm")

    # -- マス目と凡例行数の決定 -----------------------------------------------
    legend = [(prov, mark_badge[prov], name, mark_color[prov])
              for prov, name, days in marks if days] if not small else []
    if legend:
        (legend_rows, lf, lbf, legend_bw, legend_bh,
         legend_gap, legend_item_gap) = _fit_calendar_legend(s, legend, cw)
    else:
        legend_rows, lf, lbf, legend_bw, legend_bh, legend_gap, legend_item_gap = (
            [], F("w5", 11), F("w7", 8), 18.0, 12.0, 4.0, 8.0)
    legend_h = (22 if len(legend_rows) == 1 else 38) if legend_rows else 4
    grid_top = wd_cy + wd_off[3] + (3 if small else 6)
    grid_bottom = y1 - pad - legend_h
    cell_h = (grid_bottom - grid_top) / float(len(weeks))
    day_sz = max(8, min(12 if small else 17, int(cell_h * 0.42),
                        int(col_w * 0.52)))
    num_off = _text_bbox(s, (0, 0), "8", F("w8", day_sz), "mm")
    dot_gap = 3.0
    bot_margin = 2.0 if small else 2.5

    if small:
        dot_r = min(3.0,
                    (cell_h - bot_margin - cell_h * 0.40 - num_off[3] - 1.0) / 2.0)
        n_max = max([len(v) for v in day_marks.values()] or [1])
        dot_want = dot_r
        if n_max > 1:
            dot_want = min(dot_want,
                           (col_w - 2 - dot_gap * (n_max - 1)) / (2.0 * n_max))
        dot_r = max(1.2, dot_want)
        dot_step = dot_r * 2 + dot_gap
        if dot_want >= 1.2:
            max_dots = n_max
        else:
            max_dots = max(1, 1 + int((col_w - 2 - dot_r * 2) / dot_step))

    for r, week in enumerate(weeks):
        cy0 = grid_top + r * cell_h
        for c, d in enumerate(week):
            if d is None:
                continue
            cx = tx0 + col_w * (c + 0.5)
            key = cols[c]
            col = {"sun": _CAL_SUN, "sat": _CAL_SAT}.get(key, TEXT)
            weight = "w6"
            if d == today:
                s.rrect((cx - col_w / 2.0 + 2, cy0 + 2,
                         cx + col_w / 2.0 - 2, cy0 + cell_h - 2),
                        radius=5, outline=TEXT, width=1 if small else 2)
                col = WHITE
                weight = "w8"
            provs = day_marks.get(d.day)
            two_rows = (not small) and bool(provs) and len(provs) >= 3
            num_y = cy0 + (cell_h * 0.24 if two_rows else cell_h * (0.40 if small else 0.34))
            s.text((cx, num_y), "%d" % d.day, font=F(weight, day_sz), fill=col,
                   anchor="mm")
            if not provs:
                continue
            if small:
                provs = provs[:max_dots]
                dx = cx - (len(provs) * dot_step - dot_gap) / 2.0 + dot_r
                dy = cy0 + cell_h - dot_r - bot_margin
                for p in provs:
                    s.rrect((dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r),
                            radius=dot_r, fill=mark_color.get(p, _BRAND_DEFAULT))
                    dx += dot_step
            elif two_rows:
                # 3 個以上は 2 段折り返しで 2 文字バッジを見やすく保ち、列幅内に収める
                split = (len(provs) + 1) // 2
                mark_rows = [provs[:split], provs[split:]]
                max_row_n = max(len(mr) for mr in mark_rows)
                gap_x = 2.5 if max_row_n <= 3 else 1.5
                gap_y = 2.0
                avail_h = cell_h - bot_margin - (num_y - cy0 + num_off[3]) - 1.5
                bh = max(7.0, min(14.0, (avail_h - gap_y) / 2.0))
                max_w = max(4.0, (col_w - 3.0 - gap_x * (max_row_n - 1)) / max_row_n)
                bw = min(26.0, max_w)
                bf = F("w7", max(6, min(10, int(bh * 0.72), int(bw * 0.46))))
                total_h = bh * 2 + gap_y
                top_y = cy0 + cell_h - bot_margin - total_h
                step = bw + gap_x
                for ri, rprovs in enumerate(mark_rows):
                    dx = cx - (len(rprovs) * step - gap_x) / 2.0
                    dy = top_y + ri * (bh + gap_y)
                    for p in rprovs:
                        _draw_provider_badge(
                            s, mark_badge.get(p, _provider_badge(p)),
                            dx, dy, dx + bw, dy + bh,
                            mark_color.get(p, _BRAND_DEFAULT), bf)
                        dx += step
            else:
                gap_x = 2.5
                avail_h = cell_h - bot_margin - (num_y - cy0 + num_off[3]) - 1.5
                bh = max(10.0, min(15.0, avail_h))
                bw = max(16.0, min(26.0, (col_w - 4 - gap_x * (len(provs) - 1)) / len(provs)))
                bf = F("w7", max(8, min(11, int(bh * 0.72), int(bw * 0.46))))
                step = bw + gap_x
                dx = cx - (len(provs) * step - gap_x) / 2.0
                dy = cy0 + cell_h - bh - bot_margin
                for p in provs:
                    _draw_provider_badge(
                        s, mark_badge.get(p, _provider_badge(p)),
                        dx, dy, dx + bw, dy + bh,
                        mark_color.get(p, _BRAND_DEFAULT), bf)
                    dx += step

    # -- 凡例 (最大 2 行折り返し、各サービスを 2 文字バッジ付きで表示) --------
    if legend_rows:
        row_step = 16.0
        start_y = y1 - pad - (9.0 if len(legend_rows) == 1 else 25.0)
        for ri, row_items in enumerate(legend_rows):
            ly = start_y + ri * row_step
            lx = tx0
            for _prov, badge, name, col, w in row_items:
                _draw_provider_badge(
                    s, badge,
                    lx, ly - legend_bh / 2.0, lx + legend_bw, ly + legend_bh / 2.0,
                    col, lbf)
                s.text((lx + legend_bw + legend_gap, ly), name, font=lf,
                       fill=TEXT_DIM, anchor="lm")
                lx += w + legend_item_gap


# -------------------------------------------------------------- card parts --

def _draw_header(s, now, recommendation=None, width=CANVAS_W, pill=False):
    # type: (_S, datetime, Optional[str], int, bool) -> None
    if pill:
        s.rrect((MARGIN, 4, width - MARGIN, HEADER_H), radius=CARD_RADIUS, fill=BG)
        pad = MARGIN + 14
        cy = (4 + HEADER_H) / 2.0
    else:
        pad = MARGIN
        cy = HEADER_H / 2.0 + 2
    title = "QuotaCanvas"
    s.text((pad, cy), title, font=F("w7", 24), fill=TEXT, anchor="lm")
    clock = _fmt_clock(now)
    clock_f = F("w4", 24)
    s.text((width - pad, cy), clock, font=clock_f, fill=TEXT_DIM,
           anchor="rm")
    if recommendation:
        # F1: 「今使う先」の 1 行。タイトルと時計のあいだに中央寄せで描く
        tw = s.textlength(title, font=F("w7", 24))
        cw2 = s.textlength(clock, font=clock_f)
        max_w = width - 2 * pad - tw - cw2 - 60
        if max_w > 0:
            rf, shown = _fit_text(s, recommendation, "w6", 17, max_w, min_size=11)
            left = pad + tw + 30
            right = width - pad - cw2 - 30
            s.text(((left + right) / 2.0, cy), shown, font=rf, fill=TEXT_DIM,
                   anchor="mm")
    if not pill:
        s.line((0, HEADER_H, width, HEADER_H), fill=DIVIDER, width=1)


def _divisions(win):
    # type: (Window) -> int
    """Equal budget slices: days for windows >= 1 day, else hours."""
    sec = win.length.total_seconds()
    if sec >= 86400.0:
        return max(1, int(math.ceil(sec / 86400.0)))
    return max(1, int(math.ceil(sec / 3600.0)))


def _hatch_rect(s, box, color, spacing=7, width=1):
    # type: (_S, Tuple[float, float, float, float], tuple, int, int) -> None
    """45-degree diagonal hatch lines (y = x + c) clipped to `box`."""
    x0, y0, x1, y1 = box
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    c0 = y0 - x1                       # min of (y - x) inside the rect
    c1 = y1 - x0                       # max of (y - x) inside the rect
    c = int(math.ceil((c0 + 1) / spacing) * spacing)
    while c < c1:
        xa = max(x0 + 1, y0 + 1 - c)
        xb = min(x1 - 1, y1 - 1 - c)
        if xb > xa:
            s.line((xa, xa + c, xb, xb + c), fill=color, width=width)
        c += spacing


def _checker_rect(s, box, color, cell=4):
    # type: (_S, Tuple[float, float, float, float], tuple, int) -> None
    """Checkerboard of `cell`-px squares in `color` over `box` (every other
    cell, anchored to the box's top-left corner)."""
    x0, y0, x1, y1 = box
    if x1 - x0 < 1 or y1 - y0 < 1:
        return
    row = 0
    y = y0
    while y < y1:
        x = x0 + (cell if row % 2 else 0)
        while x < x1:
            rx, ry = min(x + cell, x1) - 1, min(y + cell, y1) - 1
            if rx >= x and ry >= y:         # 端で 1px に満たない切れ端は省く
                s.rectangle((x, y, rx, ry), fill=color)
            x += 2 * cell
        y += cell
        row += 1


def _paint_parts(s, x0, y0, x1, y1, r, start, end, parts, muted=False):
    # type: (_S, float, float, float, float, float, float, float, Sequence[Tuple[float, tuple]], bool) -> None
    """バーの [start, end] % 区間に内訳 (used_percent, color) を左から順に
    塗る。muted=True のときは薄い内訳色の上に市松模様を重ね、半透明に
    見せる (gauge="remaining" の消費済み区間用)。区間の左端は、バーの左端
    (約 0%) から塗るときだけ角を丸め、右端が区間の終わり (end) に達すると
    きはその丸い終端に合わせて角を丸くする。内訳に入らない残りは下地
    (TRACK / テーマ色) のまま。"""
    bw = x1 - x0
    # 角丸の一部だけ丸める (corners 指定) とき、PIL は半径が高さの半分に
    # 満たないことを要求する
    rc = max(0.0, min(r, (y1 - y0) / 2.0 - 1.0))
    cur = _clamp(float(start), 0.0, 100.0)
    last = len(parts) - 1
    for i, (pct, col) in enumerate(parts):
        seg = _clamp(float(pct), 0.0, max(0.0, end - cur))
        px0 = x0 + bw * cur / 100.0
        px1 = x0 + bw * (cur + seg) / 100.0
        if px1 - px0 > 1.0:
            rl = (i == 0 and start <= 0.5)  # バー左端からのみ丸める
            rr = (i == last and cur + seg >= end - 0.5)
            # 半径は区間の幅にも収める (極小区間は角丸なしの矩形)
            radius = max(0.0, min(rc, (px1 - px0) / 2.0 - 1.0))
            fill = _mix(col, TRACK, 0.85) if muted else col
            if radius <= 0.0:
                s.rectangle((px0, y0, px1, y1), fill=fill)
            else:
                s.rrect((px0, y0, px1, y1), radius=radius, fill=fill,
                        corners=(rl, rr, rr, rl))
            if muted:
                # 市松模様で半透明っぽく見せる (丸めた角の内側には置かない)
                cx0 = px0 + (radius if rl else 0.0)
                cx1 = px1 - (radius if rr else 0.0)
                _checker_rect(s, (cx0, y0, cx1, y1), _mix(col, TRACK, 0.55))
        cur += seg
        if cur >= 100.0 - 0.5:
            break


def _draw_gauge(s, box, win, pace, fill_color, state_color, gauge,
                marker=1.0, marks=True, left_mark=None, parts=None, muted=False):
    # type: (_S, Tuple[float, float, float, float], Window, Pace, tuple, tuple, str, float, bool, Optional[bool], Optional[Sequence[Tuple[float, tuple]]], bool) -> str
    """Window gauge bar. gauge="remaining": fill = what is left (full at
    100%); a 45-degree hatch in the state color over [predicted remaining,
    current remaining] shows how much of it will be gone by the reset, and a
    small "枯渇" mark sits at the left end when it is predicted to hit 0.
    gauge="used": fill = consumption piling up from the left; a dim
    state-color hatch on the unused part marks the projected end.
    Fill uses the service theme color `fill_color`; `state_color` is only
    used for the prediction hatch. Fixed budget boundaries (one line per
    day / hour): black 35% where they cross the fill, white 35% on the
    unfilled part, so they stay visible on bright theme colors too.
    parts は内訳 [(used_percent, color), ...]。あるとき消費した区間を内訳
    ごとに塗り分ける ("used": 左から順に各内訳色、残りはテーマ色 /
    "remaining": 右側の消費済み区間を TRACK 半分混ぜの内訳色)。parts が
    なくても描画結果は変わらない。
    muted=True のときは長い窓に止められた窓: 実際に使える量は 0 なので
    remaining は空・used は満杯の薄いバーにし、予測ハッチ・枯渇マーク・
    内訳・理想▼を描かず、バー全体を市松模様で無効表示にする
    (窓そのものの残量があるように見せない)。
    Returns the caption string."""
    x0, y0, x1, y1 = box
    r = (y1 - y0) / 2.0
    s.rrect(box, radius=r, fill=TRACK)
    bw = x1 - x0
    used_ok = _finite(win.used_percent)

    if gauge == "remaining":
        head = t("render.word.remaining")
        value = win.remaining_percent if used_ok else float("nan")
        ideal_pos = 100.0 - pace.ideal_used_percent \
            if _finite(pace.ideal_used_percent) else float("nan")
    else:
        head = t("render.gauge.used_head")
        value = win.used_percent
        ideal_pos = pace.ideal_used_percent
    if muted:
        # 長い窓に止められている: 実際に使える量は 0。remaining は空、
        # used は満杯の muted バーにする。予測ハッチ・枯渇マーク・内訳・
        # 理想▼は描かない。
        value = 0.0 if gauge == "remaining" else 100.0
        ideal_pos = float("nan")
    # 不明 (NaN / inf) はバーを描かない。0% や 100% の正常値に見せない。
    # ただし muted のとき value は確定値 (remaining=0% / used=100%) なので、
    # メイン窓の使用率が不明でも塗り幅は計算する。
    fill_frac = _clamp(value / 100.0, 0.0, 1.0) \
        if used_ok or muted else 0.0

    fill_w = bw * fill_frac
    if fill_w > 2:
        s.rrect((x0, y0, x0 + fill_w, y1), radius=r,
                fill=_mix(fill_color, TRACK, 0.85) if muted else fill_color)

    if parts and used_ok and not muted:
        parts = [(p, c) for p, c in parts if _finite(p)]
    else:
        parts = []
    if parts:
        if gauge == "remaining":
            # 右側の消費済み区間 [残り%, 100%] を、TRACK と半々に混ぜた
            # 内訳色で残りの境目から順に塗り分ける
            _paint_parts(s, x0, y0, x1, y1, r, value, 100.0, parts, muted=True)
        else:
            # 消費した区間 [0, 使用%] を左から順に内訳色で塗る
            _paint_parts(s, x0, y0, x1, y1, r, 0.0, fill_frac * 100.0, parts)

    pe = pace.projected_end_percent if _finite(pace.projected_end_percent) \
        else None
    if muted:
        pe = None
    if pe is not None and gauge == "remaining" and used_ok:
        # hatch the part of the fill predicted to be consumed by the reset
        pred_frac = _clamp(max(0.0, 100.0 - pe) / 100.0, 0.0, 1.0)
        px = x0 + bw * pred_frac
        fx = x0 + fill_w
        if px < fx - 2:
            # state color darkened so the hatch reads on any theme fill,
            # including bright ones (grok's near-white)
            _hatch_rect(s, (px, y0 + 2, fx, y1 - 2),
                        _mix(state_color, BLACK, 0.35))
        if (marks if left_mark is None else left_mark) and pe >= 100:
            # 左端の「枯渇」マーク: en では "Exhausted" と長いので、塗りの幅に
            # 収める (_fit_text が縮小 → 省略。狭い塗りでも描画をやめない)。
            ef, exhausted = _fit_text(s, t("render.gauge.exhausted"), "w7", 13,
                                      max(fill_w - 4, 12), min_size=9)
            s.text((x0 + 2, y0 - 5), exhausted, font=ef, fill=WHITE, anchor="ls")
    elif pe is not None and used_ok and pe > win.used_percent:
        ext_end = x0 + bw * _clamp(pe / 100.0, 0.0, 1.0)
        if ext_end - (x0 + fill_w) > 2:
            _hatch_rect(s, (x0 + fill_w, y0 + 2, ext_end, y1 - 2),
                        _dim(state_color, 0.4))
        if marks and pe > 100:
            cy = (y0 + y1) / 2.0
            tf = F("w7", 14)
            empty = t("render.gauge.exhausted")
            tw = s.textlength(empty, font=tf)
            s.text((x1 - 4, cy), empty, font=tf, fill=WHITE, anchor="rm")
            tx_ = x1 - 4 - tw - 10
            s.polygon([(tx_ - 8, cy - 5), (tx_ - 8, cy + 5), (tx_, cy)],
                      fill=WHITE)

    if muted:
        # バー全体を市松模様で無効表示にする (角丸の内側だけ)
        _checker_rect(s, (x0 + r, y0, x1 - r, y1), _mix(TRACK, BG, 0.5))

    # fixed budget boundaries: one line per day (hour) of the window;
    # dark over the fill, light over the track, neutral on the card ticks
    div_dark = _mix(fill_color, BLACK, 0.35)
    div_light = _mix(TRACK, WHITE, 0.35)
    div_tick = _mix(CARD_BG, WHITE, 0.35)
    n = _divisions(win)
    for k in range(1, n):
        lx = x0 + bw * k / n
        s.line((lx, y0 - 4, lx, y0), fill=div_tick, width=1)
        s.line((lx, y1, lx, y1 + 4), fill=div_tick, width=1)
        s.line((lx, y0, lx, y1),
               fill=div_dark if lx < x0 + fill_w else div_light, width=1)

    # ideal position: small white triangle pointing at the bar from above
    # (kept 4px clear of the bar so it does not touch the top edge)
    if _finite(ideal_pos):
        ix = x0 + bw * _clamp(ideal_pos / 100.0, 0.0, 1.0)
        s.polygon([(ix - 5 * marker, y0 - 13 * marker),
                   (ix + 5 * marker, y0 - 13 * marker),
                   (ix, y0 - 6 * marker)], fill=WHITE)

    return t("render.gauge.caption", head=head, value=_fmt_num(value),
             ideal=_fmt_num(ideal_pos))


def _stale_text(fetched_at):
    # type: (Optional[datetime]) -> str
    """カード右上の失敗中表示の文言。「HH:MM」は最後に取得に成功した時刻
    (fetched_at) のローカル時刻。"""
    l = _local(fetched_at)
    if l is None:
        return t("render.stale.text")
    return t("render.stale.at", hh=l.hour, mm=l.minute)


def _draw_stale_mark(s, x, y, stale, max_w):
    # type: (_S, float, float, Tuple[str, Optional[datetime]], float) -> None
    """取得失敗中も last good データを表示しているカードの右上に、小さめの
    警告色 (YELLOW) で「取得失敗中 HH:MM 時点」と描く。stale は (失敗理由,
    最終成功時刻)。呼び出し側がステータスバッジなどの右上の表示の下に置く。"""
    _reason, fetched_at = stale
    f, shown = _fit_text(s, _stale_text(fetched_at), "w6", 13, max_w, min_size=10)
    s.text((x, y), shown, font=f, fill=YELLOW, anchor="rt")


#: 大パネルで「前回」を大きい % の行に足しても、右の指標列に残す最低幅。
PREV_INDICATOR_MIN_W = 230


def _draw_service_card(s, box, name, main_item, subs, now, gauge, theme,
                       stale=None, parts=None, windows=None):
    # type: (_S, Tuple[int, int, int, int], str, tuple, List[dict], datetime, str, tuple, Optional[Tuple[str, Optional[datetime]]], Optional[List[Tuple[Window, tuple]]], Optional[Sequence[Pace]]) -> None
    """One large panel: main window (big number, indicators, main gauge) plus
    one compact row per sub window at the bottom, and a single advice line on
    the bottom row. `subs` are dicts {"pace", "label", "theme"}; a sub may
    belong to a different service (its own label and theme color). Gauges and
    the name dot use the theme color `theme`; state colors appear only on
    badge / advice / left band / prediction hatch, plus red / green
    on the % numbers when over / spare (white when percent_colors is
    off). windows は同じサービスの取得済みの窓すべて (遮断判定の候補)。
    None なら表示中の subs の窓だけを見る。"""
    x0, y0, x1, y1 = box
    card_w = x1 - x0
    narrow = card_w < NARROW_W
    mp = main_item[1]
    win = mp.window
    color = _STATUS_COLOR[mp.status]
    # 短いメイン窓が同じサービスの長い窓の使い切りに止められているときは、
    # その窓の状態 (EXHAUSTED) で描く。実際に使える量は 0 になる。候補は
    # 表示中のサブ窓だけでなく取得済みの全窓 (subs に出ていない窓でも止まる)。
    cands = windows if windows is not None \
        else [sub["pace"] for sub in subs]
    blocked = _blocked_by(mp, cands, now)

    # badge = the main window's status. Sub rows carry their own colors, so a
    # model-scoped sub ("週間 Fable") or another service must not drag the
    # whole card down. Only when the main window is short (just noise) does
    # the worst long window of the same service stand in.
    pool = [mp]
    if win.length < timedelta(days=1):
        long_subs = [sub["pace"] for sub in subs
                     if sub["pace"].window.provider == win.provider
                     and sub["pace"].window.length >= timedelta(days=1)]
        pool = long_subs or pool
    badge_status = max((p.status for p in pool),
                       key=lambda st: _STATUS_RANK[st])
    if blocked is not None:
        badge_status = blocked.status      # 止めている窓の状態 (EXHAUSTED)
    badge_color = _STATUS_COLOR[badge_status]
    monitor = win.provider in s.monitor_only
    on_credits = (not monitor and win.provider in s.credit_in_use
                  and badge_status is PaceStatus.EXHAUSTED)
    burning = (not monitor and blocked is None and not on_credits
               and badge_status is not PaceStatus.EXHAUSTED
               and mp.status is not PaceStatus.EXHAUSTED and win.provider in s.burn_mode)
    if monitor:
        badge_color = MONITOR
        color = MONITOR  # ゲージの予測ハッチも状態色にしない
    elif on_credits:
        # 上限到達でもクレジット残高で使える: バッジと左の帯を go 相当の紫にする
        badge_color = _STATUS_COLOR[PaceStatus.TIGHT]
    elif burning:
        badge_color = BURN
        color = BURN_TEXT

    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=badge_color,
            corners=(True, False, False, True))
    pad = 12 if narrow else 18
    tx0 = x0 + 6 + pad + 4
    tx1 = x1 - pad
    cw = tx1 - tx0

    # -- 1. header: service name + status badge -----------------------------
    # 監視のみの配色は保つが、長い窓に止められているときはバッジの文言を
    # 上限到達 (EXHAUSTED) にする (「監視のみ」だけでは使えないことが
    # 伝わらない)。
    if monitor and blocked is not None:
        badge = _badge(blocked.status)
    elif monitor:
        badge = t("render.badge.monitor_only")
    elif on_credits:
        badge = t("render.badge.credits")
    elif burning:
        badge = t("render.badge.burn")
    else:
        badge = _badge(badge_status)
    bf = F("w6", 17)
    bh = 26
    bx1 = tx1
    bx0 = bx1 - s.textlength(badge, font=bf) - 22
    by0, by1 = y0 + 14, y0 + 14 + bh
    s.rrect((bx0, by0, bx1, by1), radius=bh / 2.0, fill=badge_color)
    s.text(((bx0 + bx1) / 2.0, (by0 + by1) / 2.0 + 1), badge, font=bf,
           fill=_on(badge_color), anchor="mm")
    # 公式 status 源の障害印はサービス名の右に小さく添える。名前は印の幅を
    # 先に空けておき、長い名前でもバッジに重ならないようにする。
    mark = _service_mark(s, win.provider)
    mark_w = _service_mark_width(s, mark)
    nf, name_shown = _fit_text(s, name, "w7", 20 if narrow else 24,
                               max(1.0, bx0 - 10 - (tx0 + 20) - mark_w),
                               min_size=13)
    name_cy = (by0 + by1) / 2.0
    s.rrect((tx0, name_cy - 6, tx0 + 12, name_cy + 6),
            radius=6, fill=theme)
    s.text((tx0 + 20, name_cy), name_shown, font=nf, fill=TEXT,
           anchor="lm")
    if mark is not None:
        mark_x = tx0 + 20 + s.textlength(name_shown, font=nf) + s.lead_gap(6)
        _draw_service_mark(s, mark_x, name_cy, mark)

    # -- 2. main window: big number + word + label --------------------------
    pct = _pct(0.0 if gauge == "remaining" else 100.0) \
        if blocked is not None else _window_pct(win, gauge)
    word = t("render.word.remaining") if gauge == "remaining" \
        else t("render.word.used")
    pf = _fit_font(s, pct, "w8", 64 if narrow else 84, cw * 0.5, min_size=44)
    pw = s.textlength(pct, font=pf)
    num_base = y0 + (138 if narrow else 150)
    s.text((tx0, num_base), pct, font=pf,
           fill=WHITE if monitor else (BURN_TEXT if s.percent_colors else WHITE) if burning else _num_color(
               s, blocked.status if blocked is not None else mp.status),
           anchor="ls")
    wx = tx0 + pw + 12
    wf = F("w5", 17)
    s.text((wx, num_base + 2), word, font=wf, fill=TEXT_DIM, anchor="ls")
    block_end = wx + s.textlength(word, font=wf)
    if win.label:
        g = s.lead_gap(8)
        # 残り幅に合わせて縮小 → 省略 (5 列では固定 15px だと右端をはみ出す)。
        avail = tx1 - (block_end + g)
        # 止められているときは窓名にその窓自身の値を添える ("· 5時間 100%")
        label_txt = "· " + win.label if blocked is None else \
            "· %s %s" % (win.label, _window_pct(win, gauge))
        lf, shown = _fit_text(s, label_txt, "w5", 15,
                              max(1, avail), min_size=10)
        if avail > 0 and s.textlength(shown, font=lf) <= avail:
            s.text((block_end + g, num_base + 2), shown, font=lf,
                   fill=TEXT_FAINT, anchor="ls")
            block_end += g + s.textlength(shown, font=lf)
    prev_txt = _prev_line(mp, gauge) if blocked is None else None
    side_txt = prev_txt
    if blocked is not None and not win.label:
        # メイン窓そのものの値は小さく残す ("5h 100%")。前回の結果は出さない。
        # 窓名があるときは上の "· 5時間 100%" に含めたので重ねない
        side_txt = "%s %s" % (win.key, _window_pct(win, gauge))
    if side_txt:
        # 大きい % の横 ("残り · 週間" の後ろ) に同じ小ささで添え、経過など
        # 右の指標とは混ぜない。後ろに入りきらない広いカード (右に指標列が
        # ある) では "残り · 週間" の真上に置く。それも無理なら出さない。
        lf = F("w5", 15)
        tail = "· " + side_txt
        tail_w = s.textlength(tail, font=lf)
        prev_w = s.textlength(side_txt, font=lf)
        limit = tx1 if narrow else tx1 - PREV_INDICATOR_MIN_W
        g = s.lead_gap(8)
        if block_end + g + tail_w <= limit:
            s.text((block_end + g, num_base + 2), tail, font=lf,
                   fill=TEXT_FAINT, anchor="ls")
            block_end += g + tail_w
        elif not narrow and wx + prev_w <= limit:
            s.text((wx, num_base - 24), side_txt, font=lf, fill=TEXT_FAINT,
                   anchor="ls")
            block_end = max(block_end, wx + prev_w)

    # indicators: units follow the window (days / hours)
    el = _elapsed_line(mp, now, total=not narrow)
    # 枯渇の日時はカード内で 1 か所だけ: 下段のアドバイスが「このペースだと
    # … に尽きる」(burst) を出すときは、ここでは消費見込み % にする。
    burst_in_advice = (mp.burst_exhausts_at is not None
                       and mp.status is not PaceStatus.OVER)
    if mp.exhausts_at is not None and not burst_in_advice:
        proj = t("render.card.exhaust_at",
                 dt=_fmt_time_short(mp.exhausts_at, now),
                 span=_fmt_span(mp.exhausts_at - now))
    elif mp.projected_end_percent is not None:
        proj = t("render.card.projected", pct=_num(mp.projected_end_percent))
    else:
        proj = t("render.card.no_projection")
    blocked_txt = _blocked_line(blocked, now) if blocked is not None else None
    reset_span = _fmt_span(win.resets_at - now) if win.resets_at is not None else None
    reset_line = blocked_txt if blocked_txt is not None else (
        t("render.card.reset_line", dt=_fmt_dt(win.resets_at), span=reset_span)
        if win.resets_at is not None else t("render.card.no_reset"))

    balances = getattr(main_item[0], "balances", None) or []
    if balances:
        reset_line += " · " + _balance_text(balances[0])

    compact_indicators = narrow or tx1 - (block_end + 20) < 230
    credits = list(getattr(main_item[0], "reset_credits", None) or [])
    if stale is not None:
        _draw_stale_mark(s, tx1, by1 + (55 if compact_indicators and credits else 3), stale, cw)
    if compact_indicators and credits:
        label = t("render.credit.head", n=len(credits), tz=_tz_label(now))
        s.text((tx1, by1 + 13), label, font=F("w6", 14), fill=TEXT_DIM, anchor="rt")
        rows = _credit_rows(credits, now)
        if rows:
            f, shown = _fit_text(s, rows[0][0], "w4", 13, cw * 0.5, min_size=10)
            s.text((tx1, by1 + 34), shown, font=f, fill=rows[0][1], anchor="rt")
    if compact_indicators:
        l1 = el + ((" · " + blocked_txt) if blocked_txt is not None else
                   ((" · " + reset_line) if win.resets_at is not None else ""))
        if balances:
            l1 += " · " + _balance_text(balances[0])
        ind_lines = [l1, proj]
        for k, txt in enumerate(ind_lines):
            f, shown = _fit_text(s, txt, "w4", 16, cw, min_size=11)
            s.text((tx0, num_base + 24 + k * 23), shown, font=f,
                   fill=TEXT, anchor="lm")
        block_bottom = num_base + 24 + 23 + 12
        gy0, gy1 = y0 + 220, y0 + 246
    else:
        ix = block_end + 20
        avail = tx1 - ix
        # 残り幅が指標 1 列に足りないときは何も描かない (「…」だけを端に
        # はみ出させない)。広いカードでも大きい % とラベルで詰まる場合がある。
        if avail >= 60:
            ind_lines = [el, proj, reset_line]
            sizes = [_fit_font(s, t, "w4", 17, avail, min_size=12).size
                     for t in ind_lines]
            ind_f = F("w4", min(sizes))
            for k, txt in enumerate(ind_lines):
                f, shown = _fit_text(s, txt, "w4", ind_f.size, avail,
                                     min_size=11)
                s.text((ix, num_base - 38 + k * 26), shown, font=f,
                       fill=TEXT, anchor="lm")
        block_bottom = num_base + 26
        gy0, gy1 = y0 + 192, y0 + 218

    # -- 3. main gauge; fixed y for every card (sub rows live between the
    #       gauge and the advice line, and stay empty when there are none) --
    n_subs = len(subs)
    advice_cy = y1 - 24
    _draw_gauge(s, (tx0, gy0, tx1, gy1), win, mp, theme, color, gauge,
                left_mark=not narrow,
                parts=[(w.used_percent, c) for w, c in (parts or [])],
                muted=blocked is not None)

    # -- 4. sub-window rows between the gauge and the advice line, packed
    #       from just under the gauge (same top as the reset credits) --------
    first_cy = gy1 + 38.0
    if n_subs:
        first_cy = min(first_cy, advice_cy - 38 - (n_subs - 1) * 33)

    def row_cy(k):
        return first_cy + k * 33

    part_color = {w.id: c for w, c in (parts or [])}
    # サブ行のゲージの始まりと終わりを揃える: 内訳行・通常行それぞれで、
    # いちばん長いラベルと、いちばん幅の広い右側 (数値 + 語/状態) に合わせる。
    nf2 = F("w8", 17)
    wf2 = F("w5", 13)
    part_lx = part_rw = row_lx = row_nw = row_bw = 0.0
    for sub in subs:
        sw = sub["pace"].window
        label = sub["label"]
        lf = _fit_font(s, label, "w6", 16, cw * 0.24, min_size=10)
        if sw.part_of is not None:
            num = _pct(sw.used_percent)
            part_lx = max(part_lx, 4.0 * 2 + 7 + s.textlength(label, font=lf))
            part_rw = max(part_rw, s.textlength(num, font=nf2) + 6
                          + s.textlength(t("render.word.used"), font=wf2))
        else:
            num = _window_pct(sw, gauge)
            sub_blocked = _blocked_by(sub["pace"], list(cands) + [mp], now)
            txt = _sub_state(s, sub["pace"], sub_blocked)[1]
            row_lx = max(row_lx, s.textlength(label, font=lf))
            row_nw = max(row_nw, s.textlength(num, font=nf2))
            row_bw = max(row_bw, s.textlength(txt, font=F("w6", 15)))
    for k, sub in enumerate(subs):
        sp = sub["pace"]
        sw = sp.window
        cy = row_cy(k)
        label = sub["label"]
        if sw.part_of is not None:
            # 内訳行: 凡例の小さな丸 + ラベル、内訳色の細いバー (使用量ぶん
            # だけ塗る。gauge 設定に関係なく使用量で表示)、数値は「使用」の
            # 語を添える。状態バッジ・予測ハッチ・理想▼・目盛りなし。
            pcol = part_color.get(sw.id, sub["theme"])
            lf = _fit_font(s, label, "w6", 16, cw * 0.24, min_size=10)
            dr = 4.0
            s.rrect((tx0, cy - dr, tx0 + dr * 2, cy + dr), radius=dr,
                    fill=pcol)
            s.text((tx0 + dr * 2 + 7, cy), label, font=lf, fill=TEXT,
                   anchor="lm")
            lx = tx0 + part_lx + 12
            num = _pct(sw.used_percent)
            word = t("render.word.used")
            ww = s.textlength(word, font=wf2)
            nx = tx1 - ww - 6 - s.textlength(num, font=nf2)
            gx1 = tx1 - part_rw - 12
            if gx1 - lx >= 30:
                br = 3.5
                s.rrect((lx, cy - br, gx1, cy + br), radius=br, fill=TRACK)
                used_w = (gx1 - lx) * _clamp(sw.used_percent / 100.0, 0.0, 1.0) \
                    if _finite(sw.used_percent) else 0.0
                if used_w > 2:
                    s.rrect((lx, cy - br, lx + used_w, cy + br), radius=br,
                            fill=pcol)
            s.text((nx, cy), num, font=nf2, fill=TEXT, anchor="lm")
            s.text((tx1, cy), word, font=wf2, fill=TEXT_DIM, anchor="rm")
            continue
        sub_blocked = _blocked_by(sp, list(cands) + [mp], now)
        sst, txt = _sub_state(s, sp, sub_blocked)
        scol = BURN_TEXT if _sub_burn(s, sp, sub_blocked) else _STATUS_COLOR[sst]
        lf = _fit_font(s, label, "w6", 16, cw * 0.24, min_size=10)
        s.text((tx0, cy), label, font=lf, fill=TEXT, anchor="lm")
        lx = tx0 + row_lx + 12
        num = _window_pct(sw, gauge)
        nx1 = tx1 - row_bw - 12                   # 数値の右端 (行をまたいで揃える)
        gx1 = nx1 - row_nw - 12
        if gx1 - lx >= 50:
            _draw_gauge(s, (lx, cy - 7, gx1, cy + 7), sw, sp, sub["theme"],
                        scol, gauge, marker=0.7, marks=False)
        s.text((nx1, cy), num, font=nf2,
               fill=(BURN_TEXT if s.percent_colors else TEXT) if _sub_burn(s, sp, sub_blocked) else _num_color(s, sst, TEXT), anchor="rm")
        s.text((tx1, cy), txt, font=F("w6", 15), fill=scol, anchor="rm")

    # -- 4.5 reset credits: top-aligned under the gauge, or under the sub
    #       rows when there are any, down to the advice line ----------------
    credits = list(getattr(main_item[0], "reset_credits", None) or [])
    if credits and not compact_indicators:
        gap_top = (row_cy(n_subs - 1) + 22.0) if subs else (first_cy - 13.0)
        limit = advice_cy - 20.0
        _draw_reset_credits(s, tx0, cw, gap_top, limit, credits, now)

    # -- 5. advice (bottom row) ----------------------------------------------
    adv_pace = blocked if blocked is not None else mp
    adv = advice_text(adv_pace, narrow, now, on_credits=on_credits)
    # 止められているときは止めている窓が注記の役割を果たすので _sub_note は出さない
    note = None if blocked is not None else _sub_note(
        mp, subs, now, on_credits=not monitor and win.provider in s.credit_in_use)  # F2: 先に尽きるサブ窓に触れる
    color = (MONITOR if monitor else _STATUS_COLOR[PaceStatus.TIGHT] if on_credits
             else advice_color(adv_pace))  # burst の警告が出るときは spare / on_track でも黄 (バッジ・帯は status 色)
    if note:
        joined = "%s · %s" % (adv, note)
        if s.textlength(joined, F("w6", 22)) <= cw * 1.2:
            adv = joined
        else:
            # 並べると小さすぎて読めない: 先に尽きるサブ窓のほうが差し迫っているので注記だけ
            adv = note
            if not monitor and color not in (RED, YELLOW):
                color = YELLOW
    if burning:
        color = BURN_TEXT
    af, adv = _fit_text(s, adv, "w6", 22, cw, min_size=12)
    s.text((tx0, advice_cy), adv, font=af, fill=color, anchor="lm")


def _draw_error_card(s, box, g, theme):
    # type: (_S, Tuple[int, int, int, int], dict, tuple) -> None
    x0, y0, x1, y1 = box
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=GRAY,
            corners=(True, False, False, True))
    tx0 = x0 + 6 + 22
    tx1 = x1 - 20
    cy = (y0 + y1) / 2.0
    s.rrect((tx0, cy - 22, tx0 + 12, cy - 10), radius=6, fill=theme)
    cw = tx1 - (tx0 + 20)
    # quota の取得に失敗したカードでも、公式 status 源で障害が分かっていれば
    # サービス名の横に印を出す (「取れない」理由が向こう側の障害かもしれない)。
    mark = _service_mark(s, g.get("provider"))
    mark_w = _service_mark_width(s, mark)
    tf, name_shown = _fit_text(s, g["name"], "w7", 22,
                               max(1.0, cw - mark_w), min_size=13)
    s.text((tx0 + 20, cy - 16), name_shown, font=tf, fill=TEXT, anchor="lm")
    if mark is not None:
        _draw_service_mark(s, tx0 + 20 + s.textlength(name_shown, font=tf)
                           + s.lead_gap(6), cy - 16, mark)
    reason = t("render.error.reason",
               reason=g["error"] or t("render.error.unknown"))
    rf, reason_shown = _fit_text(s, reason, "w4", 17, cw, min_size=12)
    s.text((tx0, cy + 14), reason_shown, font=rf, fill=TEXT_DIM, anchor="lm")


def _draw_small_error(s, box, name, error, theme, provider=None):
    # type: (_S, Tuple[int, int, int, int], str, Optional[str], tuple, Optional[str]) -> None
    x0, y0, x1, y1 = box
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=GRAY,
            corners=(True, False, False, True))
    tx0 = x0 + 6 + 18
    tx1 = x1 - 16
    cy = (y0 + y1) / 2.0
    s.rrect((tx0, cy - 22, tx0 + 10, cy - 12), radius=5, fill=theme)
    # 大パネルのエラーカードと同じく、分かっていれば障害印を添える
    mark = _service_mark(s, provider) if provider else None
    mark_w = _service_mark_width(s, mark)
    tf, name_shown = _fit_text(s, name, "w7", 20,
                               max(1.0, tx1 - (tx0 + 18) - mark_w),
                               min_size=12)
    s.text((tx0 + 18, cy - 17), name_shown, font=tf, fill=TEXT, anchor="lm")
    if mark is not None:
        _draw_service_mark(s, tx0 + 18 + s.textlength(name_shown, font=tf)
                           + s.lead_gap(6), cy - 17, mark)
    reason = t("render.error.reason",
               reason=error or t("render.error.unknown"))
    rf, shown = _fit_text(s, reason, "w4", 15, tx1 - tx0, min_size=10)
    s.text((tx0, cy + 12), shown, font=rf, fill=TEXT_DIM, anchor="lm")


def _draw_small_panel(s, box, name, main_item, now, gauge, theme, stale=None,
                      parts=None, second=None, windows=None):
    # type: (_S, Tuple[int, int, int, int], str, tuple, datetime, str, tuple, Optional[Tuple[str, Optional[datetime]]], Optional[List[Tuple[Window, tuple]]], Optional[tuple], Optional[Sequence[Pace]]) -> None
    """One small slot panel: theme dot + service name + window label, a small
    status badge, a big remaining %, a divider + gauge (with the ideal
    triangle), the reset countdown and a one-line compact advice. stale is the
    (reason, fetched_at) tuple shown as the "取得失敗中" mark while the engine
    keeps displaying this provider's last good data.
    second = (group, ProviderUsage, Pace) of a shorter window (5 時間・日次):
    2 本目の細いバーを下に足す。縦を空けるため、リセットまでの時間は %
    の行の上に移し、% の字を少し小さくする (second が None なら従来どおり)."""
    x0, y0, x1, y1 = box
    mp = main_item[1]
    win = mp.window
    dual = second is not None
    # バッジ・左の帯・アドバイス行は、メインの窓の状態を基本にする。ただし
    # メインが 1 日未満の短い窓 (5 時間など) で、2 本目の 1 日以上の窓 (週間
    # など) の方が悪いときは、そちらの状態にする (悪い方を隠さない)。5 時間と
    # 週間は同じ枠を消費するので、週間がペース超過なのに 5 時間の「余裕あり」
    # だけが出るのを防ぐ。メインが悪いときはメインのまま。大きな % の色と
    # ゲージの予測ハッチ (state_color) はメイン窓自身の状態のまま。
    bp = mp
    if dual and win.length < timedelta(days=1):
        sp = second[2]
        if sp.window.length >= timedelta(days=1) \
                and _STATUS_RANK[sp.status] > _STATUS_RANK[mp.status]:
            bp = sp
    # メインの短い窓が同じサービスの長い窓の使い切りに止められているときは
    # その窓の状態で描く。候補は 2 本目のバーの有無に関係なく、同じ
    # サービスの取得済みの全窓 (windows)。None なら second 側の窓だけ見る。
    if windows is not None:
        cands = windows
    elif dual:
        cands = [p for _pu, p in second[0].get("usable") or []]
    else:
        cands = []
    blocked = _blocked_by(mp, cands, now)
    if blocked is not None:
        bp = blocked
    color = _STATUS_COLOR[bp.status]
    gauge_color = _STATUS_COLOR[mp.status]
    monitor = win.provider in s.monitor_only
    on_credits = (not monitor and win.provider in s.credit_in_use
                  and bp.status is PaceStatus.EXHAUSTED)
    burning = (not monitor and blocked is None and not on_credits
               and bp.status is not PaceStatus.EXHAUSTED
               and mp.status is not PaceStatus.EXHAUSTED and win.provider in s.burn_mode)
    if monitor:
        color = MONITOR
        gauge_color = MONITOR  # ゲージの予測ハッチも状態色にしない
    elif on_credits:
        # 上限到達でもクレジット残高で使える: バッジと左の帯を go 相当の紫にする
        color = _STATUS_COLOR[PaceStatus.TIGHT]
    elif burning:
        color = BURN
        gauge_color = BURN_TEXT

    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=color,
            corners=(True, False, False, True))
    pad = 16
    tx0 = x0 + 6 + pad + 2
    tx1 = x1 - pad
    cw = tx1 - tx0

    # -- 1. header: theme dot + "サービス名 · 窓ラベル", badge on the right --
    # 大パネルと同じく、監視のみでも遮断時はバッジ文言を上限到達にする
    if monitor and blocked is not None:
        badge = _badge(blocked.status)
    elif monitor:
        badge = t("render.badge.monitor_only")
    elif on_credits:
        badge = t("render.badge.credits")
    elif burning:
        badge = t("render.badge.burn")
    else:
        badge = _badge(bp.status)
    bf = F("w6", 13)
    bh = 22
    bx1 = tx1
    bx0 = bx1 - s.textlength(badge, font=bf) - 20
    by0, by1 = y0 + 12, y0 + 12 + bh
    s.rrect((bx0, by0, bx1, by1), radius=bh / 2.0, fill=color)
    s.text(((bx0 + bx1) / 2.0, (by0 + by1) / 2.0 + 1), badge, font=bf,
           fill=_on(color), anchor="mm")
    if stale is not None:
        # 取得失敗中: バッジの真下 (名前行より下) に重ならない位置
        _draw_stale_mark(s, tx1, by1 + 2, stale, cw)
    name_cy = (by0 + by1) / 2.0
    s.rrect((tx0, name_cy - 5, tx0 + 10, name_cy + 5), radius=5, fill=theme)
    nx = tx0 + 18
    # 公式 status 源の障害印を名前に添える (狭いので名前の幅を先に詰める)
    mark = _service_mark(s, win.provider)
    mark_w = _service_mark_width(s, mark)
    nf, name_shown = _fit_text(s, name, "w7", 19,
                               max(1.0, cw * 0.55 - mark_w), min_size=12)
    s.text((nx, name_cy), name_shown, font=nf, fill=TEXT, anchor="lm")
    name_end = nx + s.textlength(name_shown, font=nf)
    if mark is not None:
        mark_x = name_end + s.lead_gap(6)
        _draw_service_mark(s, mark_x, name_cy, mark)
        name_end = (mark_x + _SERVICE_MARK_TRI + _SERVICE_MARK_TEXT_GAP
                    + s.textlength(mark[1], font=F(*_SERVICE_MARK_FONT)))
    if win.label:
        # 印と窓ラベルのあいだに最低限の隙間を空ける (詰まって見えないように)。
        # 区切りの形 (「 · 」/「／」) に左右されない固定値にする。
        label_x = name_end + (_SERVICE_MARK_LABEL_GAP if mark is not None else 0.0)
        lf, shown = _fit_text(s, " · " + win.label, "w5", 14,
                              max(1.0, bx0 - 10 - label_x), min_size=10)
        s.text((label_x, name_cy), shown, font=lf, fill=TEXT_FAINT, anchor="lm")

    reset_span = _fmt_span(win.resets_at - now) if win.resets_at is not None \
        else None
    if blocked is not None:
        rtxt = _blocked_line(blocked, now)
    else:
        rtxt = t("render.card.reset_compact", span=reset_span) \
            if reset_span is not None else t("render.card.no_reset")

    balances = getattr(main_item[0], "balances", None) or []
    if balances:
        rtxt = _balance_text(balances[0]) + " · " + rtxt

    # -- 2. big remaining % ---------------------------------------------------
    pct = _pct(0.0 if gauge == "remaining" else 100.0) \
        if blocked is not None else _window_pct(win, gauge)
    word = t("render.word.remaining") if gauge == "remaining" \
        else t("render.word.used")
    pct_y = y0 + (88 if dual else 94)
    pf = _fit_font(s, pct, "w8", 48 if dual else 52, cw * 0.6,
                   min_size=30 if dual else 32)
    s.text((tx0, pct_y), pct, font=pf,
           fill=WHITE if monitor else (BURN_TEXT if s.percent_colors else WHITE) if burning else _num_color(
               s, blocked.status if blocked is not None else mp.status),
           anchor="ls")
    wx = tx0 + s.textlength(pct, font=pf) + 10
    word_f = F("w5", 15)
    s.text((wx, pct_y + 2), word, font=word_f, fill=TEXT_DIM, anchor="ls")
    if dual:
        # 2 本目のバーで縦が足りないので、リセットまでの時間は % の右 (「残り」
        # の上の空き) に置く。右上の取得失敗マークの下に収まる高さ・幅で。
        rf, rt = _fit_text(s, rtxt, "w4", 13, tx1 - wx, min_size=10)
        s.text((wx, pct_y - 22), rt, font=rf, fill=TEXT_DIM, anchor="ls")
    prev_txt = _prev_line(mp, gauge) if blocked is None else None
    side_txt = prev_txt
    if blocked is not None:
        # メイン窓そのものの値は小さく残す ("5時間 100%")。前回の結果は出さない
        side_txt = "%s %s" % (win.label or win.key, _window_pct(win, gauge))
    if side_txt:
        px = wx + s.textlength(word, font=word_f) + 10
        avail = tx1 - px
        if avail >= 60:
            vf, shown = _fit_text(s, side_txt, "w5", 13, avail, min_size=9)
            s.text((px, pct_y + 2), shown, font=vf, fill=TEXT_FAINT,
                   anchor="ls")

    # -- 3. divider + gauge ---------------------------------------------------
    gy0, gy1 = (y0 + 108, y0 + 122) if dual else (y0 + 122, y0 + 140)
    s.line((tx0, y0 + (96 if dual else 108), tx1, y0 + (96 if dual else 108)),
           fill=DIVIDER, width=1)
    _draw_gauge(s, (tx0, gy0, tx1, gy1), win, mp, theme, gauge_color,
                gauge, marker=0.7 if dual else 0.8, marks=False,
                parts=[(w.used_percent, c) for w, c in (parts or [])],
                muted=blocked is not None)
    if dual:
        _draw_second_bar(s, (tx0, tx1), y0 + 150, second, theme, gauge,
                         _blocked_by(second[2], list(cands) + [mp], now))

    # -- 4. reset countdown + reset credits + compact advice ------------------
    credits = list(getattr(main_item[0], "reset_credits", None) or [])
    adv = advice_text(bp, True, now, on_credits=on_credits)
    adv_fill = (MONITOR if monitor else _STATUS_COLOR[PaceStatus.TIGHT] if on_credits
                  else BURN_TEXT if burning else advice_color(bp))
    af, adv_shown = _fit_text(s, adv, "w6", 15, cw, min_size=10)

    if dual:
        # リセット表示は % の右に出した。下はアドバイス行だけ (リセット権の
        # 行は縦が足りず省略)。
        s.text((tx0, y1 - 8), adv_shown, font=af, fill=adv_fill,
               anchor="ls")
        return

    # リセット行は「目盛り下端 (ゲージ下端 +4px) 〜アドバイス行 bbox 上端」の
    # 帯に、実フォントの bbox で上下 2px 以上の余白を保てる行数だけ描く
    # (大パネルの _draw_reset_credits と同じ方針)。2 行 (残り時間 + リセット
    # 権) 入らなければ残り時間の 1 行に縮め、それも入らなければ描かない。
    band_top = y0 + 140 + 4 + 2          # 目盛り下端 + 最低余白
    band_bot = _text_bbox(s, (tx0, y1 - 8), adv_shown, af, "ls")[1] - 2
    avail = band_bot - band_top
    rows = []                            # (font, text, bbox) 上から順
    if credits:
        ctxt = _credit_compact(credits)
        for r_sz, c_sz in ((13, 12), (12, 11), (11, 10), (11, 9), (10, 9)):
            rf, rt = _fit_text(s, rtxt, "w4", r_sz, cw, min_size=10)
            rb = _text_bbox(s, (0, 0), rt, rf, "ls")
            rh = rb[3] - rb[1]
            if rh + 2 > avail:
                continue
            cf, ct = _fit_text(s, ctxt, "w5", c_sz, cw, min_size=9)
            cb = _text_bbox(s, (0, 0), ct, cf, "ls")
            if rh + 2 + (cb[3] - cb[1]) <= avail:
                rows = [(rf, rt, rb), (cf, ct, cb)]
                break
    if not rows:                         # 残り時間の 1 行だけ (リセット権は省略)
        rf, rt = _fit_text(s, rtxt, "w4", 13, cw, min_size=10)
        rb = _text_bbox(s, (0, 0), rt, rf, "ls")
        if rb[3] - rb[1] <= avail:
            rows = [(rf, rt, rb)]
    ty = band_top
    for f, txt, bb in rows:                  # txt: モジュールの t (i18n) を保つ
        s.text((tx0, ty - bb[1]), txt, font=f, fill=TEXT_DIM, anchor="ls")
        ty += (bb[3] - bb[1]) + 2
    # burst の警告が出るときは spare / fresh でも黄 (バッジ・帯は status 色)。
    # 遮断時は bp=止めている窓なのでアドバイスの色もそちらに合わせる
    # (dual 側と同じ。遮断でないとき bp は mp か second で従来どおり)。
    s.text((tx0, y1 - 8), adv_shown, font=af,
           fill=adv_fill, anchor="ls")
def _draw_second_bar(s, xs, cy, second, theme, gauge, sub_blocked=None):
    # type: (_S, Tuple[float, float], float, tuple, tuple, str, Optional[Pace]) -> None
    """小パネルの 2 本目のバー 1 行: 窓ラベル + ゲージ + 数値。second は
    (group, ProviderUsage, Pace)。大パネルのサブ行と同じ色の規則 (状態色は
    数値と予測ハッチだけ)。"""
    tx0, tx1 = xs
    sp = second[2]
    sw = sp.window
    sst = _sub_state(s, sp, sub_blocked)[0]
    scol = BURN_TEXT if _sub_burn(s, sp, sub_blocked) else _STATUS_COLOR[sst]
    label = sw.label or sw.key
    lf = _fit_font(s, label, "w6", 15, (tx1 - tx0) * 0.3, min_size=10)
    s.text((tx0, cy), label, font=lf, fill=TEXT, anchor="lm")
    num = _window_pct(sw, gauge)
    nf = F("w8", 17)
    s.text((tx1, cy), num, font=nf, fill=(BURN_TEXT if s.percent_colors else TEXT) if _sub_burn(s, sp, sub_blocked) else _num_color(s, sst, TEXT), anchor="rm")
    lx = tx0 + s.textlength(label, font=lf) + 12
    gx1 = tx1 - s.textlength(num, font=nf) - 12
    if gx1 - lx >= 50:
        _draw_gauge(s, (lx, cy - 7, gx1, cy + 7), sw, sp, theme, scol, gauge,
                    marker=0.7, marks=False)


# ------------------------------------------------------------------ entry ---

def _balance_text(balance: Balance) -> str:
    """Format a display-only amount with its label or the default balance label."""
    label = balance.label or t("providers.balance")
    if balance.text is not None:
        return "%s %s" % (label, balance.text)
    symbol = {"USD": "$", "CNY": "¥"}.get(balance.currency, balance.currency + " ")
    return "%s %s%.2f" % (label, symbol, balance.amount)


def _draw_balance_card(s, box, g, theme):
    # type: (_S, Tuple[int, int, int, int], dict, tuple) -> None
    """Draw a balance-only provider in the selected panel."""
    x0, y0, x1, y1 = box
    usage = g["items"][0][0]
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=theme,
            corners=(True, False, False, True))
    x = x0 + 24
    mark = _service_mark(s, usage.provider)
    font, name = _fit_text(s, g["name"], "w7", 20,
                           max(1.0, x1 - x - 16 - _service_mark_width(s, mark)),
                           min_size=13)
    s.text((x, y0 + 24), name, font=font, fill=TEXT, anchor="lm")
    if mark is not None:
        _draw_service_mark(s, x + s.textlength(name, font=font) + s.lead_gap(6),
                           y0 + 24, mark)
    # カードの高さ (小パネルは約 193px) から、名前行・行間・stale 表示の
    # 領域を引いて収まる行数を出す。溢れる分は「ほか N 件」1 行にまとめ、
    # その行の場所も先に確保する。
    first_cy = y0 + 58
    row_step = 27
    bottom_cy = y1 - (38 if usage.stale_error else 20)
    max_rows = int((bottom_cy - first_cy) // row_step) + 1 \
        if bottom_cy >= first_cy else 0
    balances = list(usage.balances)
    more = 0
    if len(balances) > max_rows:
        shown_count = max(0, max_rows - 1)
        more = len(balances) - shown_count
        balances = balances[:shown_count]
    for i, b in enumerate(balances):
        text = _balance_text(b)
        font, text = _fit_text(s, text, "w5", 18, x1 - x - 16, min_size=10)
        s.text((x, first_cy + i * row_step), text, font=font, fill=TEXT,
               anchor="lm")
    if more and max_rows > 0:
        text = t("render.balance.more", n=more)
        font, text = _fit_text(s, text, "w5", 18, x1 - x - 16, min_size=10)
        s.text((x, first_cy + len(balances) * row_step), text, font=font,
               fill=TEXT_DIM, anchor="lm")
    if usage.stale_error:
        _draw_stale_mark(s, x1 - 16, y1 - 25, g["stale"], x1 - x - 16)


# ローカル LLM サーバーの状態: 待ちあり > 満杯 > 空き の順で優先。
# gate.judge_local と同じ基準 (waiting > 0 → queued、running >= capacity → full)。
_LOCAL_STATE_COLOR = {"free": GREEN, "full": YELLOW, "queued": RED}
_LOCAL_STATE_KEY = {
    "free": "render.local.state_free",
    "full": "render.local.state_full",
    "queued": "render.local.state_queued",
}


def _local_state(slots):
    # type: (LocalSlots) -> str
    if slots.waiting > 0:
        return "queued"
    if slots.running >= slots.capacity:
        return "full"
    return "free"


def _draw_local_meter(s, box, free, capacity, color):
    # type: (_S, Tuple[float, float, float, float], int, int, tuple) -> None
    """ローカル LLM の空き枠メーターを box 内に描く。"""
    tx0, by0, tx1, by1 = box
    bar_h = by1 - by0
    bw = tx1 - tx0
    s.rrect((tx0, by0, tx1, by1), radius=bar_h / 2.0, fill=TRACK)
    lit_w = round(free / float(capacity) * bw) if capacity > 0 else 0
    if lit_w > 0:
        s.rrect((tx0, by0, tx0 + lit_w, by1),
                radius=min(bar_h / 2.0, lit_w / 2.0), fill=color)
    if 1 < capacity <= 16:
        div_dark = _mix(color, BLACK, 0.35)
        div_light = _mix(TRACK, WHITE, 0.35)
        for k in range(1, capacity):
            lx = round(tx0 + bw * k / float(capacity))
            s.line((lx, by0, lx, by1),
                   fill=div_dark if k < free else div_light, width=1)


def _draw_local_card(s, box, g, theme):
    # type: (_S, Tuple[int, int, int, int], dict, tuple) -> None
    """ローカル LLM サーバー (providers.local) の並列枠のカード。
    ヘッダー・数字・ゲージの Y 位置は通常のサービスカード (_draw_service_card /
    _draw_small_panel) と揃える。"""
    x0, y0, x1, y1 = box
    card_w = x1 - x0
    narrow = card_w < NARROW_W
    compact = (y1 - y0) < 300            # 小パネルかどうか
    slots = g["items"][0][0].slots
    state = _local_state(slots)
    color = _LOCAL_STATE_COLOR[state]
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=color,
            corners=(True, False, False, True))
    pad = 16 if compact else (12 if narrow else 18)
    tx0 = x0 + 6 + pad + (2 if compact else 4)
    tx1 = x1 - pad
    cw = tx1 - tx0

    # -- 1. header: theme dot + name, state badge on the right --
    badge = t(_LOCAL_STATE_KEY[state])
    bf = F("w6", 13 if compact else 17)
    bh = 22 if compact else 26
    bx1 = tx1
    bx0 = bx1 - s.textlength(badge, font=bf) - (20 if compact else 22)
    by0 = y0 + (12 if compact else 14)
    by1 = by0 + bh
    hy = (by0 + by1) / 2.0
    s.rrect((bx0, by0, bx1, by1), radius=bh / 2.0, fill=color)
    s.text(((bx0 + bx1) / 2.0, hy + 1), badge, font=bf, fill=_on(color),
           anchor="mm")
    dot_r = 5 if compact else 6
    name_gap = 18 if compact else 20
    s.rrect((tx0, hy - dot_r, tx0 + dot_r * 2, hy + dot_r),
            radius=dot_r, fill=theme)
    nf, name_shown = _fit_text(s, g["name"], "w7",
                               19 if compact else (20 if narrow else 24),
                               max(1.0, bx0 - 10 - (tx0 + name_gap)),
                               min_size=12 if compact else 13)
    s.text((tx0 + name_gap, hy), name_shown, font=nf, fill=TEXT, anchor="lm")

    # -- 2. big "free/capacity" + waiting count -----------------------------
    free = _clamp(slots.capacity - slots.running - slots.waiting, 0, slots.capacity)
    frac = "%d/%d" % (free, slots.capacity)
    free_word = t("render.local.free_word")
    wtxt = t("render.local.waiting", waiting=slots.waiting)
    frac_sz = 52 if compact else (64 if narrow else 84)
    word_sz = 15 if compact else 17
    wait_sz = 16 if compact else 18
    gap1, gap2 = (10 if compact else 12), 12
    while frac_sz > 24 and (
            s.textlength(frac, font=F("w8", frac_sz)) + gap1
            + s.textlength(free_word, font=F("w5", word_sz)) + gap2
            + s.textlength(wtxt, font=F("w6", wait_sz))) > cw:
        frac_sz -= 2
        word_sz = max(11, word_sz - 1)
        wait_sz = max(10, wait_sz - 1)
    pf = F("w8", frac_sz)
    cy = y0 + (94 if compact else (138 if narrow else 150))
    s.text((tx0, cy), frac, font=pf, fill=color, anchor="ls")
    wx = tx0 + s.textlength(frac, font=pf) + gap1
    word_f = F("w5", word_sz)
    s.text((wx, cy + 2), free_word, font=word_f, fill=TEXT_DIM, anchor="ls")
    free_end = wx + s.textlength(free_word, font=word_f)
    wf, shown_wait = _fit_text(s, wtxt, "w6", wait_sz,
                               max(1, tx1 - free_end - gap2), min_size=10)
    s.text((tx1, cy + 2), shown_wait, font=wf,
           fill=RED if slots.waiting > 0 else TEXT_DIM, anchor="rs")

    # -- 3. capacity meter (通常カードとゲージ Y 位置・高さを揃える) --------
    if compact:
        s.line((tx0, y0 + 108, tx1, y0 + 108), fill=DIVIDER, width=1)
        gy0, gy1 = y0 + 122, y0 + 140
    elif narrow or card_w <= DESKTOP_CELL_W:
        gy0, gy1 = y0 + 220, y0 + 246
    else:
        gy0, gy1 = y0 + 192, y0 + 218
    _draw_local_meter(s, (tx0, gy0, tx1, gy1), free, slots.capacity, color)


def _draw_large_column(s, box, p, colors, gauge, now):
    # type: (_S, Tuple[int, int, int, int], dict, Optional[dict], str, datetime) -> None
    """One large column: a service card, or the gray error card when the
    provider's fetch failed."""
    theme = _brand_color(colors, p["g"]["provider"])
    if p["main"] is None:
        if not p["g"]["error"] and p["g"]["items"][0][0].balances:
            _draw_balance_card(s, box, p["g"], theme)
            return
        if not p["g"]["error"] and p["g"]["items"][0][0].slots is not None:
            _draw_local_card(s, box, p["g"], theme)
            return
        _draw_error_card(s, box, p["g"], theme)
        return
    mi = p["main"]
    parts = p.get("parts") or []
    subs = []
    for (sg, su, sp) in p["subs"]:
        if su.provider != mi[0].provider:
            # sub frame of another service: label carries its name
            label = "%s %s" % (sg["name"], sp.window.label or sp.window.key)
        else:
            label = _sub_label(mi[1].window, sp.window)
        subs.append({"pace": sp, "label": label,
                     "theme": _brand_color(colors, su.provider)})
    _draw_service_card(s, box, p["g"]["name"], mi, subs, now, gauge, theme,
                       stale=p["g"].get("stale"), parts=parts,
                       windows=[wp for _pu, wp in p["g"]["usable"]])


def _service_states(value):
    # type: (Optional[object]) -> tuple
    """render に渡された service_status を ({provider: state}, stale の集合) にする。

    service_status.build_status が書く [{provider, state, ...}] のリストと、
    手で渡す {provider: state} / {provider: {"state": state}} の両方を受ける。
    stale=True の provider は印を淡くして、前回値のままであることを示す。"""
    states: dict = {}
    stale: set = set()
    if isinstance(value, dict):
        for provider, state in value.items():
            if isinstance(state, dict):
                if state.get("stale") is True:
                    stale.add(provider)
                state = state.get("state")
            if isinstance(provider, str) and isinstance(state, str):
                states[provider] = state
        return states, frozenset(stale)
    for entry in value or ():
        if not isinstance(entry, dict):
            continue
        provider, state = entry.get("provider"), entry.get("state")
        if not (isinstance(provider, str) and isinstance(state, str)):
            continue
        states[provider] = state
        if entry.get("stale") is True:
            stale.add(provider)
    return states, frozenset(stale)


def render(cards, now, offset=(0, 0), gauge="remaining", colors=None,
           layout=None, recommendation=None, percent_colors=True,
           separator=None, scale=1.0, week_start="sunday",
           monitor_only: Optional[Iterable[str]] = None,
           service_status=None, credit_in_use: Optional[Iterable[str]] = None,
           burn_mode: Optional[Iterable[str]] = None):
    """Render the 1920x462 canvas. `cards` are (provider, pace) pairs in
    display order; pace=None marks a provider whose fetch failed.
    gauge: "remaining" (fill = what is left, default) or "used"
    (fill = consumption piling up).
    colors: optional {provider: "#RRGGBB"} overriding the default
    BRAND_COLORS theme colors used for gauge fills and name dots.
    layout: panel placement; None -> auto_layout(cards).
    recommendation: F1 の「今使う先」の 1 行 (None ならヘッダは従来どおり)。
    percent_colors: True なら % の数字を状態色 (超過・枯渇は赤、余裕ありは緑)
    にする。False なら全部白。
    separator: 文言の区切り " · " をこの文字列に置き換える (None なら置き換えない。
    設定の "" は呼び出し側が default_separator() にする)。
    week_start: カレンダーパネル (main = "calendar") の週の始まり
    ("sunday" 既定 | "monday")。
    monitor_only: 振り分けで監視のみにした provider 名。そのカードは状態語
    (余裕あり・ペース超過など) の代わりに「監視のみ」を専用色 (MONITOR) で出し、
    % の数字も状態色にしない (緑・赤で「使える / 使えない」と誤解させない)。
    service_status: 公式 status 源の状態 ([{provider, state, ...}] または
    {provider: state})。degraded / outage の provider のカードには、サービス名
    の横に小さな障害印を添える (unknown / operational は印なし。カードは増やさない)。
    stale=True の provider は前回値のままなので、印を淡くして古さを示す。
    credit_in_use: [routing] use_credits に入っていてクレジット残高がある
    provider 名。そのカードが上限到達 (EXHAUSTED) のときはバッジを
    「クレジット使用」にし、バッジと左の帯を go 相当の紫にする (監視のみが優先)。
    group_columns() で
    最大 MAX_COLUMNS 列に組み立て、全列を等分幅で描く。large 列は大パネル 1 枚、
    small 列は上下 2 段の小パネル。main="" や解決できない id の small 段は
    空き枠として位置を保ち、解決できない large 列と両段空の small 列だけが
    消える (残りの列が詰まる)。"""
    if gauge not in ("remaining", "used"):
        raise ValueError("gauge must be 'remaining' or 'used'")
    if week_start not in WEEK_STARTS:
        raise ValueError("week_start must be 'sunday' or 'monday'")
    from PIL import Image

    img = Image.new("RGB", (round(CANVAS_W * scale), round(CANVAS_H * scale)), BG)
    s = _S(img, offset, scale)
    s.percent_colors = percent_colors
    s.sep = separator
    s.burn_mode = frozenset(burn_mode or ())
    s.monitor_only = frozenset(monitor_only or ())
    s.credit_in_use = frozenset(credit_in_use or ())
    s.service_status, s.service_status_stale = _service_states(service_status)
    _draw_header(s, now, recommendation)
    cols = _layout_columns(cards,
                           auto_layout(cards) if layout is None else layout)
    ncols = len(cols)
    if ncols == 0:
        return img
    area = (MARGIN, AREA_TOP, CANVAS_W - MARGIN, AREA_BOTTOM)
    aw = area[2] - area[0]
    col_w = (aw - (ncols - 1) * GAP) / ncols

    def col_box(i):
        x = float(area[0] + i * (col_w + GAP))
        return (int(round(x)), area[1], int(round(x + col_w)), area[3])

    small_h = (area[3] - area[1] - GAP) / 2.0
    for i, (kind, slots) in enumerate(cols):
        box = col_box(i)
        if kind == "large":
            if slots[0].get("calendar"):
                _draw_calendar(s, box, cards, colors, now, week_start)
            else:
                _draw_large_column(s, box, slots[0], colors, gauge, now)
            continue
        sboxes = [(box[0], area[1], box[2], int(round(area[1] + small_h))),
                  (box[0], int(round(area[1] + small_h + GAP)), box[2],
                   area[3])]
        for p, sbox in zip(slots, sboxes):
            if p is None:
                continue                # 空き段: 何も描かず位置だけ保つ
            if p.get("calendar"):
                _draw_calendar(s, sbox, cards, colors, now, week_start,
                               small=True)
                continue
            theme = _brand_color(colors, p["g"]["provider"])
            if p["main"] is None and not p["g"]["error"] and p["g"]["items"][0][0].balances:
                _draw_balance_card(s, sbox, p["g"], theme)
            elif p["main"] is None and not p["g"]["error"] \
                    and p["g"]["items"][0][0].slots is not None:
                _draw_local_card(s, sbox, p["g"], theme)
            elif p["main"] is None:
                _draw_small_error(s, sbox, p["g"]["name"], p["g"]["error"],
                                  theme, provider=p["g"]["provider"])
            else:
                _draw_small_panel(s, sbox, p["g"]["name"], p["main"], now,
                                  gauge, theme, stale=p["g"].get("stale"),
                                  parts=p.get("parts") or [],
                                  second=p.get("second"),
                                  windows=[wp for _pu, wp in p["g"]["usable"]])
    return img


def _draw_slim_panel(s, box, panel, colors, gauge, now):
    """Draw a single compact service cell without content outside its bounds."""
    g = panel["g"]
    theme = _brand_color(colors, g["provider"])
    main = panel["main"]
    if main is None:
        if not g["error"] and g["items"][0][0].balances:
            _draw_balance_card(s, box, g, theme)
        elif not g["error"] and g["items"][0][0].slots is not None:
            _draw_slim_local(s, box, g, theme)
        else:
            _draw_small_error(s, box, g["name"], g["error"], theme, provider=g["provider"])
        return
    x0, y0, x1, y1 = box
    usage, pace = main
    win = pace.window
    blocked = _blocked_by(pace, [p for _, p in g["usable"]], now)
    status = blocked.status if blocked is not None else pace.status
    color = _STATUS_COLOR[status]
    if win.provider in s.monitor_only:
        color = MONITOR
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=color,
            corners=(True, False, False, True))
    left, right = x0 + 24, x1 - 16
    badge = _badge(status)
    bf = F("w6", 12)
    bw = s.textlength(badge, font=bf) + 16
    bx = right - bw
    s.rrect((bx, y0 + 12, right, y0 + 34), radius=11, fill=color)
    s.text((bx + bw / 2, y0 + 23), badge, font=bf, fill=_on(color), anchor="mm")
    pct = _pct(0.0 if gauge == "remaining" else 100.0) if blocked else _window_pct(win, gauge)
    pf = F("w8", 27)
    px = bx - 10
    s.text((px, y0 + 30), pct, font=pf, fill=_num_color(s, status), anchor="rs")
    end = px - s.textlength(pct, font=pf) - 12
    s.rrect((left, y0 + 18, left + 10, y0 + 28), radius=5, fill=theme)
    name = g["name"] + ((" · " + win.label) if win.label else "")
    credits = list(usage.reset_credits or [])
    if credits:
        name += " · " + t("render.credit.count", n=len(credits))
    nf, shown = _fit_text(s, name, "w7", 18, max(1, end - left - 18), min_size=11)
    s.text((left + 18, y0 + 23), shown, font=nf, fill=TEXT, anchor="lm")
    _draw_gauge(s, (left, y0 + 64, right, y0 + 81), win, pace, theme, color,
                gauge, marks=False, muted=blocked is not None)


def _draw_slim_local(s, box, g, theme):
    x0, y0, x1, y1 = box
    slots = g["items"][0][0].slots
    state = _local_state(slots)
    color = _LOCAL_STATE_COLOR[state]
    free = _clamp(slots.capacity - slots.running - slots.waiting, 0, slots.capacity)
    s.rrect(box, radius=CARD_RADIUS, fill=CARD_BG)
    s.rrect((x0, y0, x0 + 6, y1), radius=3, fill=color,
            corners=(True, False, False, True))
    left, right = x0 + 24, x1 - 16
    badge = t(_LOCAL_STATE_KEY[state])
    bf = F("w6", 12)
    bw = s.textlength(badge, font=bf) + 16
    bx = right - bw
    s.rrect((bx, y0 + 12, right, y0 + 34), radius=11, fill=color)
    s.text((bx + bw / 2, y0 + 23), badge, font=bf, fill=_on(color), anchor="mm")
    frac = "%d/%d" % (free, slots.capacity)
    pf = F("w8", 27)
    px = bx - 10
    s.text((px, y0 + 30), frac, font=pf, fill=color, anchor="rs")
    end = px - s.textlength(frac, font=pf) - 12
    s.rrect((left, y0 + 18, left + 10, y0 + 28), radius=5, fill=theme)
    wait_txt = t("render.local.waiting", waiting=slots.waiting)
    wf = F("w6", 14)
    wait_w = s.textlength(wait_txt, font=wf)
    wait_x = end
    name_avail = wait_x - wait_w - 10 - (left + 18)
    if name_avail >= 40:
        s.text((wait_x, y0 + 23), wait_txt, font=wf,
               fill=RED if slots.waiting > 0 else TEXT_DIM, anchor="rm")
        nf, shown = _fit_text(s, g["name"], "w7", 18, name_avail, min_size=11)
        s.text((left + 18, y0 + 23), shown, font=nf, fill=TEXT, anchor="lm")
    else:
        nf, shown = _fit_text(s, wait_txt, "w6", 14, max(1, end - left - 18), min_size=10)
        s.text((left + 18, y0 + 23), shown, font=nf,
               fill=RED if slots.waiting > 0 else TEXT_DIM, anchor="lm")
    _draw_local_meter(s, (left, y0 + 64, right, y0 + 81), free, slots.capacity, color)


def render_desktop(cards, now, columns=3, target_width=None, gauge="remaining", colors=None,
                   layout=None, recommendation=None, percent_colors=True, separator=None,
                   week_start="sunday", monitor_only=None, service_status=None,
                   credit_in_use=None, burn_mode=None):
    """Render the desktop grid independently of the external display."""
    if gauge not in ("remaining", "used") or week_start not in WEEK_STARTS:
        raise ValueError("invalid gauge or week_start")
    if isinstance(columns, bool) or not isinstance(columns, int) or not 1 <= columns <= DESKTOP_MAX_COLUMNS:
        raise ValueError("invalid desktop columns")
    specs = list(auto_desktop_layout(cards) if layout is None else layout)[:DESKTOP_MAX_CELLS]
    lookups = _lookups(cards)
    fallbacks = fallback_mains(lookups, specs)
    panels = [_resolve_panel(lookups, sp, fb) if sp.main else None
              for sp, fb in zip(specs, fallbacks)]
    effective_cols = max(1, min(columns, len(specs)))

    def _cell_height(spec, panel):
        if spec.size == "large":
            return CELL_H
        if spec.size == "small" or (panel is not None and panel.get("calendar")):
            return SMALL_H
        return SLIM_H

    # 各列を独立に上詰め配置 (Masonry) する。隣の列に背の高いカードがあっても
    # 短いカードの直下に無駄な隙間が空かない (small 2 枚 + GAP = large 1 枚)。
    col_items = [[] for _ in range(effective_cols)]
    for idx, (sp, p) in enumerate(zip(specs, panels)):
        col_items[idx % effective_cols].append((sp, p))

    placements = []
    col_bottoms = []
    for col, items in enumerate(col_items):
        last_real = -1
        for k, (_sp, p) in enumerate(items):
            if p is not None:
                last_real = k
        y = AREA_TOP
        for sp, p in items[:last_real + 1]:
            h = _cell_height(sp, p)
            if p is not None:
                placements.append((col, y, h, sp, p))
            y += h + GAP
        if last_real >= 0:
            col_bottoms.append(y - GAP)

    base_w = MARGIN * 2 + effective_cols * DESKTOP_CELL_W + (effective_cols - 1) * GAP
    base_h = (max(col_bottoms) + 8) if col_bottoms else (AREA_TOP + SMALL_H + 8)
    desired = max(0.5, target_width / base_w) if target_width is not None else 1.0
    scale = min(desired, 3840 / base_w, 3840 / base_h)
    from PIL import Image

    img = Image.new("RGBA", (max(1, round(base_w * scale)), max(1, round(base_h * scale))), (0, 0, 0, 0))
    s = _S(img, (0, 0), scale)
    s.percent_colors, s.sep = percent_colors, separator
    s.burn_mode = frozenset(burn_mode or ())
    s.monitor_only = frozenset(monitor_only or ())
    s.credit_in_use = frozenset(credit_in_use or ())
    s.service_status, s.service_status_stale = _service_states(service_status)
    _draw_header(s, now, recommendation, width=base_w, pill=True)
    for col, y, h, spec, panel in placements:
        x = MARGIN + col * (DESKTOP_CELL_W + GAP)
        box = (x, y, x + DESKTOP_CELL_W, y + h)
        if panel.get("calendar"):
            _draw_calendar(s, box, cards, colors, now, week_start, small=spec.size != "large")
        elif spec.size == "large":
            _draw_large_column(s, box, panel, colors, gauge, now)
        elif spec.size == "slim":
            _draw_slim_panel(s, box, panel, colors, gauge, now)
        else:
            g = panel["g"]
            theme = _brand_color(colors, g["provider"])
            if panel["main"] is None and not g["error"] and g["items"][0][0].balances:
                _draw_balance_card(s, box, g, theme)
            elif panel["main"] is None and not g["error"] and g["items"][0][0].slots is not None:
                _draw_local_card(s, box, g, theme)
            elif panel["main"] is None:
                _draw_small_error(s, box, g["name"], g["error"], theme, provider=g["provider"])
            else:
                _draw_small_panel(s, box, g["name"], panel["main"], now, gauge, theme,
                                  stale=g.get("stale"), parts=panel.get("parts") or [],
                                  second=panel.get("second"), windows=[wp for _pu, wp in g["usable"]])
    return img


def render_error(message, now, scale=1.0):
    # type: (str, datetime, float) -> Image.Image
    from PIL import Image

    img = Image.new("RGB", (round(CANVAS_W * scale), round(CANVAS_H * scale)), BG)
    s = _S(img, (0, 0), scale)
    _draw_header(s, now)
    cy = (HEADER_H + CANVAS_H) / 2.0
    s.rrect((CANVAS_W / 2.0 - 22, cy - 86, CANVAS_W / 2.0 + 22, cy - 78),
            radius=4, fill=RED)
    s.text((CANVAS_W / 2.0, cy - 26), t("render.error.title"),
           font=F("w7", 34), fill=TEXT, anchor="mm")
    mf = _fit_font(s, message, "w4", 22, CANVAS_W - 2 * MARGIN - 120, min_size=14)
    s.text((CANVAS_W / 2.0, cy + 26), message, font=mf, fill=TEXT_DIM,
           anchor="mm")
    return img
