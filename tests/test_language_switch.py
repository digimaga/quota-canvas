"""言語切り替えの一貫性のテスト。

- 取得時に焼き付いたエラー文 (ja の「認証情報なし」など) は、表示言語を
  切り替えたあとも no_credentials として扱う (translations の集合で比較)。
- detect / 設定エラー文は、設定を読む前に display.language に従う。
- ゲージ左の「枯渇」マークは en ("Exhausted") でも塗りの幅に収まる。
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from PIL import Image

from quotacanvas import cli, i18n, providers
from quotacanvas.config import load_config
from quotacanvas.history import History
from quotacanvas.i18n import translations
from quotacanvas.models import Pace, PaceStatus, ProviderUsage, Window
from quotacanvas.platform_support import appearance
from quotacanvas.render import _S, _draw_gauge

NOW = datetime(2026, 10, 24, 9, 0, 0, tzinfo=timezone.utc)


def _run(monkeypatch, capsys, argv, stdin=""):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    rc = cli.main(list(argv))
    return rc, capsys.readouterr().out


# ------------------------------------------- (a) 焼き付いたエラー文の比較

def test_no_credentials_fetched_in_ja_is_skipped_in_en(tmp_path):
    """ja で取得した「認証情報なし」も、en 表示ではエラーカードにならない。"""
    history = History(tmp_path / "history.jsonl")
    no_creds = ProviderUsage("glm", "GLM (Z.ai)", [], "認証情報なし", NOW)
    real_error = ProviderUsage("glm", "GLM (Z.ai)", [], "API キーが未設定", NOW)
    assert translations("providers.no_credentials") == {"認証情報なし", "No credentials"}
    i18n.set_language("en")
    assert cli.build_cards([no_creds], history, NOW) == []
    cards = cli.build_cards([real_error], history, NOW)
    assert len(cards) == 1 and cards[0][1] is None  # 本物のエラーはカードのまま
    i18n.set_language("ja")  # 逆方向も同じく
    assert cli.build_cards([
        ProviderUsage("glm", "GLM (Z.ai)", [], "No credentials", NOW)], history, NOW) == []


# ------------------------------------ (b) 設定ファイルの language を先に反映

def test_detect_uses_config_language(monkeypatch, capsys, tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[display]\nlanguage = "en"\n', encoding="utf-8")
    monkeypatch.setattr(providers, "detect_all", lambda now=None: [
        {"provider": "glm", "name": "GLM (Z.ai)", "detected": False, "source": None,
         "needs_key": True, "plan": None, "windows": [], "error": "API キーが未設定"},
    ])
    rc, out = _run(monkeypatch, capsys, ["--config", str(cfg), "detect"])
    assert rc == 0
    assert "unusable: API キーが未設定" in out  # cli.detect.unusable の en 文
    assert i18n.current_language() == "en"


def test_config_error_uses_config_language(monkeypatch, capsys, tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[display]\nlanguage = "en"\nbrightness = 200\n', encoding="utf-8")
    rc, out = _run(monkeypatch, capsys, ["--config", str(cfg), "config", "--json"])
    assert rc == 1
    assert "must be an integer" in out  # config.int_required の en 文


def test_early_language_falls_back_to_auto(monkeypatch, tmp_path):
    monkeypatch.setattr(i18n, "system_language", lambda: "ja")
    assert cli._early_language(["detect"]) == "auto"  # 設定ファイルが無い
    bad = tmp_path / "broken.toml"
    bad.write_text("[display\n", encoding="utf-8")
    assert cli._early_language(["--config", str(bad), "detect"]) == "auto"  # 壊れている
    unk = tmp_path / "unknown.toml"
    unk.write_text('[display]\nlanguage = "fr"\n', encoding="utf-8")
    assert cli._early_language(["--config=" + str(unk), "detect"]) == "auto"  # 不正な値


def _language_config(tmp_path, name, language):
    path = tmp_path / name
    path.write_text('[display]\nlanguage = "%s"\n' % language, encoding="utf-8")
    return path


def test_language_query_counts(monkeypatch, capsys, tmp_path):
    for language, expected, calls in [("auto", "en", 1), ("ja", "ja", 0), ("en", "en", 0)]:
        spy = Mock(return_value='(\n    "en-US",\n)')
        monkeypatch.setattr(appearance, "language_output", spy)
        cfg = _language_config(tmp_path, language + ".toml", language)
        rc, _ = _run(monkeypatch, capsys, ["--config", str(cfg), "config", "--json"])
        assert (rc, i18n.current_language(), spy.call_count) == (0, expected, calls)


def test_auto_failure_or_empty_falls_back_then_requeries(monkeypatch, capsys, tmp_path):
    cfg = _language_config(tmp_path, "auto.toml", "auto")
    for first in (OSError("missing"), "(\n    )\n"):
        seen = []
        def output(first=first):
            seen.append(i18n.current_language())
            if len(seen) > 1:
                return '(\n    "en-US",\n)'
            if isinstance(first, Exception):
                raise first
            return first
        spy = Mock(side_effect=output)
        monkeypatch.setattr(appearance, "language_output", spy)
        i18n.set_language("en")
        rc, _ = _run(monkeypatch, capsys, ["--config", str(cfg), "config", "--json"])
        assert (rc, seen, i18n.current_language(), spy.call_count) == (
            0, ["en", i18n.FALLBACK], "en", 2)


def test_early_and_formal_language_mismatch(monkeypatch, capsys, tmp_path):
    spy = Mock(return_value='(\n    "en-US",\n)')
    monkeypatch.setattr(appearance, "language_output", spy)
    for early, formal, expected in [("auto", "ja", "ja"), ("ja", "auto", "en")]:
        spy.reset_mock()
        paths = [_language_config(tmp_path, n + ".toml", l)
                 for n, l in (("early", early), ("formal", formal))]
        rc, _ = _run(monkeypatch, capsys, [
            "--config", str(paths[0]), "config", "--config", str(paths[1]), "--json"])
        assert (rc, i18n.current_language(), spy.call_count) == (0, expected, 1)


def test_next_main_and_refresh_config_re_resolve_auto(monkeypatch, capsys, tmp_path):
    path = _language_config(tmp_path, "auto.toml", "auto")
    spy = Mock(side_effect=['(\n    "en-US",\n)', '(\n    "ja-JP",\n)'])
    monkeypatch.setattr(appearance, "language_output", spy)
    for expected in ("en", "ja"):
        rc, _ = _run(monkeypatch, capsys, ["--config", str(path), "config", "--json"])
        assert (rc, i18n.current_language()) == (0, expected)
    assert spy.call_count == 2

    spy = Mock(side_effect=['(\n    "en-US",\n)', '(\n    "ja-JP",\n)'])
    monkeypatch.setattr(appearance, "language_output", spy)
    cfg = load_config(path)
    for expected in ("en", "ja"):
        monkeypatch.setattr(cfg, "is_stale", lambda: True)
        cfg, changed, lang = cli._refresh_config(cfg)
        assert (changed, lang, i18n.current_language()) == (True, expected, expected)
    assert (cfg.display.language, spy.call_count) == ("auto", 2)


# ------------------------------- (c) 枯渇マークが狭い塗りでも描ける

def _exhausted_pace(win):
    return Pace(window=win, status=PaceStatus.EXHAUSTED, elapsed_fraction=0.3,
                ideal_used_percent=30.0, rate_per_day=20.0,
                projected_end_percent=140.0, exhausts_at=None,
                sustainable_per_day=1.0, adjust_percent=None)


def test_exhausted_mark_draws_on_narrow_fill(monkeypatch):
    """残り 1% (塗り幅 4px 弱) でも en の "Exhausted" が例外なく描ける。"""
    from quotacanvas import render as render_mod

    img = Image.new("RGB", (400, 100), "black")
    s = _S(img, (0, 0))
    win = Window("grok", "weekly", "Weekly", 99.0, NOW + timedelta(days=7),
                 timedelta(days=7))
    box = (10.0, 40.0, 400.0, 80.0)

    calls = []
    orig = render_mod._S.text

    def spy(self, xy, text, **kw):
        calls.append((tuple(xy), text, kw.get("anchor")))
        return orig(self, xy, text, **kw)

    monkeypatch.setattr(render_mod._S, "text", spy)
    i18n.set_language("en")
    # 現行実装は狭い塗りに合わせて縮小 → 省略した文字列を左端に描く。
    # 全文一致ではなく、_fit_text の結果そのものが描かれたことを確認する。
    fill_w = (box[2] - box[0]) * (win.remaining_percent / 100.0)
    _font, expected = render_mod._fit_text(
        s, i18n.t("render.gauge.exhausted"), "w7", 13,
        max(fill_w - 4, 12), min_size=9)
    caption = _draw_gauge(s, box, win, _exhausted_pace(win),
                          (200, 60, 60), (255, 80, 80), "remaining")
    assert caption
    assert any(xy == (box[0] + 2, box[1] - 5) and text == expected
               and anchor == "ls" for xy, text, anchor in calls), calls

    i18n.set_language("ja")
    assert _draw_gauge(s, box, win, _exhausted_pace(win),
                       (200, 60, 60), (255, 80, 80), "remaining")
