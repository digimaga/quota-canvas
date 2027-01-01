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
    assert "レビュー本番\treview_prod\t本番・認証・決済・データ削除・設計の難所の独立レビュー" in catalog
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


def test_investigation_order():
    order = ("swe2f", "hy4f", "glm", "ccds", "luna")
    state = snapshot(swe2f=slot(), ccds=slot("boost", slack=50), dsgo=slot("stop"),
                     glm=slot("boost", slack=95), hy4f=slot("boost"),
                     luna=slot("boost", burn_until="until_reset"), odds=slot("boost", slack=99))
    for name in order:
        assert choose("investigate", state)[0]["name"] == name
        state["models"][name]["verdict"] = "stop"
    # OpenDesign is never auto-selected.
    assert choose("investigate", state)[0] is None


def test_investigation_prefers_glm_then_deepseek():
    # GLM goes before the DeepSeek pool; skipping or reserving GLM falls through to DeepSeek.
    state = snapshot(glm=slot("boost", slack=95), dsgo=slot(slack=1))
    picked, _ = choose("investigate", state)
    assert picked["name"] == "glm"
    assert "--write" not in picked["cli"]
    assert "読み取り専用で作業する。" in picked["prompt"]
    assert choose("investigate", state, skip="glm")[0]["name"] == "dsgo"
    state["models"]["glm"]["verdict"] = "reserve"
    assert choose("investigate", state)[0]["name"] == "dsgo"
    for verdict in ("stop", "unknown"):
        state = snapshot(glm=slot(verdict), ccds=slot())
        assert choose("investigate", state)[0]["name"] == "ccds"
    assert choose("investigate", snapshot(ccds=slot(), glm=slot()))[0]["name"] == "glm"


def test_devinds_is_a_t3_only_deepseek_candidate():
    # Devin hosts both SWE-2 Flash and DeepSeek, so devinds is ledger-gated T3 only.
    state = snapshot(devinds=slot())
    for key in ("investigate", "impl_light", "impl_fixed"):
        picked, _ = choose(key, state)
        assert picked["name"] == "devinds", key
        assert picked["cli"] is None, key
        assert picked["t3"] == {"providerInstanceId": "devin-pro",
                                "model": "deepseek-v4-1-flash-1214-high",
                                "options": {"thought_level": "high"}}, key


def test_devinds_and_swe2f_identities_resolve_by_model_name():
    assert purpose_picker._identities({"devinds"})[0] == {"deepseek"}
    assert purpose_picker._identities({"deepseek-v4-1-flash-1214-high"})[0] == {"deepseek"}
    assert purpose_picker._identities({"swe2f"})[0] == {"swe2"}
    assert purpose_picker._identities({"swe-2-flash-medium"})[0] == {"swe2"}
    # devin-pro hosts both families, so the shared provider name resolves to neither.
    with pytest.raises(ValueError, match="devin-pro"):
        purpose_picker._identities({"devin-pro"})


def test_token_pass_providers_follow_purpose_and_remaining_allowance():
    state = snapshot(dsgo=slot(slack=2), vercel=slot(slack=8), fireworks=slot(slack=12))
    purposes = ("investigate", "impl_light", "impl_fixed")

    def expect(name):
        for purpose in purposes:
            assert choose(purpose, state)[0]["name"] == name

    def expect_t3(provider):
        for purpose in purposes:
            picked = choose(purpose, state)[0]
            assert picked["t3"]["providerInstanceId"] == provider
            assert picked["t3"]["options"] == {"variant": "high"}
            assert picked["cli"] is None

    expect_t3("fireworks-deepseek")
    state["models"]["fireworks"]["verdict"] = "stop"
    expect_t3("vercel-deepseek")
    state["models"]["vercel"]["verdict"] = "unknown"
    expect("dsgo")


