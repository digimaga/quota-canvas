import argparse
import json
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import cli, gate, purpose_picker, status
from quotacanvas.config import Config, Routing, RoutingModel


NOW = datetime(2026, 12, 21, 4, tzinfo=timezone.utc)


def snapshot(*, prefer=None, **workers):
    """Use one synthetic worker per model to isolate ranking from pacing."""
    models = {n: RoutingModel(workers=[n], edit=True, roles=[]) for n in workers}
    result = gate.RoutingResult(workers=[
        gate.WorkerResult(n, **dict(reason="on_track", **fields))
        for n, fields in workers.items()
    ])
    return gate.purpose_snapshot(Routing(models=models, prefer=prefer or {}), result)


def choose(key, state, **kwargs):
    args = argparse.Namespace(**({"parent": "claude", "impl": None, "skip": None} | kwargs))
    return purpose_picker.choose(key, args, state, NOW)


def slot(verdict="go", **fields):
    return {"verdict": verdict, **fields}


def test_english_names_do_not_collide_with_existing_groups():
    assert {"review_mid", "deepseek"}.isdisjoint(purpose_picker.ALIASES)
    assert purpose_picker.ALIASES["レビュー中"] == "review_medium"
    assert purpose_picker.ALIASES["中実装・仕様固定"] == "impl_fixed"


def test_catalog_and_unknown_purpose_match_without_quota_status(capsys):
    def run(*argv):
        return purpose_picker.lite_main(argv, None, "status.json が無い")

    assert run("--list") == 0
    catalog = capsys.readouterr().out
    assert len(catalog.splitlines()) == 10
    assert "レビュー中\treview_medium\t中規模の非本番コードの独立レビュー" in catalog
    assert run("未知の用途") == 2
    assert capsys.readouterr().err.split("\n", 1)[1] == catalog
    assert run("--list", "--json") == 0
    catalog_json = json.loads(capsys.readouterr().out)
    assert run("未知の用途", "--json") == 2
    assert json.loads(capsys.readouterr().out)["purposes"] == catalog_json["purposes"]


def test_full_catalog_and_unknown_purpose_bypass_status_load(monkeypatch, capsys):
    def unexpected_status_load(*args, **kwargs):
        pytest.fail("用途の一覧は status.json を必要としない")

    monkeypatch.setattr(cli, "_load_gate_status", unexpected_status_load)
    cfg = Config()
    assert cli._cmd_routing_pick(argparse.Namespace(group=None, list=True, json=False), cfg) == 0
    catalog = capsys.readouterr().out
    assert cli._cmd_routing_pick(argparse.Namespace(group="未知の用途"), cfg) == 2
    assert capsys.readouterr().err.split("\n", 1)[1] == catalog


def test_investigation_burn_and_stop():
    state = snapshot(glm=slot("boost", slack=95),
                     luna=slot("boost", slack=-19, burn_until="until_reset"))
    # GLM stays ahead of Luna for investigation: a burn on the weaker Luna
    # does not outrank the row above it.
    assert choose("investigate", state)[0]["name"] == "glm"
    state["models"]["glm"]["verdict"] = "stop"
    result, _ = choose("investigate", state)
    assert result["name"] == "luna"
    assert "使い切り指定" in result["reason"]


def test_investigation_prefers_deepseek_then_glm():
    # DeepSeek reports faster than GLM, so it leads while it has quota.
    state = snapshot(dsgo=slot(slack=1), glm=slot("boost", slack=95))
    picked, _ = choose("investigate", state)
    assert picked["name"] == "dsgo"
    assert "--write" not in picked["cli"]
    assert "読み取り専用で作業する。" in picked["prompt"]
    assert choose("investigate", state, skip="dsgo")[0]["name"] == "glm"
    state["models"]["dsgo"]["verdict"] = "reserve"
    assert choose("investigate", state)[0]["name"] == "glm"
    for verdict in ("stop", "unknown"):
        state = snapshot(ccds=slot(verdict), glm=slot())
        assert choose("investigate", state)[0]["name"] == "glm"
    assert choose("investigate", snapshot(ccds=slot(), glm=slot()))[0]["name"] == "ccds"
    # The DeepSeek row leaves the free row's slack-first order untouched.
    state = snapshot(swe2f=slot(slack=10), hy4f=slot("boost", slack=0))
    assert choose("investigate", state)[0]["name"] == "swe2f"


