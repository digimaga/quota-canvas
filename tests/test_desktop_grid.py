from datetime import datetime, timezone

import pytest

from quotacanvas.config import (ConfigError, apply_config_changes, config_from_dict,
                                config_to_dict, load_config, save_config)
from quotacanvas.config_loss import detect_config_loss
from quotacanvas.models import ProviderUsage
from quotacanvas.render import (AREA_TOP, CELL_H, DESKTOP_CELL_W, GAP, MARGIN,
                                PanelSpec, auto_desktop_layout, render_desktop)
from quotacanvas.status import build_status

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_desktop_config_roundtrip_and_apply(tmp_path):
    cfg = config_from_dict({"desktop": {"columns": 6, "panels": [
        {"main": "calendar"}, {"main": "", "size": "small"}]}})
    path = tmp_path / "config.toml"
    save_config(cfg, path)
    original = config_to_dict(load_config(path))
    assert original["desktop"]["columns"] == 6
    assert len(original["desktop"]["panels"]) == 2
    assert not detect_config_loss(path.read_text(), path.read_text())["unknown_keys"]
    edited = config_to_dict(cfg)
    edited["desktop"]["columns"] = 2
    assert config_to_dict(apply_config_changes(original, edited, path))["desktop"]["columns"] == 2
    assert config_from_dict({}).desktop.panels == ()


@pytest.mark.parametrize("value", [0, 7, True, 1.5, "3"])
def test_invalid_columns(value):
    with pytest.raises(ConfigError):
        config_from_dict({"desktop": {"columns": value}})


def test_desktop_cell_limit():
    small = {"main": "", "size": "small"}
    assert len(config_from_dict({"desktop": {"panels": [small] * 30}}).desktop.panels) == 30
    with pytest.raises(ConfigError):
        config_from_dict({"desktop": {"panels": [small] * 31}})


def test_auto_layout_keeps_services_and_caps():
    cards = [(ProviderUsage(f"test{i}", f"Service {i}", [], "error", NOW), None)
             for i in range(35)]
    specs = auto_desktop_layout(cards)
    assert len(specs) == 30
    assert all(p.size == "large" for p in specs)


@pytest.mark.parametrize("columns", range(1, 7))
def test_desktop_grid_dimensions(columns):
    specs = [PanelSpec("calendar") for _ in range(12)]
    image = render_desktop([], NOW, columns=columns, layout=specs, recommendation="Recommendation")
    width = MARGIN * 2 + columns * DESKTOP_CELL_W + (columns - 1) * GAP
    rows = (12 + columns - 1) // columns
    height = AREA_TOP + rows * CELL_H + (rows - 1) * GAP + 8
    scale = min(1, 3840 / width, 3840 / height)
    assert image.size == (round(width * scale), round(height * scale))
    assert max(image.size) <= 3840


def test_mixed_cells_and_requested_width():
    specs = [PanelSpec("calendar"), PanelSpec("calendar", size="small"),
             PanelSpec("calendar", size="small")]
    image = render_desktop([], NOW, columns=2, layout=specs, target_width=1000)
    assert image.width == 1000
    assert image.height < 3840


def test_status_desktop_layout_and_columns():
    cfg = config_from_dict({"desktop": {"columns": 5}})
    specs = [PanelSpec("calendar")]
    payload = build_status(cfg, [], [], NOW, desktop_layout=specs)
    assert payload["desktop_columns"] == 5
    assert payload["desktop_layout"][0]["main"] == "calendar"


def test_cli_json_roundtrip_and_apply(tmp_path, monkeypatch, capsys):
    import io
    import json
    from quotacanvas import cli
    path = tmp_path / "config.toml"
    args = ["--config", str(path), "config"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"desktop": {
        "columns": 4, "panels": [{"main": "calendar"}]}})))
    assert cli.main(args + ["--set-json"]) == 0
    capsys.readouterr()
    assert cli.main(args + ["--json"]) == 0
    original = json.loads(capsys.readouterr().out)
    assert original["desktop"]["columns"] == 4
    edited = json.loads(json.dumps(original))
    edited["desktop"]["columns"] = 2
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"original": original, "edited": edited})))
    assert cli.main(args + ["--apply-json"]) == 0
    assert config_to_dict(load_config(path))["desktop"]["columns"] == 2


def test_empty_configured_cell_keeps_its_grid_position():
    specs = [PanelSpec("missing"), PanelSpec("calendar")]
    image = render_desktop([], NOW, columns=2, layout=specs)
    assert image.width == 2 * MARGIN + 2 * DESKTOP_CELL_W + GAP