def test_only_consultation_asks_for_an_independent_opinion():
    state = snapshot(astra=slot(), glm=slot())
    consult, _ = choose("consult", state)
    assert purpose_picker.CONSULT in consult["prompt"]
    assert purpose_picker.CONSULT not in choose("investigate", state)[0]["prompt"]
    # The adviser comes from another family than the parent while one is available.
    state = snapshot(opus=slot(slack=50), astra=slot(slack=1))
    assert choose("consult", state, parent="claude")[0]["name"] == "astra"
    assert choose("consult", state, parent="codex")[0]["name"] == "opus"


def test_consultation_never_returns_the_parents_company():
    state = snapshot(opus=slot(slack=50), astra=slot(slack=1))
    assert choose("consult", state, parent="gemini")[0]["name"] == "opus"
    for parent, own in (("claude", "opus"), ("codex", "astra")):
        picked, reason = choose("consult", snapshot(**{own: slot("boost", slack=90)}), parent=parent)
        assert picked is None
        assert reason.startswith("候補なし") and own + "=親と同じ会社" in reason
    picked, reason = choose("consult", state, parent=None)
    assert picked is None
    assert "--parent" in reason and not reason.startswith("候補なし")


def test_expired_burn_and_unknown_never_win():
    state = snapshot(luna=slot("boost", burn_until=(NOW - timedelta(minutes=1)).isoformat()),
                     glm=slot("unknown"), ccds=slot("stop"), dsgo=slot("stop"), odds=slot("boost"))
    # OpenDesign is outside automatic selection, so excluding the others cannot select it.
    assert choose("investigate", state)[0] is None


def test_expiring_credit_takes_precedence_only_on_eligible_tier():
    # An expiring reset credit breaks ties inside one row only.
    state = snapshot(ccds=slot(slack=1), dsgo=slot(slack=50))
    state["models"]["ccds"]["reset_credit_expires"] = (NOW + timedelta(days=6)).isoformat()
    assert choose("investigate", state)[0]["name"] == "ccds"
    state["models"]["ccds"]["reset_credit_expires"] = (NOW + timedelta(days=8)).isoformat()
    assert choose("investigate", state)[0]["name"] == "dsgo"
    # GLM sits above the DeepSeek pool now, so an expiring credit cannot lift ccds past it.
    state = snapshot(ccds=slot("boost", slack=20), glm=slot())
    state["models"]["ccds"]["reset_credit_expires"] = (NOW + timedelta(days=6)).isoformat()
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


def test_opendesign_is_not_an_automatic_candidate():
    assert "odds" not in purpose_picker.MODELS
    assert "odds" not in purpose_picker.DEEPSEEK
    for key in ("investigate", "impl_light", "impl_fixed"):
        rows = purpose_picker.PURPOSES[key].rows
        assert "odds" not in {name for row in rows for name in row}


@pytest.mark.parametrize("key", ["investigate", "impl_light", "impl_fixed"])
@pytest.mark.parametrize("verdict", ["stop", "reserve"])
def test_opendesign_is_never_auto_selected(key, verdict):
    deepseek = {name: slot(verdict) for name in purpose_picker.DEEPSEEK}
    state = snapshot(**deepseek, odds=slot("boost", slack=99))
    assert choose(key, state)[0] is None
    every = {name: slot(verdict) for name in ("swe2f", "hy4f", "ccds", "dsgo", "vercel",
                                              "fireworks", "devinds", "glm", "luna")}
    state = snapshot(**every, odds=slot("boost", slack=99))
    picked, reason = choose(key, state)
    if verdict == "stop":
        assert picked is None
    else:
        assert picked is None or picked["name"] != "odds"
    assert "odds" not in reason


@pytest.mark.parametrize("impl", [
    "odds", "opendesign", "opendesign-go", "odsr",
    "opendesign/deepseek-v4.1-flash-1214",
])
def test_opendesign_impl_excludes_deepseek_reviewers(impl):
    assert purpose_picker._identities({impl})[0] == {"deepseek"}
    state = snapshot(ccdsr=slot("boost"), dsgor=slot("boost"))
    picked, reason = choose("review_light", state, impl=impl)
    assert picked is None
    assert "ccdsr=実装と同系統・同社" in reason
    assert "dsgor=実装と同系統・同社" in reason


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