def test_only_consultation_asks_for_an_independent_opinion():
    state = snapshot(astra=slot(), glm=slot())
    consult, _ = choose("consult", state)
    assert purpose_picker.CONSULT in consult["prompt"]
    assert purpose_picker.CONSULT not in choose("investigate", state)[0]["prompt"]
    # The adviser comes from another family than the parent while one is available.
    state = snapshot(opus=slot(slack=50), astra=slot(slack=1))
    assert choose("consult", state, parent="claude")[0]["name"] == "astra"
    assert choose("consult", state, parent="codex")[0]["name"] == "opus"


def test_expired_burn_and_unknown_never_win():
    state = snapshot(luna=slot("boost", burn_until=(NOW - timedelta(minutes=1)).isoformat()),
                     glm=slot("unknown"), hy4f=slot())
    result, _ = choose("investigate", state)
    assert result["name"] == "hy4f" and result["t3"] is None


def test_expiring_credit_takes_precedence_only_on_eligible_tier():
    # An expiring reset credit breaks ties inside one row only.
    state = snapshot(swe2f=slot(slack=1), hy4f=slot(slack=50))
    state["models"]["swe2f"]["reset_credit_expires"] = (NOW + timedelta(days=6)).isoformat()
    assert choose("investigate", state)[0]["name"] == "swe2f"
    state["models"]["swe2f"]["reset_credit_expires"] = (NOW + timedelta(days=8)).isoformat()
    assert choose("investigate", state)[0]["name"] == "hy4f"
    state = snapshot(glm=slot("boost", slack=20), swe2f=slot())
    state["models"]["swe2f"]["reset_credit_expires"] = (NOW + timedelta(days=6)).isoformat()
    assert choose("investigate", state)[0]["name"] == "glm"
    state = snapshot(sonnet=slot(slack=12), sol=slot(slack=1, burn_until="until_reset"))
    assert choose("impl_hard", state, parent="gemini")[0]["name"] == "sonnet"


def test_deepseek_prefer_ties_and_skips():
    state = snapshot(ccds=slot("boost", slack=12), dsgo=slot("boost", slack=12),
                     prefer={"deepseek": ["dsgo", "ccds"]})
    assert choose("impl_light", state)[0]["name"] == "dsgo"
    result, _ = choose("impl_fixed", state, skip="dsgo")
    assert result["name"] == "ccds" and result["cli"].endswith("--ds --write")
    assert result["t3"]["providerInstanceId"] == "command-code-go"


def test_deepseek_reserve_and_opendesign_last_resort():
    state = snapshot(ccds=slot("reserve"), dsgo=slot("stop"), deepseek=slot("boost"),
                     odds=slot("boost"))
    assert choose("impl_fixed", state)[0] is None
    state["models"]["deepseek"]["verdict"] = "stop"
    assert choose("impl_fixed", state)[0]["name"] == "odds"
    state["models"]["odds"]["edit"] = False
    assert choose("impl_fixed", state)[0] is None


def test_medium_design_burn_permits_terra_but_hard_does_not():
    state = snapshot(sonnet=slot(), sol=slot("stop"),
                     terra=slot("boost", burn_until="until_reset"))
    # Sonnet / Sol are the first choice for design work; Terra is the fallback.
    assert choose("impl_design", state)[0]["name"] == "sonnet"
    assert choose("impl_hard", state)[0]["name"] == "sonnet"
    state["models"]["sonnet"]["verdict"] = "stop"
    assert choose("impl_design", state)[0]["name"] == "terra"
    assert choose("impl_hard", state)[0] is None


def test_sol_precedes_terra_for_design_and_terra_needs_surplus():
    state = snapshot(terra=slot("boost", slack=12), sol=slot("boost", slack=12))
    assert choose("impl_design", state)[0]["name"] == "sol"
    state["models"]["sol"]["verdict"] = "stop"
    assert choose("impl_design", state)[0]["name"] == "terra"
    state = snapshot(terra=slot(slack=-1), sol=slot(slack=-1))
    assert choose("impl_design", state)[0]["name"] == "sol"
    state["models"]["sol"]["verdict"] = "stop"
    assert choose("impl_design", state)[0] is None