def test_desktop_local_meter_aligns_with_service_gauge(monkeypatch):
    from datetime import timedelta
    from quotacanvas import render as render_mod
    from quotacanvas.models import LocalSlots, Window
    from quotacanvas.pacing import compute_pace

    gauge_ys = []
    meter_ys = []
    orig_gauge = render_mod._draw_gauge
    orig_meter = render_mod._draw_local_meter

    def spy_gauge(s, box, *args, **kwargs):
        gauge_ys.append((box[1], box[3]))
        return orig_gauge(s, box, *args, **kwargs)

    def spy_meter(s, box, *args, **kwargs):
        meter_ys.append((box[1], box[3]))
        return orig_meter(s, box, *args, **kwargs)

    monkeypatch.setattr(render_mod, "_draw_gauge", spy_gauge)
    monkeypatch.setattr(render_mod, "_draw_local_meter", spy_meter)

    win = Window("glm", "5h", "5時間", 10.0, NOW + timedelta(hours=4), timedelta(hours=5))
    pu = ProviderUsage("glm", "GLM Pro", [win], None, NOW)
    local_pu = ProviderUsage("local:ds", "DeepSeek", [], None, NOW, slots=LocalSlots(0, 0, 4))
    cards = [(pu, compute_pace(win, [], NOW)), (local_pu, None)]
    for size in ("large", "small", "slim"):
        gauge_ys.clear()
        meter_ys.clear()
        render_desktop(cards, NOW, columns=2,
                       layout=[PanelSpec("glm:5h", size=size), PanelSpec("local:ds", size=size)])
        assert gauge_ys and meter_ys and gauge_ys[0] == meter_ys[0], (size, gauge_ys, meter_ys)


def test_desktop_columns_pack_upward_without_vertical_gaps(monkeypatch):
    from quotacanvas import render as render_mod

    boxes = []
    orig_cal = render_mod._draw_calendar

    def spy_cal(s, box, *args, **kwargs):
        boxes.append(tuple(box))
        return orig_cal(s, box, *args, **kwargs)

    monkeypatch.setattr(render_mod, "_draw_calendar", spy_cal)
    # 2 列: 列0=[large, small, small], 列1=[large, large]
    # 列0の3枚目 small は隣列の large に引っ張られず、2枚目 small の真下に詰まること
    specs = [
        PanelSpec("calendar", size="large"), PanelSpec("calendar", size="large"),
        PanelSpec("calendar", size="small"), PanelSpec("calendar", size="large"),
        PanelSpec("calendar", size="small"),
    ]
    img = render_desktop([], NOW, columns=2, layout=specs)
    col0 = [b for b in boxes if b[0] == MARGIN]
    col1 = [b for b in boxes if b[0] > MARGIN]
    assert len(col0) == 3 and len(col1) == 2
    assert col0[1][1] == AREA_TOP + CELL_H + GAP
    assert col0[2][1] == col0[1][3] + GAP
    # small 2 枚 + GAP (193 + 16 + 193 = 402) は large 1 枚と下端が揃う
    assert col0[2][3] == col1[1][3]
    assert img.height == col1[1][3] + 8


def test_empty_large_cell_is_desktop_only():
    from quotacanvas.cli import _render_layout
    data = {"main": "", "size": "large"}
    cfg = config_from_dict({"desktop": {"columns": 2, "panels": [data, {"main": "calendar"}]}})
    specs = _render_layout(cfg, [], panels=cfg.desktop.panels)
    payload = build_status(cfg, [], [], NOW, desktop_layout=specs)
    assert payload["desktop_layout"][0] == {"main": "", "subs": [], "size": "large"}
    assert render_desktop([], NOW, columns=2, layout=specs).width == 2 * MARGIN + 2 * DESKTOP_CELL_W + GAP
    with pytest.raises(ConfigError):
        config_from_dict({"layout": {"panels": [data]}})
    with pytest.raises(ConfigError):
        config_from_dict({"desktop": {"panels": [{"size": "large"}]}})


