"""5 列・6 列 (列幅 約 365px・約 301px) の描画で文字がカード内に収まり重ならないことの回帰テスト。

- ローカル LLM カードの「残り」と「待ち n」が重ならない (文字サイズを縮小)。
- large パネルの窓ラベルが残り幅に合わせて縮小・省略され、右端をはみ出さない。
4 列以下の見た目は tests/reference_*.png の比較テストで別途確認している。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image, ImageDraw

from quotacanvas import render as render_mod
from quotacanvas.i18n import set_language
from quotacanvas.models import LocalSlots, PaceStatus, ProviderUsage, Window
from quotacanvas.pacing import compute_pace
from quotacanvas.render import (AREA_BOTTOM, AREA_TOP, CANVAS_W, GAP, MARGIN,
                                PanelSpec, render)

NOW = datetime(2026, 10, 24, 9, 0, 0, tzinfo=timezone.utc)
BOTH_WIDTHS = pytest.mark.parametrize("ncols", [5, 6])


def _card_box(i, ncols):
    """render の col_box() と同じ ncols 列のカード矩形。"""
    aw = CANVAS_W - 2 * MARGIN
    col_w = (aw - (ncols - 1) * GAP) / ncols
    x = float(MARGIN + i * (col_w + GAP))
    return (int(round(x)), AREA_TOP, int(round(x + col_w)), AREA_BOTTOM)


def _service_card(provider, label="週間", used=0.0):
    win = Window(provider, "weekly", label, used,
                 NOW + timedelta(days=5), timedelta(days=7))
    pu = ProviderUsage(provider, provider.title(), [win], None, NOW)
    return (pu, compute_pace(win, [], NOW))


def _capture_texts(monkeypatch):
    """_S.text を包んで (表示文言, xy, font, anchor) を記録する。"""
    records = []
    orig = render_mod._S.text

    def spy(self, xy, txt, font, fill, anchor=None):
        records.append((self._t(txt), tuple(xy), font, anchor))
        orig(self, xy, txt, font, fill, anchor)

    monkeypatch.setattr(render_mod._S, "text", spy)
    return records


def _bboxes(records):
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    return [(txt, d.textbbox(xy, txt, font=font, anchor=anchor))
            for txt, xy, font, anchor in records]


def _in_card(records, col, ncols):
    """その列のカードに描かれた文字だけ (xy の x が列内)。"""
    x0, _y0, x1, _y1 = _card_box(col, ncols)
    return [r for r in records if x0 <= r[1][0] <= x1]


@BOTH_WIDTHS
def test_local_card_texts_fit_and_do_not_overlap_in_narrow_columns(monkeypatch, ncols):
    monkeypatch.setattr("quotacanvas.i18n._current", "ja")
    records = _capture_texts(monkeypatch)
    local = ProviderUsage("local:test-server", "test-server", [], None, NOW,
                          slots=LocalSlots(0, 0, 16))
    cards = [(local, None)] + [_service_card("p%d" % i) for i in range(ncols - 1)]
    layout = [PanelSpec(main="local:test-server")]
    layout += [PanelSpec(main="p%d:weekly" % i) for i in range(ncols - 1)]
    img = render(cards, NOW, layout=layout)
    assert img.size == (1920, 462)

    x0, _y0, x1, _y1 = _card_box(0, ncols)
    texts = {txt: bbox for txt, bbox in _bboxes(_in_card(records, 0, ncols))}
    frac = texts["16/16"]
    free = texts["残り"]
    wait = texts["待ち 0"]
    for b in (frac, free, wait):
        assert b[0] >= x0 - 1 and b[2] <= x1 + 1, b
    # 「16/16」「残り」「待ち 0」が左から順に重ならない
    assert frac[2] <= free[0] + 0.5, (frac, free)
    assert free[2] <= wait[0] + 0.5, (free, wait)
    assert wait[2] <= x1 + 1


@BOTH_WIDTHS
def test_large_panel_label_fits_in_narrow_columns(monkeypatch, ncols):
    monkeypatch.setattr("quotacanvas.i18n._current", "en")
    records = _capture_texts(monkeypatch)
    target = _service_card("claude", label="Weekly Fable 5.1")
    cards = [target] + [_service_card("p%d" % i) for i in range(ncols - 1)]
    layout = [PanelSpec(main="claude:weekly")]
    layout += [PanelSpec(main="p%d:weekly" % i) for i in range(ncols - 1)]
    img = render(cards, NOW, layout=layout)
    assert img.size == (1920, 462)

    x0, _y0, x1, _y1 = _card_box(0, ncols)
    bbs = _bboxes(_in_card(records, 0, ncols))
    word = next(b for txt, b in bbs if txt == "left")
    labels = [(txt, b) for txt, b in bbs if txt.startswith("·")]
    assert word[2] <= x1 + 1, word
    for txt, b in labels:
        # 省略された場合も、描かれた場合はカード右端の内側に収まる
        assert b[0] >= x0 - 1 and b[2] <= x1 + 1, (txt, b)
        assert word[2] <= b[0] + 0.5, (word, txt, b)
    # この列の文字はどれもカードの左右からはみ出さない
    for txt, b in bbs:
        assert b[0] >= x0 - 1 and b[2] <= x1 + 1, (txt, b)


@pytest.mark.parametrize("monitor", [False, True])
@pytest.mark.parametrize("state", [None, "outage"])
@pytest.mark.parametrize("lang", ["ja", "en"])
def test_twelve_small_cards_have_no_overlapping_text(monkeypatch, lang, state, monitor):
    """6 列 × 2 段。長い名前・2 本目のバー・障害印・各状態のバッジを組み合わせる。"""
    monkeypatch.setattr("quotacanvas.i18n._current", lang)
    records = _capture_texts(monkeypatch)
    pills = []
    draw_rect = render_mod._S.rrect

    def spy_rect(self, box, *args, **kwargs):
        if abs(box[3] - box[1] - 22) < 0.1:  # 状態バッジの枠
            pills.append(box)
        draw_rect(self, box, *args, **kwargs)

    monkeypatch.setattr(render_mod._S, "rrect", spy_rect)
    providers = ["vercel", "fireworks", "commandcode", "opendesign"] * 3
    names = ["Vercel", "Fireworks", "Command Code GOAT", "OpenDesign Plus"] * 3
    statuses = list(PaceStatus)
    cards, layout = [], []
    for i, (provider, name) in enumerate(zip(providers, names)):
        pid = provider if i < 4 else "%s@a%d" % (provider, i)
        month = Window(pid, "30d", "月間", 10.0 * (i % 10), NOW + timedelta(days=29, hours=17),
                       timedelta(days=30))
        short = Window(pid, "5h", "5時間", 40.0, NOW + timedelta(hours=3), timedelta(hours=5))
        pu = ProviderUsage(pid, name, [month, short], None, NOW)
        for win in pu.windows:
            pace = compute_pace(win, [], NOW)
            pace.status = statuses[i % len(statuses)]
            pace.previous_used = 0.0
            cards.append((pu, pace))
        layout.append(PanelSpec(main=month.id, size="small", second_window=short.id))
    img = render(cards, NOW, layout=layout,
                 service_status={p: state for p in set(providers)} if state else None,
                 monitor_only=set(providers) if monitor else None)
    assert img.size == (1920, 462)

    middle = (AREA_TOP + AREA_BOTTOM) / 2
    for col in range(6):
        x0, y0, x1, y1 = _card_box(col, 6)
        for top, bottom in ((y0, middle), (middle, y1)):
            boxes = _bboxes([r for r in _in_card(records, col, 6) if top <= r[1][1] < bottom])
            assert boxes
            pill = next(p for p in pills if x0 <= p[0] <= x1 and top <= p[1] < bottom)
            for txt, b in boxes:  # 見出し行の文字はバッジの枠の手前で終わる
                if b[0] < pill[0] and min(b[3], pill[3]) > max(b[1], pill[1]):
                    assert b[2] <= pill[0], (txt, b, pill)
            for n, (txt, b) in enumerate(boxes):
                assert b[0] >= x0 - 1 and b[2] <= x1 + 1, (txt, b)
                assert b[1] >= top - 1 and b[3] <= bottom + 1, (txt, b)
                for other, o in boxes[n + 1:]:
                    assert (min(b[2], o[2]) - max(b[0], o[0]) <= 1
                            or min(b[3], o[3]) - max(b[1], o[1]) <= 1), (txt, b, other, o)


def teardown_module():
    set_language("auto")