def test_helium_stays_the_light_review_fallback_with_its_parent_note():
    state = snapshot(terra=slot("stop"), ccdsr=slot("stop"), dsgor=slot("stop"),
                     helium=slot("boost"))
    picked, _ = choose("review_light", state, impl="codex,deepseek")
    assert picked["name"] == "helium"
    assert "範囲を狭めずに" in picked["prompt"]
    assert "--skip helium" in picked["parent_note"] and "rej=" in picked["parent_note"]
    assert choose("review_light", state, impl="codex,deepseek,google")[0] is None
    assert choose("review_light", state, impl="codex,deepseek", skip="helium")[0] is None
    # A Gemini parent keeps its own quota for the conversation.
    picked, reason = choose("review_light", state, impl="codex,deepseek", parent="gemini")
    assert picked is None and "helium=親の Gemini 枠を温存" in reason
    for fields in ({"verdict": "go"}, {"verdict": "boost", "reason": "burn"}):
        state["models"]["helium"].update(fields)
        assert choose("review_light", state, impl="codex,deepseek")[0] is None


def test_neon_is_the_second_choice_for_medium_reviews():
    # Sol / Sonnet stay preferred; Neon only substitutes when both are unusable.
    state = snapshot(solr=slot("boost", slack=5), sonnet=slot(), neon=slot("boost"))
    assert choose("review_medium", state, impl="deepseek")[0]["name"] == "solr"
    assert choose("review_medium", state, impl="deepseek", skip="solr")[0]["name"] == "sonnet"
    # Sol / Sonnet on reserve are unusable at tier 3, so a go Neon substitutes.
    reserved = snapshot(solr=slot("reserve"), sonnet=slot("reserve"), neon=slot("go"))
    assert choose("review_medium", reserved, impl="deepseek")[0]["name"] == "neon"
    state = snapshot(solr=slot("stop"), sonnet=slot("stop"), neon=slot("boost"))
    picked, _ = choose("review_medium", state, impl="claude,codex")
    assert picked["name"] == "neon"
    assert picked["cli"] == "~/.claude/bin/gemini-run --neon"
    assert picked["t3"] == {"providerInstanceId": "antigravity", "model": "gemini-4-neon",
                            "options": {"thought_level": "high"}}
    assert "範囲を狭めずに" not in picked["prompt"]
    assert "--skip helium" not in picked["parent_note"]
    # A Gemini parent may still run Neon on non-Gemini implementations.
    for parent in ("gemini", "claude"):
        assert choose("review_medium", state, impl="deepseek", parent=parent)[0]["name"] == "neon"
    # reserve / stop drop Neon, and so does a Gemini implementation.
    for verdict in ("reserve", "stop"):
        unusable = snapshot(solr=slot("stop"), sonnet=slot("stop"), neon=slot(verdict))
        picked, reason = choose("review_medium", unusable, impl="claude,codex")
        assert picked is None and f"neon={verdict}" in reason
    assert choose("review_medium", state, impl="claude,codex,google")[0] is None
    assert choose("review_medium", state, impl="claude,codex", skip="neon")[0] is None


@pytest.mark.parametrize("name, family", [
    ("hydrogen", "gemini"), ("gemini-4-hydrogen", "gemini"),
    ("claude-fable-5-2", "claude"), ("claude-haiku-5-5", "claude"),
])
def test_models_outside_the_ledger_still_have_a_family(name, family):
    assert purpose_picker._identities({name})[0] == {family}


def test_medium_and_production_cli_reasons():
    state = snapshot(sonnet=slot(), solr=slot(), opus=slot(), astra=slot())
    medium, _ = choose("review_medium", state, impl="claude")
    assert medium["name"] == "solr" and medium["cli"].endswith("--why 中")
    assert medium["prompt"].startswith("レビュー理由: 中\n")
    final, _ = choose("review_prod", state, impl="deepseek")
    assert final["name"] == "opus" and final["cli"].endswith("--opus --effort high --why 本番")
    assert final["t3"]["model"] == "claude-opus-5-6"
    # T3 would otherwise run Opus at its medium default.
    assert final["t3"]["options"] == {"effort": "high"}
    advice, _ = choose("consult", state, parent="codex")
    assert advice["name"] == "opus" and advice["cli"].endswith("--opus --effort high --why 相談")
    assert advice["t3"]["options"] == {"effort": "high"}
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