def test_desktop_empty_cells_and_gaps_are_transparent():
    specs = [PanelSpec("calendar") for _ in range(11)]
    image = render_desktop([], NOW, columns=4, layout=specs)
    assert image.mode == "RGBA"
    # 右下の空きマス (row=2, col=3) は完全透明
    empty_x = MARGIN + 3 * (DESKTOP_CELL_W + GAP) + DESKTOP_CELL_W // 2
    empty_y = AREA_TOP + 2 * (CELL_H + GAP) + CELL_H // 2
    assert image.getpixel((empty_x, empty_y))[3] == 0
    # 左上のカード内部は不透明
    card_x = MARGIN + DESKTOP_CELL_W // 2
    card_y = AREA_TOP + CELL_H // 2
    assert image.getpixel((card_x, card_y))[3] == 255
    # ヘッダー帯は不透明
    assert image.getpixel((image.width // 2, 20))[3] == 255


def test_desktop_slim_config_and_external_rejection():
    spec = {"main": "calendar", "size": "slim"}
    cfg = config_from_dict({"desktop": {"panels": [spec]}})
    assert config_to_dict(cfg)["desktop"]["panels"][0]["size"] == "slim"
    with pytest.raises(ConfigError):
        config_from_dict({"layout": {"panels": [spec]}})
    for field, value in [("subs", ["test:daily"]), ("second_bar", True),
                         ("second_window", "test:daily")]:
        with pytest.raises(ConfigError):
            config_from_dict({"desktop": {"panels": [{**spec, field: value}]}})


def test_desktop_rows_use_independent_cell_heights():
    from quotacanvas.render import SMALL_H, SLIM_H
    cards = [(ProviderUsage("bad", "Bad", [], "error", NOW), None)]
    specs = [PanelSpec("calendar", size="large"), PanelSpec("bad", size="slim"),
             PanelSpec("bad", size="slim"), PanelSpec("bad", size="slim"),
             PanelSpec("calendar", size="slim"), PanelSpec("", size="large")]
    image = render_desktop(cards, NOW, columns=2, layout=specs)
    assert image.height == AREA_TOP + CELL_H + SLIM_H + SMALL_H + 2 * GAP + 8
    # 列 1 の 2 枚目 slim は上詰めされ、その下が透明になる
    assert image.getpixel((MARGIN + DESKTOP_CELL_W + GAP + 200, AREA_TOP + SLIM_H + GAP + 20))[3] == 255
    assert image.getpixel((MARGIN + DESKTOP_CELL_W + GAP + 200, AREA_TOP + 2 * SLIM_H + GAP + 20))[3] == 0
    assert image.getpixel((MARGIN + 200, AREA_TOP + CELL_H + GAP + 50))[3] == 255


def test_slim_roundtrip_through_config_apply(tmp_path):
    cfg = config_from_dict({"desktop": {"panels": [{"main": "", "size": "slim"}]}})
    path = tmp_path / "config.toml"
    save_config(cfg, path)
    original = config_to_dict(load_config(path))
    result = apply_config_changes(original, original, path)
    assert config_to_dict(result)["desktop"]["panels"][0]["size"] == "slim"


def test_auto_layout_prioritizes_detailed_services():
    from datetime import timedelta
    from quotacanvas.models import ResetCredit, Window
    from quotacanvas.pacing import compute_pace
    def make(provider, credits=()):
        win = Window(provider, "weekly", "Weekly", 30, NOW + timedelta(days=4), timedelta(days=7))
        usage = ProviderUsage(provider, provider, [win], None, NOW, reset_credits=list(credits))
        return usage, compute_pace(win, [], NOW)
    credit = ResetCredit("Example", NOW, NOW + timedelta(days=3))
    specs = auto_desktop_layout([make("first"), make("detailed", [credit]), make("last")])
    assert [(s.main, s.size) for s in specs] == [("detailed:weekly", "large"),
                                                  ("first:weekly", "small"), ("last:weekly", "small")]


def test_slim_card_renders_and_status_keeps_size():
    from datetime import timedelta
    from quotacanvas.models import Window
    from quotacanvas.pacing import compute_pace
    from quotacanvas.render import SLIM_H
    win = Window("sample", "weekly", "Weekly", 30, NOW + timedelta(days=4), timedelta(days=7))
    usage = ProviderUsage("sample", "Sample", [win], None, NOW)
    cards = [(usage, compute_pace(win, [], NOW))]
    specs = [PanelSpec("sample:weekly", size="slim")]
    image = render_desktop(cards, NOW, columns=1, layout=specs)
    assert image.height == AREA_TOP + SLIM_H + 8
    assert image.getpixel((MARGIN + 200, AREA_TOP + 50))[3] == 255
    assert build_status(config_from_dict({}), cards, [usage], NOW, desktop_layout=specs)["desktop_layout"][0]["size"] == "slim"
