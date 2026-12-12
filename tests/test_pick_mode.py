from datetime import datetime, timezone
from types import SimpleNamespace

from quotacanvas import cli


def test_saved_recommendation_requires_matching_mode():
    current = {"enabled": True, "workers": {"main": ["claude:*"]},
               "off": ["main"], "burn": []}
    assert cli._recommendation_mode_matches({"recommendation_mode": current}, current)
    assert not cli._recommendation_mode_matches({}, current)
    assert not cli._recommendation_mode_matches({"recommendation_mode": current},
                                                 dict(current, off=[]))
    assert not cli._recommendation_mode_matches({"recommendation_mode": current},
                                                 dict(current, workers={}))


def test_pick_refetches_legacy_recommendation(monkeypatch, tmp_path, capsys):
    import json
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(),
                                "recommendation": {"text": "old"}}))
    monkeypatch.setattr(cli, "STATUS_PATH", path)
    calls = []
    monkeypatch.setattr(cli.Poller, "fetch", lambda self, now: calls.append(True) or [])
    monkeypatch.setattr(cli, "recommend", lambda *a, **kw: None)
    cfg = cli.load_config(tmp_path / "missing.toml")
    assert cli._cmd_pick(SimpleNamespace(json=False, history=tmp_path / "history"), cfg) == 0
    assert calls == [True]


def test_pick_refetches_after_mode_change(monkeypatch, tmp_path):
    import json
    cfg = cli.load_config(tmp_path / "missing.toml")
    cfg.routing.enabled = True
    cfg.routing.workers = {"main": ["claude:*"]}
    monkeypatch.setattr(cli.gate, "load_burn", lambda *args: {})
    monkeypatch.setattr(cli.gate, "load_off", lambda *args: {"main"})
    old = {"enabled": True, "workers": cfg.routing.workers, "off": [], "burn": []}
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(),
                                "recommendation_mode": old,
                                "recommendation": {"text": "old"}}))
    monkeypatch.setattr(cli, "STATUS_PATH", path)
    calls = []
    monkeypatch.setattr(cli.Poller, "fetch", lambda self, now: calls.append(True) or [])
    monkeypatch.setattr(cli, "recommend", lambda *a, **kw: None)
    cli._cmd_pick(SimpleNamespace(json=False, history=tmp_path / "history"), cfg)
    assert calls == [True]


def test_status_records_mode_used_for_recommendation(monkeypatch, tmp_path):
    cfg = cli.load_config(tmp_path / "missing.toml")
    saved = []
    monkeypatch.setattr(cli, "write_status", saved.append)
    mode = {"enabled": True, "workers": {}, "off": ["claude"], "burn": []}
    cli._write_app_files(cfg, [], [], datetime.now(timezone.utc), None,
                         recommendation_mode=mode)
    assert saved[0]["recommendation_mode"] == mode