def test_each_prompt_carries_the_limits_its_role_needs():
    state = snapshot(dsgo=slot(), glm=slot(), sonnet=slot(), solr=slot(), dsgor=slot(),
                     opus=slot(), astra=slot())
    for key, purpose in purpose_picker.PURPOSES.items():
        picked, reason = choose(key, state, impl="human" if purpose.review else None)
        assert picked is not None, (key, reason)
        prompt, note = picked["prompt"], picked["parent_note"]
        for text in ("commit・push、", "本番 DB・公開・定期タスク・.env の操作", "パッケージの追加はしない"):
            assert text in prompt, (key, text)
        assert (".worker-memo" in prompt) is purpose.write, key
        assert (purpose_picker.RESEARCH in prompt) is (key == "investigate"), key
        assert "part-log" not in prompt, key
        assert ("part-log add" in note) is (purpose.write or purpose.review), key
        assert (purpose_picker.NOTE_FINAL_REVIEWER in note) is purpose.write, key
        assert (purpose_picker.NOTE_HARD_DESIGN in note) is (key == "review_prod"), key
        assert "--skip helium" not in note, key


def test_light_model_note_follows_the_selected_model_not_the_purpose():
    state = snapshot(sonnet=slot(), terra=slot("boost"), ccds=slot())
    note = purpose_picker.NOTE_LIGHT_MODEL
    assert note not in choose("impl_design", state)[0]["parent_note"]
    fallback, _ = choose("impl_design", state, skip="sonnet")
    assert fallback["name"] == "terra" and note in fallback["parent_note"]
    assert note in choose("impl_light", state)[0]["parent_note"]


def emit(state, capsys, *, reason="", **kwargs):
    args = argparse.Namespace(**({"group": "軽実装", "parent": "claude", "impl": None,
                                  "skip": None, "json": False} | kwargs))
    code = purpose_picker.emit(args, state, reason=reason, now=NOW)
    return (code, *capsys.readouterr())


def test_parent_note_is_printed_apart_from_the_worker_prompt(capsys):
    state = snapshot(ccds=slot())
    code, out, err = emit(state, capsys)
    lines = out.splitlines()
    assert (code, err, len(lines)) == (0, "", 5)
    assert lines[2].startswith("T3  ")
    assert lines[3].startswith("親へ（依頼文には貼らない）: ")
    assert lines[4].startswith("他の AI ワーカー")
    # Purposes without a note keep the four-line layout.
    assert len(emit(state, capsys, group="調査")[1].splitlines()) == 4
    payload = json.loads(emit(state, capsys, json=True)[1])
    assert set(payload) == {"name", "purpose", "reason", "cli", "t3", "prompt", "parent_note"}


def test_only_a_missing_candidate_points_the_parent_to_the_rules(capsys):
    empty = snapshot()
    code, out, err = emit(empty, capsys)
    assert (code, out) == (3, "")
    assert "候補なし" in err and "\n親へ: ~/.agent-rules/orchestration.md" in err
    code, out, err = emit(empty, capsys, json=True)
    assert (code, err) == (3, "") and set(json.loads(out)) == {"name", "reason"}
    for expected, state, kwargs in (
        (3, empty, {"group": "レビュー中"}),
        (3, empty, {"group": "相談", "parent": None}),
        (3, None, {"group": "調査", "reason": "status.json が古い"}),
        (2, empty, {"group": "調査", "parent": "unknown-ai"}),
        (2, empty, {"group": "未知の用途"}),
    ):
        code, out, err = emit(state, capsys, **kwargs)
        assert (code, out) == (expected, "") and err, kwargs
        assert "親へ" not in err, kwargs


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