def test_independence_is_by_model_company_and_requires_all_implementers():
    state = snapshot(ccdsr=slot("boost"), dsgor=slot("boost"), helium=slot("boost"))
    assert choose("review_light", state)[0] is None
    result, _ = choose("review_light", state, impl="command-code-go,anthropic")
    assert result["name"] == "helium"
    assert result["t3"]["options"] == {"thought_level": "high"}
    assert " --write" not in result["cli"]
    assert choose("review_light", state, impl="opencode-go,google")[0] is None
    with pytest.raises(ValueError, match="系統を特定できません"):
        choose("review_light", state, impl="opencode")


def test_helium_is_disallowed_when_only_burn_raises_it_to_boost():
    state = snapshot(helium=slot("boost", burn_until="until_reset"))
    state["models"]["helium"]["reason"] = "burn"
    assert choose("review_light", state, impl="codex")[0] is None


def test_medium_and_production_cli_reasons():
    state = snapshot(sonnet=slot(), solr=slot(), opus=slot(), astra=slot())
    medium, _ = choose("review_medium", state, impl="claude")
    assert medium["name"] == "solr" and medium["cli"].endswith("--why 中")
    assert medium["prompt"].startswith("レビュー理由: 中\n")
    final, _ = choose("review_prod", state, impl="deepseek")
    assert final["name"] == "opus" and final["cli"].endswith("--why 本番")
    assert final["t3"]["model"] == "claude-opus-5-6"
    assert final["t3"]["options"] == {}
    final, _ = choose("review_prod", state, impl="opusimpl")
    assert final["name"] == "astra" and final["cli"].endswith("--why opus実装")
    final_id, _ = choose("review_prod", state, impl="claude-opus-5-6")
    assert final_id["name"] == "astra" and final_id["cli"].endswith("--why opus実装")
    final_legacy, _ = choose("review_prod", state, impl="claude-opus-5-5")
    assert final_legacy["name"] == "astra" and final_legacy["cli"].endswith("--why opus実装")
    medium_legacy, _ = choose("review_medium", state, impl="claude-sonnet-5-5")
    assert medium_legacy["name"] == "solr"
    assert choose("review_prod", state, impl="anthropic,openai")[0] is None


def test_only_writing_purposes_are_told_to_run_checks_through_check_run():
    state = snapshot(dsgo=slot(), glm=slot(), sonnet=slot(), solr=slot())
    for key in ("impl_light", "impl_fixed", "impl_design", "impl_hard"):
        picked, _ = choose(key, state)
        assert picked is not None, key
        assert "check-run" in picked["prompt"], key
        assert "読み取り専用" not in picked["prompt"], key
    research, _ = choose("investigate", state)
    review, _ = choose("review_medium", state, impl="claude")
    for picked in (research, review):
        assert picked is not None
        assert "check-run" not in picked["prompt"]
        assert "読み取り専用で作業する。" in picked["prompt"]


def test_snapshot_in_status_and_lite_match_full(monkeypatch, capsys):
    cfg = Config()
    cfg.routing = Routing(enabled=True, models={"glm": RoutingModel(workers=["glm"], roles=[])})
    result = gate.RoutingResult(workers=[gate.WorkerResult("glm", "boost", "spare", slack=22)])
    monkeypatch.setattr(status, "evaluate", lambda *args, **kwargs: result)
    saved = status.build_status(cfg, [], [], NOW)["routing"]
    monkeypatch.setattr(cli, "_load_gate_status", lambda args, cfg: ("ok", {}, "", None))
    monkeypatch.setattr(gate, "evaluate", lambda *args, **kwargs: result)
    monkeypatch.setattr(gate, "load_burn", lambda path, now: {})
    monkeypatch.setattr(gate, "load_off", lambda path: set())
    monkeypatch.setattr(gate, "now_local", lambda: NOW)
    args = argparse.Namespace(group="調査", parent="claude", impl=None, skip=None, json=True)
    assert cli._cmd_routing_pick(args, cfg) == 0
    full = json.loads(capsys.readouterr().out)
    assert purpose_picker.lite_main(["investigate", "--parent", "claude", "--json"], saved, "") == 0
    assert json.loads(capsys.readouterr().out) == full
    assert purpose_picker.lite_main(["調査", "--json"], {}, "") == 3
    assert "status.json" in json.loads(capsys.readouterr().out)["reason"]
    monkeypatch.setattr(cli, "_load_gate_status", lambda args, cfg: ("stale", None, "stale", None))
    assert cli._cmd_routing_pick(args, cfg) == 3
    assert "stale" in json.loads(capsys.readouterr().out)["reason"]
