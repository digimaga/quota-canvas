"""Tests for status.py: status.json の形 (docs/app-contract.md) と原子的な書き込み。"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

from quotacanvas.config import load_config
from quotacanvas.models import Balance, Pace, PaceStatus, ProviderUsage, ResetCredit, Window
from quotacanvas.pacing import compute_pace
from quotacanvas.render import advice_text
from quotacanvas.recommend import Recommendation
from quotacanvas.status import _card, build_status, write_frame, write_status

NOW = datetime(2026, 10, 24, 12, 0, 0, tzinfo=timezone.utc)


def _cfg(tmp_path, text=""):
    p = tmp_path / "config.toml"
    if text:
        p.write_text(text, encoding="utf-8")
    return load_config(p)


def _win(provider, key, used, label="週間", length=timedelta(days=7), resets_in=timedelta(days=3)):
    return Window(provider, key, label, used, NOW + resets_in, length)


def _pace(win):
    return compute_pace(win, [], NOW)


def test_build_status_card_shape(tmp_path):
    cfg = _cfg(tmp_path, '[display]\npaused = true\ngauge = "used"\n')
    win = _win("codex", "weekly", 80.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW)
    pace = _pace(win)

    status = build_status(cfg, [(pu, pace)], [pu], NOW)

    assert status["paused"] is True
    assert status["gauge"] == "used"
    assert status["updated_at"] == NOW.astimezone().isoformat(timespec="seconds")
    assert len(status["cards"]) == 1
    card = status["cards"][0]
    assert card["id"] == "codex:weekly"
    assert card["provider"] == "codex"
    assert card["name"] == "Codex Pro"
    assert card["label"] == "週間"
    assert card["used"] == 80.0
    assert card["remaining"] == 20.0
    assert card["status"] == pace.status.value
    assert card["status"] == PaceStatus.OVER.value  # 80%/4日 → リセット前に 100% 超え
    assert card["status_label"] == "ペース超過"
    assert card["advice"] == advice_text(pace, False, NOW)
    assert card["resets_at"] == (NOW + timedelta(days=3)).astimezone().isoformat(timespec="seconds")
    assert status["errors"] == []


@pytest.mark.parametrize("status", [
    PaceStatus.OVER,
    PaceStatus.EXHAUSTED,
    PaceStatus.TIGHT,
    PaceStatus.ON_TRACK,
    PaceStatus.SPARE,
    PaceStatus.FRESH,
    PaceStatus.UNKNOWN,
])
def test_build_status_labels_match_pace(tmp_path, status):
    # status.json の status_label は画面表示 (render._badge) と同じ翻訳後の
    # 文言でなければならない (文言キーそのものではない)。全状態を実際に
    # build_status へ通して解決後の文字列を比較する。
    from quotacanvas.render import _STATUS_BADGE, _badge
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 10.0)
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    pace = replace(_pace(win), status=status)
    card = build_status(cfg, [(pu, pace)], [pu], NOW)["cards"][0]
    assert card["status"] == status.value
    assert card["status_label"] == _badge(status)
    assert card["status_label"] != _STATUS_BADGE[status]  # 生のキーではない


def test_build_status_skips_part_of_windows(tmp_path):
    # 内訳窓 (part_of 付き) は status.json の cards に入らない:
    # ゲージの塗り分け (render.build_cards) 専用の窓なので。
    # 内訳窓の pace は compute_pace の実計算 (ここでは SPARE) を使う。
    # UNKNOWN 固定の入力だけだと「UNKNOWN の内訳窓だけ除外する」退行を
    # 検出できないため、この入力で status に依らない除外を固定する。
    cfg = _cfg(tmp_path)
    main = _win("grok", "weekly", 22.0)
    build = Window("grok", "weekly_build", "週間 Build", 20.0, main.resets_at,
                   main.length, part_of="weekly")
    pu = ProviderUsage("grok", "Grok", [main, build], None, NOW)
    build_pace = _pace(build)
    assert build_pace.status is PaceStatus.SPARE  # 内訳窓が UNKNOWN ではない
    status = build_status(cfg, [(pu, _pace(main)), (pu, build_pace)], [pu], NOW)
    assert [c["id"] for c in status["cards"]] == ["grok:weekly"]


def test_build_status_errors_list(tmp_path):
    cfg = _cfg(tmp_path)
    bad = ProviderUsage("glm", "GLM", [], "HTTP 401", NOW)
    status = build_status(cfg, [(bad, None)], [bad], NOW)
    assert status["cards"] == []
    assert status["errors"] == [{"provider": "glm", "name": "GLM", "error": "HTTP 401"}]


def test_build_status_defaults(tmp_path):
    status = build_status(_cfg(tmp_path), [], [], NOW)
    assert status["paused"] is False
    assert status["gauge"] == "remaining"
    assert status["cards"] == [] and status["errors"] == []


def test_write_status_is_atomic_and_overwritable(tmp_path):
    path = tmp_path / "sub" / "status.json"
    write_status({"a": 1}, path)
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    # 一時ファイルの実際の命名 (.status.json.<32桁hex>.tmp) は成功後に
    # ディレクトリへ残らない。status.json.tmp だけを見る旧 assert では
    # 本番の命名と一致せず漏れを検出できない。
    directory = path.parent
    assert sorted(p.name for p in directory.iterdir()) == ["status.json"]
    assert not list(directory.glob(f".{path.name}.*.tmp"))
    write_status({"a": 2}, path)
    assert json.loads(path.read_text(encoding="utf-8"))["a"] == 2
    assert sorted(p.name for p in directory.iterdir()) == ["status.json"]


def test_write_status_keeps_utf8_and_offset_strings(tmp_path):
    path = tmp_path / "status.json"
    updated = NOW.astimezone().isoformat(timespec="seconds")
    payload = {"updated_at": updated, "advice": "ペース超過 · 残り3日は1日4%まで"}
    write_status(payload, path)
    raw = path.read_text(encoding="utf-8")  # ensure_ascii=False の UTF-8
    assert "ペース超過" in raw
    assert json.loads(raw)["updated_at"] == updated  # オフセット付き ISO 8601


def test_write_frame_png(tmp_path):
    path = tmp_path / "frame.png"
    img = Image.new("RGB", (1920, 462), (11, 13, 18))
    write_frame(img, path)
    assert path.stat().st_size > 0
    with Image.open(path) as loaded:
        assert loaded.size == (1920, 462)


# --- layout / colors (配置画面の初期表示用) -----------------------------------------


def test_build_status_layout_from_render_specs(tmp_path):
    # cli が render に渡した PanelSpec のリストがそのまま dict 配列で入る
    from quotacanvas.render import PanelSpec
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 30.0)
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    used = [PanelSpec(main="claude:weekly", subs=["claude:5h"]),
            PanelSpec(main="codex:weekly", size="small")]
    status = build_status(cfg, [(pu, _pace(win))], [pu], NOW, layout=used)
    assert status["layout"] == [
        {"main": "claude:weekly", "subs": ["claude:5h"], "size": "large"},
        {"main": "codex:weekly", "subs": [], "size": "small"},
    ]


def test_build_status_layout_reports_empty_slots_in_order(tmp_path):
    # 空き段 (main = "" の small) も順番どおりに出る: アプリは同じ列組み立て
    # 規則で列構成を復元できる (上段空き + 下段あり では必須)
    from quotacanvas.render import PanelSpec
    cfg = _cfg(tmp_path)
    used = [PanelSpec(main="", size="small"),
            PanelSpec(main="codex:weekly", size="small"),
            PanelSpec(main="claude:weekly")]
    status = build_status(cfg, [], [], NOW, layout=used)
    assert status["layout"] == [
        {"main": "", "subs": [], "size": "small"},
        {"main": "codex:weekly", "subs": [], "size": "small"},
        {"main": "claude:weekly", "subs": [], "size": "large"},
    ]


def test_build_status_layout_auto_uses_render_auto_layout(tmp_path):
    # layout 指定なし (= 自動配置) のときも、render.auto_layout の結果を報告する
    from quotacanvas.render import auto_layout
    cfg = _cfg(tmp_path)
    w1 = _win("claude", "weekly", 30.0)
    w2 = _win("codex", "weekly", 10.0)
    u1 = ProviderUsage("claude", "Claude Max", [w1], None, NOW)
    u2 = ProviderUsage("codex", "Codex Pro", [w2], None, NOW)
    cards = [(u1, _pace(w1)), (u2, _pace(w2))]
    status = build_status(cfg, cards, [u1, u2], NOW)
    assert status["layout"] == [{"main": sp.main, "subs": list(sp.subs), "size": sp.size}
                                for sp in auto_layout(cards)]
    assert status["layout"][0]["main"] == "claude:weekly"  # 長い窓が main になる


def test_build_status_layout_omitted_without_render_support(tmp_path, monkeypatch):
    # render 側がまだ auto_layout を持たない場合は省略 (互換)
    import quotacanvas.render as render_mod
    monkeypatch.delattr(render_mod, "auto_layout")
    status = build_status(_cfg(tmp_path), [], [], NOW)
    assert "layout" not in status


def test_build_status_colors_defaults_and_overrides(tmp_path):
    # 既定色 (BRAND_COLORS) 込み。config の providers.<p>.color で上書き
    from quotacanvas.render import BRAND_COLORS
    cfg = _cfg(tmp_path, '[providers.claude]\ncolor = "#FF0000"\n')
    status = build_status(cfg, [], [], NOW)
    expected = dict(BRAND_COLORS)
    expected["claude"] = "#FF0000"
    assert status["colors"] == expected


def test_build_status_colors_omitted_without_render_support(tmp_path, monkeypatch):
    # render 側がまだ BRAND_COLORS を持たない場合は省略 (互換)
    import quotacanvas.render as render_mod
    monkeypatch.delattr(render_mod, "BRAND_COLORS")
    status = build_status(_cfg(tmp_path), [], [], NOW)
    assert "colors" not in status


# --- reset_credits (Codex のリセット権、トップレベル) -------------------------------


def test_build_status_reset_credits(tmp_path):
    cfg = _cfg(tmp_path)
    win = _win("codex", "weekly", 10.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW, reset_credits=[
        ResetCredit("Full reset", NOW - timedelta(days=1), NOW + timedelta(days=5)),
    ])
    status = build_status(cfg, [(pu, _pace(win))], [pu], NOW)
    entry = status["reset_credits"]["codex"][0]
    assert entry["title"] == "Full reset"
    assert entry["granted_at"] == (NOW - timedelta(days=1)).astimezone().isoformat(timespec="seconds")
    assert entry["expires_at"] == (NOW + timedelta(days=5)).astimezone().isoformat(timespec="seconds")
    assert entry["expires_at"][-6] in "+-"  # オフセット付き ISO 8601


def test_build_status_reset_credits_omitted_when_none(tmp_path):
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 10.0)
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    status = build_status(cfg, [(pu, _pace(win))], [pu], NOW)
    assert "reset_credits" not in status


# --- card の追加フィールド (previous_used / exhausts_at / burst_exhausts_at) ----


def test_card_reports_over_fields_and_previous_used(tmp_path):
    # 80% / 残り 3日 / 長さ 7日 (経過 4日) -> 1日で 100% に届く OVER
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 80.0, resets_in=timedelta(days=3))
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    pace = replace(_pace(win), previous_used=64.0)
    status = build_status(cfg, [(pu, pace)], [pu], NOW)
    card = status["cards"][0]
    assert card["status"] == PaceStatus.OVER.value
    assert card["exhausts_at"] == pace.exhausts_at.astimezone().isoformat(timespec="seconds")
    assert card["previous_used"] == 64.0
    assert "burst_exhausts_at" not in card  # 無ければ省略


def test_card_reports_burst_exhausts_at(tmp_path):
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 80.0, resets_in=timedelta(days=3))
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    pace = replace(_pace(win), burst_exhausts_at=NOW + timedelta(hours=5))
    status = build_status(cfg, [(pu, pace)], [pu], NOW)
    assert status["cards"][0]["burst_exhausts_at"] == \
        (NOW + timedelta(hours=5)).astimezone().isoformat(timespec="seconds")


def test_card_omits_optional_fields_when_none(tmp_path):
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 10.0)  # SPARE
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    status = build_status(cfg, [(pu, _pace(win))], [pu], NOW)
    card = status["cards"][0]
    assert "previous_used" not in card
    assert "exhausts_at" not in card
    assert "burst_exhausts_at" not in card
    assert "stale_error" not in card


def test_card_reports_fresh_status(tmp_path):
    # リセット直後 (F5): status の値は "fresh"、ラベルは render.badge.fresh
    cfg = _cfg(tmp_path)
    win = _win("claude", "weekly", 1.0, resets_in=timedelta(days=7))
    pace = replace(_pace(win), status=PaceStatus.FRESH)
    pu = ProviderUsage("claude", "Claude Max", [win], None, NOW)
    status = build_status(cfg, [(pu, pace)], [pu], NOW)
    card = status["cards"][0]
    assert card["status"] == "fresh"
    assert card["status_label"] == "リセット直後"


# --- recommendation (今使う先、トップレベル) ------------------------------------


def test_build_status_recommendation_payload(tmp_path):
    cfg = _cfg(tmp_path)
    win = _win("codex", "weekly", 10.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW)
    rec = Recommendation(
        provider="codex", name="Codex", window_id="codex:weekly",
        text="Codex を使う · 週の残り 62% · リセットまで 1日3時間",
        ranking=[{"provider": "codex", "name": "Codex", "window_id": "codex:weekly",
                  "usable": True, "score": 1.23, "remaining": 62.0,
                  "resets_at": None, "reason": "週の残り 62%"}],
    )
    status = build_status(cfg, [(pu, _pace(win))], [pu], NOW, recommendation=rec)
    assert status["recommendation"]["provider"] == "codex"
    assert status["recommendation"]["text"] == rec.text
    assert status["recommendation"]["ranking"] == rec.ranking


def test_build_status_recommendation_accepts_ready_dict(tmp_path):
    cfg = _cfg(tmp_path)
    rec = {"provider": "glm", "name": "GLM", "window_id": "glm:5h", "text": "GLM を使う",
           "ranking": []}
    status = build_status(cfg, [], [], NOW, recommendation=rec)
    assert status["recommendation"] == rec


def test_build_status_recommendation_omitted_when_none(tmp_path):
    cfg = _cfg(tmp_path)
    status = build_status(cfg, [], [], NOW, recommendation=None)
    assert "recommendation" not in status

def test_card_reports_fetched_at_separately_from_updated_at(tmp_path):
    win = _win("codex", "weekly", 30.0)
    fetched = NOW - timedelta(hours=3)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, fetched)
    status = build_status(_cfg(tmp_path), [(pu, _pace(win))], [pu], NOW)
    card = status["cards"][0]
    assert card["fetched_at"] == fetched.astimezone().isoformat(timespec="seconds")
    assert status["updated_at"] == NOW.astimezone().isoformat(timespec="seconds")


def test_card_omits_fetched_at_when_unknown(tmp_path):
    win = _win("codex", "weekly", 30.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, None)
    status = build_status(_cfg(tmp_path), [(pu, _pace(win))], [pu], NOW)
    assert "fetched_at" not in status["cards"][0]


def test_stale_card_reports_last_successful_fetch_time(tmp_path):
    win = _win("codex", "weekly", 30.0)
    fetched = NOW - timedelta(minutes=45)
    pu = replace(ProviderUsage("codex", "Codex Pro", [win], None, fetched),
                 stale_error="HTTP 429")
    card = build_status(_cfg(tmp_path), [(pu, _pace(win))], [pu], NOW)["cards"][0]
    assert card["stale_error"] == "HTTP 429"
    assert card["fetched_at"] == fetched.astimezone().isoformat(timespec="seconds")

@pytest.mark.parametrize("kind", ["status", "lastgood", "burn"])
def test_concurrent_atomic_writes_have_unique_temporary_files(tmp_path, monkeypatch, kind):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    from threading import Barrier
    from quotacanvas import atomic, gate, lastgood
    from quotacanvas.lastgood import LastGood
    from quotacanvas.models import ProviderUsage

    path = tmp_path / "state.json"
    barrier = Barrier(2)
    real_replace = atomic.os.replace
    temp_paths = []

    def replace_after_both_ready(source, destination):
        temp_paths.append(source)
        barrier.wait(timeout=5)
        real_replace(source, destination)

    monkeypatch.setattr(atomic.os, "replace", replace_after_both_ready)
    if kind == "lastgood":
        # Exercise overlapping temporary-file writes below the writer lock.
        monkeypatch.setattr(lastgood, "file_lock", nullcontext)

    def write(i):
        if kind == "status":
            write_status({"writer": i}, path)
        elif kind == "lastgood":
            LastGood(path).set(ProviderUsage(f"provider{i}", "Dummy", [], None, None))
        else:
            gate._write_burn(path, {"writer": str(i)})

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(write, range(2)))
    assert len(temp_paths) == len(set(temp_paths)) == 2
    assert isinstance(json.loads(path.read_text()), dict)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.json"]


def test_atomic_write_fsync_and_failed_replace_cleanup(tmp_path, monkeypatch):
    from quotacanvas import atomic

    path = tmp_path / "status.json"
    path.write_text('{"old": true}', encoding="utf-8")
    synced = []
    real_fsync = atomic.os.fsync

    def track_fsync(fd):
        synced.append(fd)
        real_fsync(fd)

    def fail_replace(source, destination):
        assert synced
        raise OSError("replace failed")

    monkeypatch.setattr(atomic.os, "fsync", track_fsync)
    monkeypatch.setattr(atomic.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        write_status({"new": True}, path)
    assert json.loads(path.read_text()) == {"old": True}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["status.json"]


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644, 0o664])
def test_atomic_write_preserves_existing_permissions(tmp_path, mode):
    import stat
    from quotacanvas.atomic import atomic_write

    path = tmp_path / "status.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(mode)
    atomic_write(path, lambda handle: handle.write(b"{}"))
    assert stat.S_IMODE(path.stat().st_mode) == mode


@pytest.mark.parametrize("mask, expected", [(0o022, 0o644), (0o077, 0o600), (0o002, 0o664)])
def test_new_atomic_file_uses_process_umask(tmp_path, mask, expected):
    import subprocess
    import sys

    path = tmp_path / "new.json"
    # umask is process-wide, so set it only in an isolated child process.
    program = (
        "import os, pathlib, sys; "
        "from quotacanvas.atomic import atomic_write; "
        "os.umask(int(sys.argv[2], 8)); "
        "atomic_write(pathlib.Path(sys.argv[1]), lambda handle: handle.write(b'{}'))"
    )
    subprocess.run([sys.executable, "-c", program, str(path), oct(mask)], check=True)
    assert path.stat().st_mode & 0o777 == expected


@pytest.mark.parametrize("kind", ["history", "periods"])
def test_concurrent_jsonl_rewrites_use_unique_temporary_files(tmp_path, monkeypatch, kind):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from quotacanvas import atomic
    from quotacanvas.history import History, encode_sample
    from quotacanvas.models import Sample
    from quotacanvas.periods import ClosedPeriod, Periods

    path = tmp_path / "state.jsonl"
    if kind == "history":
        path.write_text(encode_sample(Sample("dummy:weekly", NOW - timedelta(days=9), 10.0, None)) + "\n"
                        + encode_sample(Sample("dummy:weekly", NOW, 20.0, None)) + "\n", encoding="utf-8")
        writers = [History(path, retention_days=8), History(path, retention_days=8)]
        def rewrite(i):
            writers[i]._prune_old(NOW, writers[i].all_samples()[0].at)
    else:
        writers = [Periods(path), Periods(path)]
        def rewrite(i):
            writers[i]._rewrite([ClosedPeriod("dummy:weekly", NOW, float(i), NOW)])

    barrier = Barrier(2)
    original_replace = atomic.os.replace
    temp_paths = []

    def replace_after_both_ready(source, destination):
        temp_paths.append(source)
        barrier.wait(timeout=5)
        original_replace(source, destination)

    monkeypatch.setattr(atomic.os, "replace", replace_after_both_ready)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(rewrite, range(2)))
    assert len(temp_paths) == len(set(temp_paths)) == 2
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and isinstance(json.loads(lines[0]), dict)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["state.jsonl"]


def test_build_status_marks_monitor_only_card(tmp_path):
    # 監視のみ (routing の off) のサービスは、残量が余裕でも「余裕あり」ではなく
    # 「監視のみ」と出し、monitor_only: true を付ける。他のサービスは変えない。
    from quotacanvas import gate
    cfg = _cfg(tmp_path, '[routing]\nenabled = true\n[routing.workers]\ngrok = ["grok:*"]\n')
    win_g = _win("grok", "weekly", 5.0)
    win_c = _win("claude", "weekly", 5.0)
    pu_g = ProviderUsage("grok", "Grok", [win_g], None, NOW)
    pu_c = ProviderUsage("claude", "Claude Max", [win_c], None, NOW)
    pairs = [(pu_g, _pace(win_g)), (pu_c, _pace(win_c))]
    cards = build_status(cfg, pairs, [pu_g, pu_c], NOW, off={"grok"})["cards"]
    grok = next(c for c in cards if c["provider"] == "grok")
    claude = next(c for c in cards if c["provider"] == "claude")
    assert grok["monitor_only"] is True
    assert grok["status_label"] == "監視のみ"
    assert "monitor_only" not in claude
    assert claude["status_label"] != "監視のみ"


def test_build_status_marks_muse_monitor_only_automatically(tmp_path):
    # Muse は設定 (off) に関係なく、routing 無効でも常に「監視のみ」。
    cfg = _cfg(tmp_path, '')
    win_m = _win("muse", "daily", 80.0)
    win_c = _win("claude", "weekly", 5.0)
    pu_m = ProviderUsage("muse", "Muse", [win_m], None, NOW)
    pu_c = ProviderUsage("claude", "Claude Max", [win_c], None, NOW)
    pairs = [(pu_m, _pace(win_m)), (pu_c, _pace(win_c))]
    cards = build_status(cfg, pairs, [pu_m, pu_c], NOW)["cards"]
    muse = next(c for c in cards if c["provider"] == "muse")
    claude = next(c for c in cards if c["provider"] == "claude")
    assert muse["monitor_only"] is True and muse["status_label"] == "監視のみ"
    assert "monitor_only" not in claude


def _exhausted_pace(win):
    return Pace(window=win, status=PaceStatus.EXHAUSTED, elapsed_fraction=1.0,
                ideal_used_percent=100.0, rate_per_day=None,
                projected_end_percent=None, exhausts_at=None,
                sustainable_per_day=None, adjust_percent=None)


def test_card_marks_credit_in_use_for_exhausted_with_balance(tmp_path):
    # use_credits の provider にクレジット残高があると、上限到達でも
    # status_label を「クレジット使用」にし、advice もクレジット版にする。
    win = _win("codex", "weekly", 100.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW,
                       balances=[Balance("credits", 500)])
    pace = _exhausted_pace(win)
    card = _card(pu, pace, NOW, credit_in_use=True)
    assert card["status"] == "exhausted"  # status は実際の状態のまま
    assert card["status_label"] == "クレジット使用"
    assert card["credit_in_use"] is True
    assert card["advice"] == advice_text(pace, False, NOW, on_credits=True)


def test_card_monitor_only_wins_over_credit_in_use(tmp_path):
    win = _win("codex", "weekly", 100.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW,
                       balances=[Balance("credits", 500)])
    card = _card(pu, _exhausted_pace(win), NOW,
                 monitor_only=True, credit_in_use=True)
    assert card["status_label"] == "監視のみ"
    assert "credit_in_use" not in card


def test_card_ignores_credit_in_use_when_not_exhausted(tmp_path):
    win = _win("codex", "weekly", 5.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW,
                       balances=[Balance("credits", 500)])
    card = _card(pu, _pace(win), NOW, credit_in_use=True)
    assert "credit_in_use" not in card
    assert card["status_label"] != "クレジット使用"


def test_advice_text_on_credits_replaces_exhausted_sentence():
    win = _win("codex", "weekly", 100.0)
    pace = _exhausted_pace(win)
    text = advice_text(pace, False, NOW, on_credits=True)
    assert "クレジット使用中" in text and "リセットまで" in text
    assert advice_text(pace, False, NOW) == advice_text(
        pace, False, NOW, on_credits=False)
    no_reset = Window("codex", "weekly", "週間", 100.0, None, timedelta(days=7))
    assert advice_text(_exhausted_pace(no_reset), False, NOW,
                       on_credits=True) == "クレジット使用中"


def test_build_status_marks_credit_in_use_card(tmp_path):
    cfg = _cfg(tmp_path, '[routing]\nuse_credits = ["codex"]\n')
    win = _win("codex", "weekly", 100.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW,
                       balances=[Balance("credits", 500)])
    card = build_status(cfg, [(pu, _exhausted_pace(win))], [pu], NOW)["cards"][0]
    assert card["status"] == "exhausted"
    assert card["status_label"] == "クレジット使用"
    assert card["credit_in_use"] is True


@pytest.mark.parametrize("text,balance,stale", [
    ('', Balance("credits", 500), None),  # use_credits が空
    ('[routing]\nuse_credits = ["codex"]\n', Balance("credits", 0), None),
    ('[routing]\nuse_credits = ["codex"]\n',
     Balance("credits", 500, label="残り枠"), None),
])
def test_build_status_keeps_limit_hit_without_credit_in_use(tmp_path, text, balance, stale):
    cfg = _cfg(tmp_path, text)
    win = _win("codex", "weekly", 100.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW,
                       stale_error=stale, balances=[balance])
    card = build_status(cfg, [(pu, _exhausted_pace(win))], [pu], NOW)["cards"][0]
    assert card["status"] == "exhausted"
    assert card["status_label"] == "上限到達"
    assert "credit_in_use" not in card


def test_build_status_keeps_credit_in_use_during_stale_error(tmp_path):
    # 取得失敗中の last-good 表示でも、前回取得時の購入クレジット残高があるなら
    # カードは「クレジット使用」を保ち、stale_error の警告だけを添える。
    # 振り分け判定 (routing) は従来どおり stale (unknown) を維持する。
    cfg = _cfg(tmp_path, '[routing]\nenabled = true\nuse_credits = ["codex"]\n')
    win = _win("codex", "weekly", 100.0)
    pu = ProviderUsage("codex", "Codex Pro", [win], None, NOW,
                       stale_error="network error",
                       balances=[Balance("credits", 500)])
    payload = build_status(cfg, [(pu, _exhausted_pace(win))], [pu], NOW)
    card = payload["cards"][0]
    assert card["status"] == "exhausted"
    assert card["status_label"] == "クレジット使用"
    assert card["credit_in_use"] is True
    assert card["stale_error"] == "network error"
    worker = payload["routing"]["workers"][0]
    assert (worker["verdict"], worker["reason"]) == ("unknown", "stale")


def test_build_status_ignores_off_when_routing_disabled(tmp_path):
    # routing が無効なら off が渡されても「監視のみ」にしない (パネルと揃える)。
    cfg = _cfg(tmp_path, '')
    win_g = _win("grok", "weekly", 5.0)
    pu_g = ProviderUsage("grok", "Grok", [win_g], None, NOW)
    cards = build_status(cfg, [(pu_g, _pace(win_g))], [pu_g], NOW, off={"grok"})["cards"]
    assert "monitor_only" not in cards[0]


def test_burn_card_and_priority(tmp_path):
    cfg = _cfg(tmp_path, '[routing]\nenabled = true\n[routing.workers]\ngrok = ["grok:*"]\n')
    win = _win("grok", "weekly", 30)
    pu = ProviderUsage("grok", "Grok", [win], None, NOW)
    pace = _pace(win)
    burn = {"grok": NOW + timedelta(hours=1)}
    card = build_status(cfg, [(pu, pace)], [pu], NOW, burn=burn)["cards"][0]
    assert card["burn_mode"] is True and card["status_label"] == "使い切り"
    assert card["status"] == pace.status.value
    assert "burn_mode" not in _card(pu, pace, NOW, monitor_only=True, burn_mode=True)
    assert "burn_mode" not in _card(pu, _exhausted_pace(win), NOW, credit_in_use=True, burn_mode=True)


def test_disabled_routing_ignores_burn(tmp_path):
    cfg = _cfg(tmp_path, '[routing]\nenabled = false\n[routing.workers]\ngrok = ["grok:*"]\n')
    win = _win("grok", "weekly", 30)
    pu = ProviderUsage("grok", "Grok", [win], None, NOW)
    card = build_status(cfg, [(pu, _pace(win))], [pu], NOW,
                        burn={"grok": NOW + timedelta(hours=1)})["cards"][0]
    assert "burn_mode" not in card
    assert card["status_label"] != "使い切り"


def test_error_outputs_hide_private_details(tmp_path):
    secret = 'private-marker-value'
    win = _win('codex', 'weekly', 10)
    stale = ProviderUsage('codex', 'Codex', [win], None, NOW,
                          stale_error=secret, balances=[Balance('credits', 5)])
    failed = ProviderUsage('glm', 'GLM', [], secret, NOW)
    payload = build_status(_cfg(tmp_path), [(stale, _pace(win))], [stale, failed], NOW)
    path = tmp_path / 'status.json'
    write_status(payload, path)
    assert secret not in path.read_text()
    assert payload['cards'][0]['stale_error'] == 'Failure details withheld'
    assert payload['windows'][0]['stale_error'] == 'Failure details withheld'
    assert payload['balances'][0]['stale_error'] == 'Failure details withheld'
    assert payload['errors'][0]['error'] == 'Failure details withheld'
    assert stale.stale_error == secret and failed.error == secret


@pytest.mark.parametrize('mode', ['off', 'burn'])
def test_build_status_resolves_glob_for_available_account(tmp_path, mode):
    cfg = _cfg(tmp_path, '[routing]\nenabled = true\n[routing.workers]\nmain = ["opencode*"]\n')
    win = _win('opencode@work', 'weekly', 30)
    pu = ProviderUsage('opencode@work', 'OpenCode', [win], None, NOW)
    kwargs = {'off': {'main'}} if mode == 'off' else {'burn': {'main': NOW + timedelta(hours=1)}}
    card = build_status(cfg, [(pu, _pace(win))], [pu], NOW, **kwargs)['cards'][0]
    assert card['monitor_only' if mode == 'off' else 'burn_mode'] is True
