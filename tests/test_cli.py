"""CLI 単体テスト: detect --json / config --json / config --set-json / set-key。

ネットワーク・キーチェーンはモックし、実際の I/O は tmp_path 内だけ。
once の描画テストでは render もモックする。
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from quotacanvas import cli, keychain, providers
from quotacanvas.config import config_to_dict, load_config
from quotacanvas.models import ProviderUsage, Window
from quotacanvas.render import PanelSpec

NOW = datetime(2026, 10, 24, 9, 0, 0, tzinfo=timezone.utc)


def _run(monkeypatch, capsys, argv, stdin=""):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    rc = cli.main(list(argv))
    out = capsys.readouterr().out
    return rc, out


# ------------------------------------------------------------- detect --json

def test_detect_service_only_fetches_requested_provider(monkeypatch, capsys):
    calls = []
    original = providers.REGISTRY
    monkeypatch.setattr(providers, "REGISTRY", {
        "muse": original["muse"], "claude": original["claude"],
    })
    monkeypatch.setattr(providers, "_detection", lambda provider: calls.append(provider.id) or providers.Detection(False, None, "test"))
    monkeypatch.setattr(cli.detect_cache, "write_cache", lambda *args: calls.append("cache"))
    rc, out = _run(monkeypatch, capsys, ["detect", "--json", "--service", "muse"])
    assert rc == 0
    assert [entry["provider"] for entry in json.loads(out)] == ["muse"]
    assert calls == ["muse"]

def test_detect_json_output(monkeypatch, capsys):
    win = Window("codex", "weekly", "週間", 3.0, NOW + timedelta(days=7), timedelta(days=7))

    def detect_all(now=None):
        assert now is not None
        return [
            {"provider": "claude", "name": "Claude", "detected": True, "source": "s",
             "needs_key": False, "plan": "Max",
             "windows": [{"key": "5h", "label": "5時間"}, {"key": "weekly", "label": "週間"}],
             "error": None},
            {"provider": "glm", "name": "GLM (Z.ai)", "detected": False, "source": None,
             "needs_key": True, "plan": None, "windows": [], "error": "API キーが未設定"},
        ]

    monkeypatch.setattr(providers, "detect_all", detect_all)
    rc, out = _run(monkeypatch, capsys, ["detect", "--json"])
    assert rc == 0
    data = json.loads(out)
    assert data[0]["provider"] == "claude" and data[0]["detected"] is True
    assert data[1] == {"provider": "glm", "name": "GLM (Z.ai)", "detected": False,
                       "source": None, "needs_key": True, "plan": None,
                       "windows": [], "error": "API キーが未設定"}


def test_detect_without_json_is_human_readable(monkeypatch, capsys):
    monkeypatch.setattr(providers, "detect_all", lambda now=None: [
        {"provider": "glm", "name": "GLM (Z.ai)", "detected": False, "source": None,
         "needs_key": True, "plan": None, "windows": [], "error": "API キーが未設定"},
    ])
    rc, out = _run(monkeypatch, capsys, ["detect"])
    assert rc == 0
    assert "GLM (Z.ai)" in out and "API キーが未設定" in out
    assert not out.lstrip().startswith("[")


# ------------------------------------------------------------ config --json

def test_config_json_matches_toml_shape(monkeypatch, capsys, tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[display]\npaused = true\ngauge = "used"\nwindows = ["claude:weekly"]\nbrightness = 70\n'
        '[providers.glm]\nenabled = false\nwindows = ["5h"]\n',
        encoding="utf-8",
    )
    rc, out = _run(monkeypatch, capsys, ["--config", str(cfg_path), "config", "--json"])
    assert rc == 0
    data = json.loads(out)
    assert data["display"] == {"paused": True, "sleep_with_mac": True,
                               "gauge": "used", "percent_colors": True,
                               "separator": "", "language": "auto",
                               "week_start": "sunday",
                               "windows": ["claude:weekly"], "brightness": 70}
    assert "night" not in data["display"]
    assert data["providers"]["glm"] == {"enabled": False, "windows": ["5h"]}
    assert data["providers"]["codex"] == {"enabled": True, "windows": [],
                                          "token_refresh": "cli"}  # W3: token_refresh 対応サービス


def test_config_json_error_is_json_with_nonzero_exit(monkeypatch, capsys, tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[poll]\ninterval = 5\n", encoding="utf-8")
    rc, out = _run(monkeypatch, capsys, ["--config", str(cfg_path), "config", "--json"])
    assert rc != 0
    assert "poll.interval" in json.loads(out)["error"]


# ------------------------------------------------------- config --set-json

FULL_CONFIG = {
    "display": {"paused": True, "gauge": "used", "windows": ["claude:weekly"],
                "brightness": 55,
                "night": {"start": "22:00", "end": "08:00", "brightness": 10}},
    "poll": {"interval": 300, "redraw": 30},
    "pacing": {"tight": 90, "on_track": 60},
    "providers": {"claude": {"enabled": False, "windows": ["weekly"]},
                  "codex": {"enabled": True, "windows": []},
                  "glm": {"enabled": True, "windows": ["5h", "weekly"]}},
}


def test_config_set_json_saves_and_echoes(monkeypatch, capsys, tmp_path):
    target = tmp_path / "out" / "config.toml"
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(target), "config", "--set-json"],
                   stdin=json.dumps(FULL_CONFIG, ensure_ascii=False))
    assert rc == 0
    echoed = json.loads(out)
    assert echoed["display"]["paused"] is True
    assert echoed["providers"]["glm"]["windows"] == ["5h", "weekly"]

    cfg = load_config(target)  # 保存された TOML はそのまま読み戻せる
    assert cfg.display.paused is True and cfg.display.gauge == "used"
    assert cfg.display.brightness == 55
    assert cfg.providers.windows == {"claude": ["weekly"], "glm": ["5h", "weekly"]}
    assert cfg.poll.interval == 300 and cfg.poll.redraw == 30
    # エコー (検証済み dict) は実際に保存して読み戻した内容と一致する
    assert echoed == config_to_dict(cfg)
    # 一時ファイル (.{name}.{random}.tmp) を残さない
    assert not list(target.parent.glob("." + target.name + ".*.tmp"))


def test_config_set_json_invalid_value(monkeypatch, capsys, tmp_path):
    target = tmp_path / "config.toml"
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(target), "config", "--set-json"],
                   stdin='{"display": {"gauge": "weird"}}')
    assert rc != 0
    assert json.loads(out)["error"]
    assert not target.exists()  # 失敗時は保存しない


def test_config_set_json_broken_json(monkeypatch, capsys, tmp_path):
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "c.toml"), "config", "--set-json"],
                   stdin='{"display": ')
    assert rc != 0
    assert json.loads(out)["error"]


def test_config_set_json_not_an_object(monkeypatch, capsys, tmp_path):
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(tmp_path / "c.toml"), "config", "--set-json"],
                   stdin="[1, 2]")
    assert rc != 0
    assert json.loads(out)["error"]


# ------------------------------------------- once: render への layout / colors

def _patch_fetch(monkeypatch):
    """providers.fetch_all をモックし、claude / codex / glm の利用枠を返す。
    claude と codex は複数の窓があり、subs 省略パネルの自動サブを確かめられる。"""
    wins = [
        Window("claude", "weekly", "週間", 30.0, NOW + timedelta(days=5), timedelta(days=7)),
        Window("claude", "5h", "5時間", 10.0, NOW + timedelta(hours=4), timedelta(hours=5)),
        Window("codex", "weekly", "週間", 20.0, NOW + timedelta(days=6), timedelta(days=7)),
        Window("codex", "5h", "5時間", 50.0, NOW + timedelta(hours=3), timedelta(hours=5)),
        Window("glm", "5h", "5時間", 40.0, NOW + timedelta(hours=4), timedelta(hours=5)),
    ]
    usages = [
        ProviderUsage("claude", "Claude Max", [wins[0], wins[1]], None, NOW),
        ProviderUsage("codex", "Codex", [wins[2], wins[3]], None, NOW),
        ProviderUsage("glm", "GLM", [wins[4]], None, NOW),
    ]
    monkeypatch.setattr(providers, "fetch_all", lambda now=None, enabled=None: list(usages))
    return usages


def _run_once(monkeypatch, tmp_path, config_text=""):
    """once を --no-screen で実行し、render に渡された引数を記録して返す。"""
    calls = {}

    def fake_render(cards, now, **kwargs):
        calls["cards"] = cards
        calls["kwargs"] = kwargs
        return Image.new("RGB", (1920, 462), (11, 13, 18))

    monkeypatch.setattr(cli, "render", fake_render)
    # 既定 config を読まない: 実環境の ~/.config/quota-canvas/config.toml に
    # layout.panels 等があっても影響されないよう、必ず tmp の設定ファイルを渡す。
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(config_text, encoding="utf-8")
    argv = ["--config", str(cfg_path), "--no-screen",
            "--history", str(tmp_path / "history.jsonl"), "once"]
    rc = cli.main(argv)
    return rc, calls


def test_once_passes_layout_and_colors_to_render(monkeypatch, tmp_path):
    _patch_fetch(monkeypatch)
    config_text = (
        '[[layout.panels]]\n'
        'main = "claude:weekly"\n'
        'subs = ["glm:5h"]\n'
        'size = "large"\n'
        '[[layout.panels]]\n'
        'main = "claude:5h"\n'
        'size = "small"\n'
        '[[layout.panels]]\n'
        'main = "codex:weekly"\n'
        'size = "large"\n'
        '[providers.glm]\n'
        'color = "#123ABC"\n'
    )
    rc, calls = _run_once(monkeypatch, tmp_path, config_text)
    assert rc == 0
    kw = calls["kwargs"]
    # config の panels が render.PanelSpec に変換されて渡る。
    # subs を省略した codex パネルには同じサービスの別窓 (codex:5h) が
    # 自動サブとして付き、small パネルには付かない (自動配置と同じ規則)。
    assert kw["layout"] == [
        PanelSpec(main="claude:weekly", subs=["glm:5h"], size="large"),
        PanelSpec(main="claude:5h", subs=[], size="small"),
        PanelSpec(main="codex:weekly", subs=["codex:5h"], size="large"),
    ]
    # color 指定のある provider だけ渡る
    assert kw["colors"] == {"glm": "#123ABC"}
    assert kw["gauge"] == "remaining"


def test_once_without_layout_config_passes_none_and_empty_colors(monkeypatch, tmp_path):
    _patch_fetch(monkeypatch)
    rc, calls = _run_once(monkeypatch, tmp_path)  # 配置も色も未指定
    assert rc == 0
    kw = calls["kwargs"]
    assert kw["layout"] is None  # None = render 側の自動配置
    assert kw["colors"] == {}


def test_once_ignores_layout_when_render_lacks_panelspec(monkeypatch, tmp_path):
    # render 側がまだ PanelSpec を持たない場合: layout=None で自動配置の互換描画
    import quotacanvas.render as render_mod
    monkeypatch.delattr(render_mod, "PanelSpec")
    _patch_fetch(monkeypatch)
    config_text = '[[layout.panels]]\nmain = "claude:weekly"\n'
    rc, calls = _run_once(monkeypatch, tmp_path, config_text)
    assert rc == 0
    assert calls["kwargs"]["layout"] is None


# ------------------------------------------- _output: 送信失敗時の開き直し

class _FakeScreen:
    """turzx.Screen の置き換え: show の戻り値 (False か例外) を差し替えられる。"""

    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def show(self, img):
        self.calls.append(("show", img.size))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def brightness(self, value):
        self.calls.append(("brightness", value))
        return True


def test_output_reopens_and_resends_when_show_returns_false(monkeypatch):
    old, new = _FakeScreen(result=False), _FakeScreen()
    monkeypatch.setattr(cli, "_open_screen", lambda: new)
    img = Image.new("RGB", (8, 8))
    assert cli._output(img, old, None) is new     # 新しい screen を返す
    assert old.calls == [("show", (8, 8))]        # 旧画面には 1 回だけ送る
    assert new.calls == [("show", (8, 8))]        # 開き直した画面に送り直す


def test_output_reopens_when_show_raises(monkeypatch):
    old = _FakeScreen(result=RuntimeError("USB unplugged"))
    new = _FakeScreen()
    monkeypatch.setattr(cli, "_open_screen", lambda: new)
    assert cli._output(Image.new("RGB", (8, 8)), old, None) is new
    assert new.calls == [("show", (8, 8))]


def test_output_returns_none_when_reopen_fails(monkeypatch):
    old = _FakeScreen(result=False)
    monkeypatch.setattr(cli, "_open_screen", lambda: None)
    assert cli._output(Image.new("RGB", (8, 8)), old, None) is None
    assert old.calls == [("show", (8, 8))]        # 送り直しは開き直した先だけ


def test_output_keeps_screen_when_send_succeeds(monkeypatch):
    screen = _FakeScreen()

    def fail():
        raise AssertionError("送信に成功したのに画面を開き直した")

    monkeypatch.setattr(cli, "_open_screen", fail)
    img = Image.new("RGB", (8, 8))
    assert cli._output(img, screen, None) is screen  # 同じ screen を返す
    assert screen.calls == [("show", (8, 8))]        # 開き直さず 1 回だけ送る


# ---------------------------------------------------------------- set-key

def test_set_key_reads_stdin_and_stores(monkeypatch, capsys):
    stored = {}

    def fake_write(account, value):
        stored[account] = value

    monkeypatch.setattr(keychain, "write", fake_write)
    rc, out = _run(monkeypatch, capsys, ["set-key", "glm"], stdin="  zai-secret-1  \n")
    assert rc == 0
    assert stored == {"glm": "zai-secret-1"}  # 前後の空白は除かれる
    assert "zai-secret-1" not in out  # 値が出力に現れない


def test_set_key_json_output(monkeypatch, capsys):
    monkeypatch.setattr(keychain, "write", lambda account, value: None)
    rc, out = _run(monkeypatch, capsys, ["set-key", "glm", "--json"], stdin="k\n")
    assert rc == 0
    assert json.loads(out) == {"provider": "glm", "stored": True}


def test_set_key_delete(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(keychain, "delete", lambda account: calls.append(account) or True)
    rc, out = _run(monkeypatch, capsys, ["set-key", "glm", "--delete", "--json"])
    assert rc == 0
    assert calls == ["glm"]
    assert json.loads(out) == {"provider": "glm", "deleted": True}


def test_set_key_unknown_provider(monkeypatch, capsys):
    rc, out = _run(monkeypatch, capsys, ["set-key", "nope"], stdin="k\n")
    assert rc != 0
    assert json.loads(out)["error"]


def test_set_key_rejects_services_without_key(monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("キー不要のサービスに書いてはいけない")

    monkeypatch.setattr(keychain, "write", boom)
    rc, out = _run(monkeypatch, capsys, ["set-key", "claude"], stdin="k\n")
    assert rc != 0
    assert json.loads(out)["error"]


def test_set_key_empty_input(monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("空のキーを保存してはいけない")

    monkeypatch.setattr(keychain, "write", boom)
    rc, out = _run(monkeypatch, capsys, ["set-key", "glm"], stdin="\n")
    assert rc != 0
    assert json.loads(out)["error"]


def test_set_key_keychain_error_becomes_json_error(monkeypatch, capsys):
    from quotacanvas.keychain import KeychainError

    def failing(account, value):
        raise KeychainError("キーチェーンに保存できませんでした")

    monkeypatch.setattr(keychain, "write", failing)
    rc, out = _run(monkeypatch, capsys, ["set-key", "glm"], stdin="k\n")
    assert rc != 0
    assert json.loads(out)["error"] == "キーチェーンに保存できませんでした"

def test_render_layout_fills_omitted_subs_from_same_service():
    from datetime import timedelta
    from quotacanvas.cli import _render_layout
    from quotacanvas.config import Config, Panel
    from quotacanvas.models import Pace, PaceStatus, ProviderUsage, Window

    def card(provider, key):
        w = Window(provider, key, key, 10.0, None, timedelta(days=7))
        p = Pace(w, PaceStatus.UNKNOWN, 0.0, 0.0, None, None, None, None, None)
        return ProviderUsage(provider, provider, [w]), p

    cards = [card("claude", "weekly"), card("claude", "weekly_fable"), card("claude", "5h"),
             card("codex", "weekly")]
    cfg = Config()
    cfg.layout.panels = [
        Panel(main="claude:weekly"),                        # subs omitted -> automatic
        Panel(main="claude:5h", size="small"),              # used as a main elsewhere
        Panel(main="codex:weekly", subs=[], size="small"),  # explicitly none
    ]
    specs = _render_layout(cfg, cards)
    assert specs[0].subs == ["claude:weekly_fable"]  # 5h is its own panel, so not repeated
    assert specs[2].subs == []


def test_render_layout_passes_through_empty_small_slot():
    """main = "" の small パネル (空き枠) はそのまま PanelSpec になり、
    status.json でも列構成を復元できる。"""
    from quotacanvas.cli import _render_layout
    from quotacanvas.config import Config, Panel

    cfg = Config()
    cfg.layout.panels = [
        Panel(main="", size="small"),               # 上段空き
        Panel(main="codex:weekly", size="small"),   # 下段
        Panel(main="", size="small"),               # 末尾の空き列
    ]
    specs = _render_layout(cfg, [])
    assert [(sp.main, sp.subs, sp.size) for sp in specs] == [
        ("", [], "small"),
        ("codex:weekly", [], "small"),
        ("", [], "small"),
    ]


def test_render_layout_auto_subs_shared_capped_and_small_empty():
    """subs 省略の自動サブは自動配置と同じ規則: 大パネル間で重複せず最大 3 件、
    small パネルには付かず、明示 subs の窓は自動側には出ない。"""
    from quotacanvas.cli import _render_layout
    from quotacanvas.config import Config, Panel
    from quotacanvas.models import Pace, PaceStatus

    def card(provider, key):
        w = Window(provider, key, key, 10.0, None, timedelta(days=7))
        p = Pace(w, PaceStatus.UNKNOWN, 0.0, 0.0, None, None, None, None, None)
        return ProviderUsage(provider, provider, [w]), p

    cards = [card("claude", k) for k in
             ("weekly", "weekly_fable", "5h", "7h", "2h", "3h", "4h", "1h", "opus")]
    cards.append(card("codex", "weekly"))
    cfg = Config()
    cfg.layout.panels = [
        Panel(main="claude:weekly", subs=["claude:opus"]),  # 明示 subs (自動側からは外れる)
        Panel(main="claude:weekly_fable"),                  # 大パネル, subs 省略
        Panel(main="claude:1h", size="small"),              # small, subs 省略
        Panel(main="claude:4h"),                            # 大パネル, subs 省略
        Panel(main="codex:weekly"),                         # 同サービスの別窓なし
    ]
    specs = _render_layout(cfg, cards)
    assert specs[0].subs == ["claude:opus"]
    # main も明示 subs も除いた未使用 claude 窓は 4 件 (5h, 7h, 2h, 3h)
    # あるが 3 件で切る。opus は別パネルの明示 subs なので出ない。
    assert specs[1].subs == ["claude:5h", "claude:7h", "claude:2h"]
    assert specs[2].subs == []                       # small パネルは自動サブなし
    assert specs[3].subs == ["claude:3h"]            # 先行パネルと重複しない
    assert specs[4].subs == []                       # 同じサービスの別窓が無い


def test_render_layout_explicit_subs_are_capped_at_three():
    """明示 subs も status.json を描画側にそろえるため 3 件で切る。"""
    from quotacanvas.cli import _render_layout
    from quotacanvas.config import Config, Panel
    from quotacanvas.models import Pace, PaceStatus

    def card(provider, key):
        w = Window(provider, key, key, 10.0, None, timedelta(days=7))
        p = Pace(w, PaceStatus.UNKNOWN, 0.0, 0.0, None, None, None, None, None)
        return ProviderUsage(provider, provider, [w]), p

    cards = [card("claude", k) for k in ("weekly", "5h", "7h", "2h", "1h")]
    cfg = Config()
    cfg.layout.panels = [Panel(main="claude:weekly",
                               subs=["claude:5h", "claude:7h", "claude:2h", "claude:1h"])]
    specs = _render_layout(cfg, cards)
    assert specs[0].subs == ["claude:5h", "claude:7h", "claude:2h"]


def test_config_set_json_accepts_sleep_with_mac(monkeypatch, capsys, tmp_path):
    target = tmp_path / "config.toml"
    payload = {"display": {"paused": False, "sleep_with_mac": False}}
    rc, out = _run(monkeypatch, capsys,
                   ["--config", str(target), "config", "--set-json"],
                   stdin=json.dumps(payload))
    assert rc == 0
    assert json.loads(out)["display"]["sleep_with_mac"] is False
    cfg = load_config(target)  # 保存された TOML はそのまま読み戻せる
    assert cfg.display.sleep_with_mac is False and cfg.display.paused is False


# ------------------------------------------- display.language: en 設定で英語になる

def test_english_config_gives_english_cli_message(monkeypatch, capsys, tmp_path):
    """display.language = "en" の設定で、CLI がユーザーに見せる文言が英語になる。"""
    from quotacanvas import i18n

    captured = {}
    monkeypatch.setattr(cli, "render_error",
                        lambda msg, now, scale=1.0: captured.setdefault("msg", msg)
                        or Image.new("RGB", (1920, 462)))
    monkeypatch.setattr(providers, "fetch_all", lambda now=None, enabled=None: [])
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[display]\nlanguage = "en"\n', encoding="utf-8")
    rc = cli.main(["--config", str(cfg_path), "--no-screen",
                   "--history", str(tmp_path / "history.jsonl"), "once"])
    assert rc == 1  # 取得できずエラーパネル
    assert captured["msg"] == "Could not fetch usage"
    assert captured["msg"] != "利用枠を取得できませんでした"
    assert i18n.current_language() == "en"


# ------------------------------------------- build_cards: 前回の期間 (F3)

def test_build_cards_fills_previous_used(tmp_path):
    from quotacanvas.history import History

    history = History(tmp_path / "history.jsonl")
    r1 = NOW + timedelta(days=7)
    r2 = r1 + timedelta(days=7)
    history.record([Window("claude", "weekly", "週間", 64.0, r1, timedelta(days=7))],
                   now=NOW - timedelta(days=7))
    history.record([Window("claude", "weekly", "週間", 2.0, r2, timedelta(days=7))], now=NOW)
    usage = ProviderUsage("claude", "Claude Max",
                          [Window("claude", "weekly", "週間", 2.0, r2, timedelta(days=7))],
                          None, NOW)
    cards = cli.build_cards([usage], history, NOW)
    assert cards[0][1].previous_used == 64.0


def test_build_cards_leaves_previous_used_none_without_periods(tmp_path):
    from quotacanvas.history import History

    history = History(tmp_path / "history.jsonl")
    usage = ProviderUsage("claude", "Claude Max",
                          [Window("claude", "weekly", "週間", 2.0,
                                  NOW + timedelta(days=7), timedelta(days=7))],
                          None, NOW)
    cards = cli.build_cards([usage], history, NOW)
    assert cards[0][1].previous_used is None


# ------------------------------------------- once: 推奨行 (F1) を render へ

def _run_once_capture(monkeypatch, tmp_path, config_text="", fetch=None):
    """once を実行し、render に渡された引数 (recommendation 込み) を記録して返す。"""
    calls = {}

    def fake_render(cards, now, recommendation=None, **kwargs):
        calls["cards"] = cards
        calls["kwargs"] = kwargs
        calls["recommendation"] = recommendation
        return Image.new("RGB", (1920, 462), (11, 13, 18))

    monkeypatch.setattr(cli, "render", fake_render)
    if fetch is not None:
        monkeypatch.setattr(providers, "fetch_all", fetch)
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(config_text, encoding="utf-8")
    argv = ["--config", str(cfg_path), "--no-screen",
            "--history", str(tmp_path / "history.jsonl"), "once"]
    return cli.main(argv), calls


def test_once_passes_recommendation_text_to_render(monkeypatch, tmp_path):
    # claude だけが使える (codex 週間は OVER): 推奨は claude、代表窓 = 週間。
    # 窓の resets_at は実時刻から作る (リセット待ち判定は実時刻との比較のため)
    base = datetime.now(timezone.utc)

    def usable(now=None, enabled=None):
        return [ProviderUsage("claude", "Claude Max", [
                    Window("claude", "weekly", "週間", 10.0,
                           base + timedelta(days=6), timedelta(days=7)),
                    Window("claude", "5h", "5時間", 10.0,
                           base + timedelta(hours=4), timedelta(hours=5))], None, now),
                ProviderUsage("codex", "Codex", [
                    Window("codex", "weekly", "週間", 80.0,
                           base + timedelta(days=4), timedelta(days=7))], None, now)]

    rc, calls = _run_once_capture(monkeypatch, tmp_path,
                                  '[display]\nlanguage = "ja"\n', fetch=usable)
    assert rc == 0
    assert calls["kwargs"]["gauge"] == "remaining"  # 従来の引数はそのまま
    rec = calls["recommendation"]
    assert isinstance(rec, str)
    assert rec.startswith("Claude Max を使う · 週間の残り 90% · リセットまで ")
    assert [c[1].window.id for c in calls["cards"]][:1] == ["claude:weekly"]


def test_once_no_render_call_when_no_usage(monkeypatch, tmp_path):
    rc, calls = _run_once_capture(
        monkeypatch, tmp_path, '[display]\nlanguage = "ja"\n',
        fetch=lambda now=None, enabled=None: [])
    assert rc == 1  # カード無し -> エラーパネル (render は呼ばれない)
    assert calls == {}


def test_once_recommendation_none_when_all_unusable(monkeypatch, tmp_path):
    base = datetime.now(timezone.utc)

    def low_only(now=None, enabled=None):
        win = Window("glm", "5h", "5時間", 96.0,
                     base + timedelta(hours=5), timedelta(hours=5))
        return [ProviderUsage("glm", "GLM", [win], None, now)]

    rc, calls = _run_once_capture(monkeypatch, tmp_path,
                                  '[display]\nlanguage = "ja"\n', fetch=low_only)
    assert rc == 0
    assert calls["recommendation"] is None  # 残り 4% (< 5%) で使えないので推奨なし


def test_once_burn_worker_makes_over_provider_recommendable(monkeypatch, tmp_path):
    base = datetime.now(timezone.utc)
    burn_path = tmp_path / "routing-burn.json"
    burn_path.write_text(json.dumps({"main": (base + timedelta(hours=2)).isoformat()}),
                         encoding="utf-8")
    monkeypatch.setattr(cli.gate, "BURN_PATH", burn_path)

    def over_only(now=None, enabled=None):
        win = Window("claude", "weekly", "週間", 80.0,
                     base + timedelta(days=4), timedelta(days=7))
        return [ProviderUsage("claude", "Claude Max", [win], None, now)]

    config_text = (
        '[display]\nlanguage = "ja"\n'
        '[routing]\nenabled = true\n'
        '[routing.workers]\nmain = ["claude:weekly"]\n'
    )
    rc, calls = _run_once_capture(monkeypatch, tmp_path, config_text, fetch=over_only)
    assert rc == 0
    rec = calls["recommendation"]
    assert isinstance(rec, str)
    assert rec.startswith("Claude Max を使う · 週間の残り 20% · リセットまで ")
    assert rec.endswith("使い切りモード")


def test_burn_providers_uses_supplied_now_for_expiry(tmp_path):
    """過去の now では有効でも実時刻では期限切れの burn は、渡した now 基準で判定する。"""
    past = datetime.now(timezone.utc) - timedelta(days=1)
    burn = {"main": past + timedelta(hours=1)}
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[routing]\nenabled = true\n'
        '[routing.workers]\nmain = ["claude:weekly"]\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_path)
    assert cli._burn_providers(cfg, past, burn=burn) == frozenset({"claude"})


def test_write_app_files_uses_given_burn_snapshot(monkeypatch, tmp_path):
    """burn を渡したときは load_burn を再読込せず、そのスナップショットを使う。"""
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[routing]\nenabled = true\n', encoding="utf-8")
    burn = {"main": NOW + timedelta(hours=1)}
    seen = {}

    def forbidden_load_burn(*args, **kwargs):
        raise AssertionError("load_burn should not be called")

    def fake_build_status(*args, **kwargs):
        seen["burn"] = kwargs.get("burn")
        return {"ok": True}

    monkeypatch.setattr(cli.gate, "load_burn", forbidden_load_burn)
    monkeypatch.setattr(cli.gate, "OFF_PATH", tmp_path / "off.json")
    monkeypatch.setattr(cli, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(cli, "build_status", fake_build_status)
    monkeypatch.setattr(cli, "write_status", lambda payload: None)
    cli._write_app_files(load_config(cfg_path), [], [], NOW, None, burn=burn)
    assert seen["burn"] is burn


def test_write_app_files_loads_burn_when_not_supplied(monkeypatch, tmp_path):
    """従来どおり burn 省略時は load_burn で読む (後方互換)。"""
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[routing]\nenabled = true\n', encoding="utf-8")
    burn = {"main": NOW + timedelta(hours=1)}
    calls = []
    seen = {}

    def fake_load_burn(path, now=None):
        calls.append((path, now))
        return burn

    def fake_build_status(*args, **kwargs):
        seen["burn"] = kwargs.get("burn")
        return {"ok": True}

    monkeypatch.setattr(cli.gate, "load_burn", fake_load_burn)
    monkeypatch.setattr(cli.gate, "OFF_PATH", tmp_path / "off.json")
    monkeypatch.setattr(cli, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(cli, "build_status", fake_build_status)
    monkeypatch.setattr(cli, "write_status", lambda payload: None)
    cli._write_app_files(load_config(cfg_path), [], [], NOW, None)
    assert len(calls) == 1
    assert seen["burn"] is burn


def test_run_loop_shares_one_burn_snapshot(monkeypatch, tmp_path):
    """run ループでは 1 回読んだ burn を recommend 側と status 保存側へ同じものとして渡す。"""
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        '[display]\nsleep_with_mac = false\n'
        '[service_status]\nenabled = false\n'
        '[routing]\nenabled = true\n'
        '[routing.workers]\nmain = ["claude:weekly"]\n',
        encoding="utf-8",
    )
    burn = {"main": NOW + timedelta(hours=1)}
    load_calls = []
    helper_burns = []
    write_burns = []
    write_modes = []

    def fake_load_burn(path, now=None):
        load_calls.append((path, now))
        return burn

    def fake_burn_providers(cfg, now, burn=None, available=None):
        helper_burns.append(burn)
        return frozenset()

    def fake_write_app_files(*args, **kwargs):
        write_burns.append(kwargs.get("burn"))
        write_modes.append(kwargs.get("recommendation_mode"))

    class StopLoop(Exception):
        pass

    def stop_loop(*args, **kwargs):
        raise StopLoop

    monkeypatch.setattr(cli.gate, "load_burn", fake_load_burn)
    monkeypatch.setattr(cli, "_burn_providers", fake_burn_providers)
    monkeypatch.setattr(cli, "_write_app_files", fake_write_app_files)
    monkeypatch.setattr(cli, "_monitor_providers", lambda cfg, available=None, off=None: frozenset())
    monkeypatch.setattr(cli, "recommend", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli.Poller, "fetch", lambda self, now: [])
    monkeypatch.setattr(cli, "_update_detect_cache", lambda usages, now: None)
    monkeypatch.setattr(cli, "_render_frame", lambda *args, **kwargs: Image.new("RGB", (8, 8)))
    monkeypatch.setattr(cli, "_output", lambda img, screen, out: screen)
    monkeypatch.setattr(cli.app_watchdog, "check", lambda: None)
    monkeypatch.setattr(cli.macpower, "start_watch", lambda *args: None)
    monkeypatch.setattr(cli, "wait_for_wakeup", stop_loop)

    try:
        cli.main(["--config", str(cfg_path), "--no-screen",
                  "--history", str(tmp_path / "history.jsonl"), "run"])
    except StopLoop:
        pass
    else:
        raise AssertionError("run loop did not reach wait_for_wakeup")

    assert len(load_calls) == 1
    assert helper_burns and helper_burns[0] is burn
    assert write_burns and write_burns[0] is burn
    assert write_modes[0]["burn"] == ["main"]


def test_set_json_invalid_serialization_preserves_existing(monkeypatch, capsys, tmp_path):
    from quotacanvas import config
    target = tmp_path / "config.toml"
    target.write_text('[display]\nbrightness = 44\n', encoding="utf-8")
    before = target.read_bytes()
    monkeypatch.setattr(config, "format_toml", lambda cfg: '[routing.workers]\nglm.fast = ["glm:5h"]\n')
    rc, out = _run(monkeypatch, capsys, ["--config", str(target), "config", "--set-json"], stdin="{}")
    assert rc != 0 and json.loads(out)["error"]
    assert target.read_bytes() == before
    assert not target.with_name("config.toml.tmp").exists()


def test_pick_fresh_status_without_recommendation_does_not_fetch(monkeypatch, capsys, tmp_path):
    status_path = tmp_path / "status.json"
    status_path.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(),
                                       "recommendation_mode": {"enabled": False, "workers": {}, "off": [], "burn": []}}))
    monkeypatch.setattr(cli, "STATUS_PATH", status_path)
    def fail_fetch(*args, **kwargs):
        raise AssertionError("fresh status should not fetch")
    monkeypatch.setattr(cli.Poller, "fetch", fail_fetch)
    rc, out = _run(monkeypatch, capsys, ["--config", str(tmp_path / "config.toml"), "pick", "--json"])
    assert rc == 0 and json.loads(out) == {"recommendation": None}


def test_set_json_roundtrips_quoted_values(monkeypatch, capsys, tmp_path):
    target = tmp_path / "config.toml"
    data = {"routing": {"workers": {"glm.fast": ["glm:5h"]}},
            "layout": {"panels": [{"main": 'glm:"quoted"', "size": "large"}]}}
    rc, out = _run(monkeypatch, capsys, ["--config", str(target), "config", "--set-json"], stdin=json.dumps(data))
    assert rc == 0 and json.loads(out)["routing"]["workers"] == data["routing"]["workers"]
    cfg = load_config(target)
    assert cfg.routing.workers == data["routing"]["workers"]
    assert cfg.layout.panels[0].main == 'glm:"quoted"'


# ----------------------------------------------------------- muse-ingest

def _usage_path(monkeypatch, tmp_path):
    from quotacanvas.providers import muse
    path = tmp_path / "muse-usage.json"
    monkeypatch.setattr(muse, "_usage_file", lambda: path)
    return path


_MUSE_RSC = ('0:{"a":"$@1"}\n1:' + json.dumps({
    "success": True,
    "subscription": {
        "tier": {"name": "ダミープラン"},
        "usage": {"state": "METERED", "percentUsed": 42,
                  "resetsAt": 1830000000},
        "topupBalance": 300, "topupTotal": 1000,
    }}))


def test_muse_ingest_200_writes_file(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    rc, out = _run(monkeypatch, capsys,
                   ["muse-ingest", "--status", "200"], stdin=_MUSE_RSC)
    assert rc == 0
    assert json.loads(out)["result"] == "parsed"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["result"]["used_percent"] == 42.0


def test_muse_ingest_401_is_logged_out(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    rc, out = _run(monkeypatch, capsys,
                   ["muse-ingest", "--status", "401"], stdin="{}")
    assert rc == 0
    assert json.loads(out)["result"] == "logged_out"
    assert json.loads(path.read_text())["result"] == "logged_out"


def test_muse_ingest_403_is_error_not_logged_out(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    rc, out = _run(monkeypatch, capsys,
                   ["muse-ingest", "--status", "403"], stdin="{}")
    assert rc == 0
    assert json.loads(out)["result"] == "error"
    data = json.loads(path.read_text())
    assert data["result"] == "error"
    assert data["detail"] == "HTTP 403"


def test_muse_ingest_failure_records_stage(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    rc, out = _run(monkeypatch, capsys,
                   ["muse-ingest", "--failure", "page_load"])
    assert rc == 0
    result = json.loads(out)
    assert result["ok"] is True
    assert result["result"] == "failure"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["result"] == "failure"
    assert data["stage"] == "page_load"
    assert "status" not in data


@pytest.mark.parametrize("argv", [
    ["muse-ingest", "--clear", "--failure", "page_load"],
    ["muse-ingest", "--status", "200", "--failure", "page_load"],
    ["muse-ingest", "--clear", "--status", "401"],
])
def test_muse_ingest_rejects_conflicting_flags(
        monkeypatch, capsys, tmp_path, argv):
    path = _usage_path(monkeypatch, tmp_path)
    with pytest.raises(SystemExit) as excinfo:
        cli.main(list(argv))
    assert excinfo.value.code != 0
    assert not path.exists()


def test_muse_ingest_rejects_bad_failure_without_echoing_value(
        monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    secret = "secret-stage-value-xyz"
    rc = cli.main(["muse-ingest", "--failure", secret])
    captured = capsys.readouterr()
    assert rc != 0
    assert secret not in captured.out
    assert secret not in captured.err
    assert not path.exists()


def test_muse_ingest_too_large(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    big = "x" * (1024 * 1024 + 1)
    rc, out = _run(monkeypatch, capsys,
                   ["muse-ingest", "--status", "200"], stdin=big)
    assert rc != 0
    assert json.loads(out)["error"]
    assert not path.exists()


def test_muse_ingest_clear(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    path.write_text("{}", encoding="utf-8")
    rc, out = _run(monkeypatch, capsys, ["muse-ingest", "--clear"])
    assert rc == 0
    assert not path.exists()


def test_muse_ingest_requires_status_or_clear(monkeypatch, capsys, tmp_path):
    rc, out = _run(monkeypatch, capsys, ["muse-ingest"], stdin="x")
    assert rc != 0
    assert json.loads(out)["error"]


# ---------------------------------------------------------- muse-action-id

def test_muse_action_id_prints_cached_id(monkeypatch, capsys, tmp_path):
    from quotacanvas.providers import muse
    cache = tmp_path / "muse-action.json"
    cache.write_text(json.dumps({"action_id": "f" * 40}), encoding="utf-8")
    monkeypatch.setattr(muse, "_action_cache_file", lambda: cache)
    rc, out = _run(monkeypatch, capsys, ["muse-action-id"])
    assert rc == 0
    assert out.strip() == "f" * 40


def test_muse_action_id_failure_is_error_json(monkeypatch, capsys, tmp_path):
    from quotacanvas.providers import muse
    monkeypatch.setattr(muse, "_action_cache_file",
                        lambda: tmp_path / "muse-action.json")

    def boom(*a, **k):
        raise ValueError("muse action id not found")

    monkeypatch.setattr(muse, "_resolve_and_cache", boom)
    rc, out = _run(monkeypatch, capsys, ["muse-action-id"])
    assert rc != 0
    assert json.loads(out)["error"]


def test_muse_action_id_chunks_stdin(monkeypatch, capsys, tmp_path):
    from quotacanvas.providers import muse
    monkeypatch.setattr(muse, "_action_cache_file",
                        lambda: tmp_path / "muse-action.json")
    seen = {}

    def fake_action_id(refresh=False, chunks=None):
        seen["chunks"] = chunks
        return "e" * 40

    monkeypatch.setattr(muse, "action_id", fake_action_id)
    rc, out = _run(monkeypatch, capsys,
                   ["muse-action-id", "--chunks-stdin"],
                   stdin="/_next/static/chunks/app.js\n")
    assert rc == 0
    assert out.strip() == "e" * 40
    assert seen["chunks"] == ["/_next/static/chunks/app.js"]


def test_muse_ingest_clear_delete_error(monkeypatch, capsys, tmp_path):
    path = _usage_path(monkeypatch, tmp_path)
    path.mkdir()  # unlink は IsADirectoryError
    rc, out = _run(monkeypatch, capsys, ["muse-ingest", "--clear"])
    assert rc != 0
    assert json.loads(out)["error"]


# ------------------------------------------- config テキスト出力 (窓 ID 一覧)

def test_config_text_lists_window_ids_per_provider(monkeypatch, capsys, tmp_path):
    """--json でない config は TOML のあと、fetch_all の結果から窓 ID 一覧を出す。"""
    captured = {}

    def fetch_all(now=None, enabled=None):
        captured["enabled"] = enabled
        return [
            ProviderUsage("claude", "Claude Max", [
                Window("claude", "weekly", "週間", 30.0,
                       NOW + timedelta(days=5), timedelta(days=7)),
                Window("claude", "5h", "5時間", 10.0,
                       NOW + timedelta(hours=4), timedelta(hours=5))], None, NOW),
            ProviderUsage("codex", "Codex", [], "boom", NOW),   # 取得失敗
            ProviderUsage("grok", "Grok", [], None, NOW),       # 窓ゼロ
            # 残りの provider は usages に無い -> not_fetched
        ]

    monkeypatch.setattr(providers, "fetch_all", fetch_all)
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[display]\nlanguage = "ja"\n[providers.glm]\nenabled = false\n',
                        encoding="utf-8")
    rc, out = _run(monkeypatch, capsys, ["--config", str(cfg_path), "config"])
    assert rc == 0
    assert "glm" not in captured["enabled"]              # disabled は取得しない
    assert out.index("[display]") < out.index("窓 ID")    # 先に設定 TOML、次に窓 ID 一覧
    assert "claude:weekly  claude:5h" in out             # 窓 ID は空白区切りで並ぶ
    assert "codex   取得エラー: boom" in out              # usage.error -> エラー行
    assert "grok    (利用枠なし)" in out                  # 窓ゼロ -> no_windows
    assert "glm     (providers.glm.enabled = false のため取得しません)" in out
    assert "(取得されませんでした)" in out                # enabled だが usages に無い provider


# ----------------------------------------------------------- config --init

def test_config_init_fails_when_example_missing(monkeypatch, capsys, tmp_path):
    """example が見つからないとき --init は rc=1 で stderr に出し、ファイルを作らない。"""
    target = tmp_path / "config.toml"
    monkeypatch.setenv("QUOTA_CANVAS_EXAMPLE_CONFIG", str(tmp_path / "missing.toml"))
    rc = cli.main(["--config", str(target), "config", "--init"])
    err = capsys.readouterr().err
    assert rc == 1
    assert "config.example.toml" in err
    assert not target.exists()


def test_config_init_finds_example_in_cwd(monkeypatch, tmp_path):
    """リポジトリ直下 (here.parents[2]) に example が無いときは実行ディレクトリから探す。"""
    cwd = tmp_path / "work"
    cwd.mkdir()
    example_text = "# from cwd\n[display]\n"
    (cwd / "config.example.toml").write_text(example_text, encoding="utf-8")
    monkeypatch.delenv("QUOTA_CANVAS_EXAMPLE_CONFIG", raising=False)
    # cli.py が tmp_path/pkg/a/b/ にあることにして parents[2] (= pkg/a) には
    # config.example.toml が無い状態を作る。
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "pkg" / "a" / "b" / "cli.py"))
    monkeypatch.chdir(cwd)
    target = tmp_path / "out" / "config.toml"
    rc = cli.main(["--config", str(target), "config", "--init"])
    assert rc == 0
    assert target.read_text(encoding="utf-8") == example_text


# ------------------------------- build_cards: 30 日枠が base の provider の短期窓

def _base_quota_usage(provider: str, used_30d: float):
    week = timedelta(days=7)
    month = timedelta(days=30)
    weekly = Window(provider, "weekly", "週間", 8.1,
                    NOW + week - timedelta(hours=4), week)
    monthly = Window(provider, "30d", "30日", used_30d,
                     NOW + timedelta(days=8, hours=19), month)
    return ProviderUsage(provider, "Command Code GOAT", [weekly, monthly], None, NOW)


def _card_of(cards, key):
    return next(p for _, p in cards if p is not None and p.window.key == key)


def test_build_cards_short_window_follows_spare_30d(tmp_path):
    """リセット直後の週間枠だけが速くても、30 日枠に余裕があればペース超過にしない。"""
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus

    usage = _base_quota_usage("commandcode", 61.9)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    weekly = _card_of(cards, "weekly")
    assert _card_of(cards, "30d").status is PaceStatus.SPARE
    assert weekly.status is PaceStatus.SPARE
    assert weekly.exhausts_at is None
    assert weekly.burst_exhausts_at is not None  # 「このペースだと〜に尽きる見込み」は残す
    # gate の材料 (status.json windows) は変えない
    raw = dict((p.window.key, p) for _, p in cli.all_window_paces(
        [usage], History(tmp_path / "history.jsonl"), NOW))
    assert raw["weekly"].status is PaceStatus.OVER


def test_run_shares_unadjusted_paces_between_cards_status_and_recommendation(tmp_path, monkeypatch):
    from quotacanvas.config import Sleep
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus

    usages = []
    short = timedelta(hours=5)
    for index in range(8):
        provider = "commandcode" if index < 2 else f"example-{index}"
        usage = _base_quota_usage(provider, 61.9)
        usage.windows.append(Window(provider, "5h", "5時間", 0.0, NOW + short, short))
        usages.append(usage)
    usages[1].windows[0].used_percent = 0.0  # 同じ ID で使用率だけが異なる窓
    history = History(tmp_path / "history.jsonl")
    monkeypatch.setattr(history.periods, "previous_used", lambda _window_id: 42.0)
    sleep = Sleep(skip=["commandcode"], advice="bedtime")
    expected = (cli.build_cards(usages, history, NOW, sleep=sleep),
                cli.all_window_paces(usages, history, NOW, sleep=sleep),
                cli.recommend(usages, history, NOW, sleep=sleep))

    calls = []
    compute = cli.compute_pace

    def count(window, *args, **kwargs):
        calls.append(id(window))
        return compute(window, *args, **kwargs)

    monkeypatch.setattr(cli, "compute_pace", count)
    monkeypatch.setattr("quotacanvas.recommend.compute_pace", count)
    pace_for = cli._window_pace_lookup(history, NOW, 10.0, 2.0, sleep)
    cards = cli.build_cards(usages, history, NOW, pace_for=pace_for)
    raw = cli.all_window_paces(usages, history, NOW, pace_for=pace_for)
    rec = cli.recommend(usages, history, NOW, pace_for=pace_for)

    assert sorted(calls) == sorted(id(w) for usage in usages for w in usage.windows)
    assert (cards, raw, rec) == expected
    assert _card_of(cards, "weekly").status is PaceStatus.SPARE
    assert raw[0][1].status is PaceStatus.OVER
    assert raw[0][1].previous_used == 42.0
    assert rec is not None
    assert [entry["usable"] for entry in rec.ranking if entry["provider"] == "commandcode"] == [True, False]


def test_build_cards_short_window_stays_over_when_30d_over(tmp_path):
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus

    usage = _base_quota_usage("opencode", 95.0)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    assert _card_of(cards, "30d").status is PaceStatus.OVER
    assert _card_of(cards, "weekly").status is PaceStatus.OVER


def test_build_cards_other_provider_weekly_over_unchanged(tmp_path):
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus

    week = timedelta(days=7)
    weekly = Window("claude", "weekly", "週間", 8.1, NOW + week - timedelta(hours=4), week)
    usage = ProviderUsage("claude", "Claude", [weekly], None, NOW)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    assert _card_of(cards, "weekly").status is PaceStatus.OVER
    assert _card_of(cards, "weekly").advice_basis is None


def test_build_cards_spare_weekly_advice_uses_30d_numbers(tmp_path):
    """週間枠が余裕ありでも、余る見込み・1日あたりは 30 日枠で計算する
    (週間の「約40%余る · 1日 約19%」ではなく 30 日枠の数字を出す)。"""
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus
    from quotacanvas.render import advice_text

    week = timedelta(days=7)
    weekly = Window("opencode", "weekly", "週間", 30.0, NOW + timedelta(days=3, hours=21), week)
    five = Window("opencode", "5h", "5時間", 10.0, NOW + timedelta(hours=2), timedelta(hours=5))
    monthly = Window("opencode", "30d", "30日", 17.0,
                     NOW + timedelta(days=24, hours=8), timedelta(days=30))
    usage = ProviderUsage("opencode", "OpenCode Go", [five, weekly, monthly], None, NOW)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    base = _card_of(cards, "30d")
    for key in ("weekly", "5h"):
        pace = _card_of(cards, key)
        assert pace.advice_basis is not None and pace.advice_basis.window.key == "30d"
        assert pace.status is base.status
        for compact in (False, True):
            assert advice_text(pace, compact, NOW) == \
                "30日枠: " + advice_text(base, compact, NOW)
    # 30 日枠の 1 日あたり (83% / 約 24 日 = 約 3.4%)
    assert advice_text(base, True, NOW).endswith("1日 約3%まで")


def test_build_cards_short_window_not_rebased_when_30d_exhausted(tmp_path):
    """30 日枠の使い切りは寄せない (短期窓の上限と区別できなくなるため)。"""
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus

    five = Window("opencode", "5h", "5時間", 10.0, NOW + timedelta(hours=2), timedelta(hours=5))
    monthly = Window("opencode", "30d", "30日", 100.0,
                     NOW + timedelta(days=20), timedelta(days=30))
    usage = ProviderUsage("opencode", "OpenCode Go", [five, monthly], None, NOW)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    assert _card_of(cards, "30d").status is PaceStatus.EXHAUSTED
    assert _card_of(cards, "5h").advice_basis is None
    assert _card_of(cards, "5h").status is not PaceStatus.EXHAUSTED


def test_build_cards_free_window_not_rebased(tmp_path):
    """判定専用の別枠 (opencode:free) は 30 日枠に寄せない。"""
    from quotacanvas.history import History

    free = Window("opencode", "free", "無料", 10.0, NOW + timedelta(hours=2), timedelta(hours=5))
    monthly = Window("opencode", "30d", "30日", 17.0,
                     NOW + timedelta(days=24), timedelta(days=30))
    usage = ProviderUsage("opencode", "OpenCode Go", [free, monthly], None, NOW)
    assert cli._monthly_base_window(usage, free) is None
    paces = dict((p.window.key, p) for _, p in cli.all_window_paces(
        [usage], History(tmp_path / "history.jsonl"), NOW))
    assert cli._rebase_short_pace(paces["free"], usage, lambda b: paces["30d"]) is paces["free"]


def test_build_cards_short_window_below_floor_stays_over(tmp_path):
    """残りが floor 未満 (gate が stop にする) の短期窓は 30 日枠に寄せない。"""
    from quotacanvas.history import History
    from quotacanvas.models import PaceStatus

    week = timedelta(days=7)
    weekly = Window("opencode", "weekly", "週間", 96.0, NOW + timedelta(days=2), week)
    monthly = Window("opencode", "30d", "30日", 61.9,
                     NOW + timedelta(days=8, hours=19), timedelta(days=30))
    usage = ProviderUsage("opencode", "OpenCode Go", [weekly, monthly], None, NOW)
    cards = cli.build_cards([usage], History(tmp_path / "history.jsonl"), NOW)
    assert _card_of(cards, "30d").status is PaceStatus.SPARE
    assert _card_of(cards, "weekly").status is PaceStatus.OVER


def test_once_glob_off_reaches_recommendation_and_display(monkeypatch, tmp_path):
    base = datetime.now(timezone.utc)
    off_path = tmp_path / 'off.json'
    off_path.write_text('["main"]', encoding='utf-8')
    monkeypatch.setattr(cli.gate, 'OFF_PATH', off_path)
    def fetch(now=None, enabled=None):
        return [ProviderUsage('codex', 'Codex', [
            Window('codex', 'weekly', 'weekly', 10.0,
                   base + timedelta(days=6), timedelta(days=7))], None, now)]
    rc, calls = _run_once_capture(monkeypatch, tmp_path,
        '[routing]\nenabled = true\n[routing.workers]\nmain = ["cod*"]\n', fetch=fetch)
    assert rc == 0
    assert calls['recommendation'] is None
    assert 'codex' in calls['kwargs']['monitor_only']


def test_config_loss_json_requires_acceptance(monkeypatch, capsys, tmp_path):
    target = tmp_path / "config.toml"
    original = '[display]\nbrightness = 42\nfuture_option = true # note\n'
    target.write_text(original, encoding="utf-8")
    args = ["--config", str(target), "config", "--set-json"]
    rc, out = _run(monkeypatch, capsys, args, stdin="{}")
    reply = json.loads(out)
    assert rc != 0 and reply["code"] == "config_loss"
    assert reply["lost"] == {"unknown_keys": ["display.future_option"], "comment_lines": 1}
    assert target.read_text(encoding="utf-8") == original
    rc, out = _run(monkeypatch, capsys, args + ["--accept-loss"], stdin="{}")
    assert rc == 0
    backup = Path(json.loads(out)["_backup_path"])
    assert backup.parent == target.parent and backup.name.startswith("config.toml.bak-")
    assert backup.read_text(encoding="utf-8") == original


def test_config_apply_json_loss_and_backup(monkeypatch, capsys, tmp_path):
    target = tmp_path / "config.toml"
    original = '[display]\nbrightness = 42\nfuture_option = true\n'
    target.write_text(original, encoding="utf-8")
    args = ["--config", str(target), "config", "--apply-json"]
    payload = json.dumps({"original": {"display": {"brightness": 42}},
                          "edited": {"display": {"brightness": 50}}})
    rc, out = _run(monkeypatch, capsys, args, stdin=payload)
    assert rc != 0 and json.loads(out)["code"] == "config_loss"
    assert target.read_text(encoding="utf-8") == original
    rc, out = _run(monkeypatch, capsys, args + ["--accept-loss"], stdin=payload)
    assert rc == 0 and json.loads(out)["display"]["brightness"] == 50
    backup = Path(json.loads(out)["_backup_path"])
    assert backup.parent == target.parent and backup.name.startswith("config.toml.bak-")
    assert backup.read_text(encoding="utf-8") == original


def test_config_loss_acceptance_is_bound_to_original_bytes(monkeypatch, capsys, tmp_path):
    target = tmp_path / 'config.toml'
    target.write_text('[display]\nfuture = 1\n')
    args = ['--config', str(target), 'config', '--set-json']
    rc, out = _run(monkeypatch, capsys, args, stdin='{}')
    first = json.loads(out)
    assert rc != 0 and len(first['source_hash']) == 64
    target.write_text('[display]\nfuture = 1\nother = 2\n')
    rc, out = _run(monkeypatch, capsys, args + ['--accept-loss=' + first['source_hash']], stdin='{}')
    second = json.loads(out)
    assert rc != 0 and second['code'] == 'config_loss'
    assert second['source_hash'] != first['source_hash']
    assert second['lost']['unknown_keys'] == ['display.future', 'display.other']
    rc, out = _run(monkeypatch, capsys, args + ['--accept-loss=' + second['source_hash']], stdin='{}')
    assert rc == 0
