"""Purpose routing policy from orchestration.md. Also runs standalone on Python 3.9."""

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta


COMMON = (
    "他の AI ワーカー（*-run・claude -p・delegate_task・orca agent launch 等）は呼ばず、自分で作業する。"
    "担当外は編集しない。commit・push、本番 DB・公開・定期タスク・.env の操作、パッケージの追加はしない。"
    "コマンド出力は 1 回 80 行まで。"
)
MEMO = (
    "作業メモ .worker-memo/<部品名>.md を区切りごとに 20 行程度で更新する。"
    "Git リポジトリでは親が起動前にこのメモを .git/info/exclude に追加する。"
)
CHECKS = (
    "テスト・lint・build・構文チェックは ~/.claude/bin/check-run [--cd フォルダ] -- <コマンド> で実行し、"
    "pytest などを直接実行しない。失敗の中身が要るときだけ、1 行目の log= のファイルから必要な範囲を読む。"
)
REVIEW = (
    "統合差分・テスト結果・要件と確認点を使い、差分と直接の呼び出し元 5 ファイルまでを読み取る。"
    "テストは再実行せず、40 行まで。指摘は必須（再現条件と実害）／任意／既存に分類する。"
)
RESEARCH = (
    "原因や仕組みを調べる依頼では、最初に見つけた説明で止めない。"
    "調べた範囲と調べていない範囲、その現象を起こしうる経路（除外したものは根拠も）、"
    "主な原因を除いても同じことが起きる条件があるかを報告に書く。"
)
CONSULT = (
    "相談では、渡された問い・選択肢・根拠の場所を自分で読み、親の案に合わせず、"
    "推奨と理由、親が見落としている点、反対の立場からの懸念を 30 行以内で返す。"
)

# Notes for the calling agent only. They must never reach the worker prompt.
NOTE_LIGHT_MODEL = (
    "依頼文に対象ファイルと check-run の確認コマンドまで書く。"
    "設計が原因の必須指摘が出たら、同じモデルで 2 周目を回さず sonnet か sol へ引き取る。"
    "解けなかったときに、同じ系統の別枠（ccds と dsgo など）へ移さない。"
)
NOTE_FINAL_REVIEWER = (
    "本番・認証・決済・データ削除・設計の難所に触れるなら、Claude 系と Codex 系の両方を"
    "実装や手直しに関わらせない（親の直接修正も数える。最終確認の担当がいなくなる）。"
)
NOTE_AFTER_REVIEW = "必須の指摘を直したら check-run を通し直し、直した系統も実装に数える。"
NOTE_HARD_DESIGN = "本番ではなく設計の難所の確認なら、--why とレビュー理由を「難」に替える。"
NOTE_HELIUM = (
    "差分が 1 つの機能に収まるかを先に確かめ、収まらなければ --skip helium で次点を聞く。"
    "part-log の --note に rej=退けた指摘/全指摘 も書く。"
)
NOTE_PART_LOG = "commit したときか断念したときに、~/.claude/bin/part-log add で 1 行残す。"
NOTE_NO_CANDIDATE = (
    "~/.agent-rules/orchestration.md の「残量と実行時間で選ぶ」と「独立レビューとエスカレーション」を読む。"
    "本番の最終確認と相談で別の会社の候補が無ければ、ユーザーに伝える。"
)


@dataclass(frozen=True)
class Model:
    family: str
    company: str
    tier: int
    cli: str
    provider: str
    model: str
    options: dict


MODELS = {
    "glm": Model("glm", "zai", 1, "glm-run --flash",
                 "zai-coding-plan", "glm-5.3-flash", {}),
    "swe2f": Model("swe2", "cognition", 1, "devin-run --flash",
                   "devin-pro", "swe-2-flash-medium",
                   {"speed": "standard", "thought_level": "medium"}),
    "hy4f": Model("hy4", "tencent", 1, "opencode-run --hy4", "", "", {}),
    "luna": Model("codex", "openai", 1, "codex-run --luna",
                  "codex", "gpt-6-luna", {}),
    "terra": Model("codex", "openai", 2, "codex-run --model gpt-6.1-terra --effort high",
                   "codex", "gpt-6.1-terra", {"reasoningEffort": "high"}),
    "ccds": Model("deepseek", "deepseek", 2, "cmd-run --ds",
                  "command-code-go", "deepseek/deepseek-v4.1-flash", {"effort": "high"}),
    "dsgo": Model("deepseek", "deepseek", 2, "opencode-run --go",
                  "opencode", "opencode-go/deepseek-v4.1-flash", {"variant": "high"}),
    "vercel": Model("deepseek", "deepseek", 2, "",
                    "vercel-deepseek", "vercel-deepseek/deepseek/deepseek-v4.1-flash-1214", {"variant": "high"}),
    "fireworks": Model("deepseek", "deepseek", 2, "",
                       "fireworks-deepseek",
                       "fireworks-deepseek/accounts/fireworks/models/deepseek-v4p1-flash-1214",
                       {"variant": "high"}),
    "odds": Model("deepseek", "deepseek", 2, "opencode-run --od",
                  "opendesign-go", "opendesign/deepseek-v4.1-flash-1214", {"variant": "high"}),
    "sonnet": Model("claude", "anthropic", 3, "claude-run --sonnet --effort high",
                    "claudeAgent", "claude-sonnet-5-6", {"effort": "high"}),
    "sol": Model("codex", "openai", 3, "codex-run --model gpt-6.2-sol --effort high",
                 "codex", "gpt-6.2-sol", {"reasoningEffort": "high"}),
    "helium": Model("gemini", "google", 3, "gemini-run --helium --effort high",
                    "antigravity", "gemini-helium", {"thought_level": "high"}),
    "opus": Model("claude", "anthropic", 4, "claude-run --opus --effort high",
                  "claudeAgent", "claude-opus-5-6", {"effort": "high"}),
    "astra": Model("codex", "openai", 4, "codex-run --model gpt-6.3-astra --effort high",
                   "codex", "gpt-6.3-astra", {"reasoningEffort": "high"}),
}
for alias, original in {"ccdsr": "ccds", "dsgor": "dsgo", "solr": "sol"}.items():
    MODELS[alias] = MODELS[original]

# Model provider and family describe who made the model, independent of its host.
IDENTITIES = {
    "claudeagent": "claude", "haiku": "claude", "fable": "claude", "opusimpl": "claude",
    "anthropic": "claude", "agclaude": "claude",
    "claude-opus-5-5": "claude", "claude-sonnet-5-5": "claude",
    "claude-fable-5-2": "claude", "claude-haiku-5-5": "claude",
    "openai": "codex", "solr": "codex",
    "google": "gemini", "antigravity": "gemini", "neon": "gemini", "carbon": "gemini",
    "hydrogen": "gemini", "gemini-4-neon": "gemini", "gemini-4-carbon": "gemini",
    "gemini-4-hydrogen": "gemini",
    "commandcode": "deepseek", "command-code": "deepseek", "pi": "deepseek",
    "opencode-go": "deepseek", "opendesign": "deepseek", "dsr": "deepseek", "odsr": "deepseek",
    "gx10": "deepseek", "gx10/deepseek-v4.1-flash-1017": "deepseek",
    "devin": "swe2", "cognition": "swe2", "swe2r": "swe2", "swe21l": "swe2", "swe2l": "swe2",
    "swe-2-1-medium": "swe2", "swe-2-high": "swe2",
    "zai": "glm", "z.ai": "glm", "glm54": "glm", "glm54r": "glm", "glm-5.4": "glm",
    "tencent": "hy4", "human": "human",
}
COMPANIES = {m.family: m.company for m in MODELS.values()}
COMPANIES["human"] = "human"
for name, model in MODELS.items():
    IDENTITIES[name] = model.family
    if model.model:
        IDENTITIES[model.model.lower()] = model.family
    if model.provider and model.provider != "opencode":
        IDENTITIES[model.provider.lower()] = model.family
IDENTITIES.update({family: family for family in COMPANIES})


@dataclass(frozen=True)
class Purpose:
    label: str
    # Earlier rows are always preferred among eligible models. A Tier 1/2
    # burn or expiring reset credit only reorders models inside one row, so
    # a weaker model never outranks the row above it just to use up quota.
    rows: tuple
    write: bool = False
    review: bool = False
    why: str = ""
    volume: bool = False
    scope: str = ""


DEEPSEEK = (("ccds", "dsgo", "vercel", "fireworks"), ("odds",))
PURPOSES = {
    # Free SWE-2 Flash first, then DeepSeek, which answers faster than GLM (measured 2027-01-01).
    # OpenDesign comes last because production CLIs share it.
    "investigate": Purpose("調査", (("swe2f",), DEEPSEEK[0], ("glm",), ("luna",), DEEPSEEK[1]), volume=True,
                           scope="短い確認・ログ要点・読解・原因調査"),
    "impl_light": Purpose("軽実装", DEEPSEEK, write=True, volume=True, scope="局所的な軽実装"),
    "impl_fixed": Purpose("中実装・仕様固定", DEEPSEEK, write=True, volume=True,
                          scope="親が対象・方針・検証コマンドを確定済み"),
    "impl_design": Purpose("中実装・設計あり", (("sonnet", "sol"), ("terra",)), write=True,
                           scope="設計判断を伴う中規模実装"),
    "impl_hard": Purpose("難実装", (("sonnet", "sol"),), write=True, scope="複雑な設計・重要機能の実装"),
    "review_doc": Purpose("レビュー文書", (("swe2f", "glm"),), review=True, scope="文書・設定の独立レビュー"),
    "review_light": Purpose("レビュー軽", (("terra", "ccdsr", "dsgor"), ("helium",)),
                            review=True, why="代役", scope="局所的な軽コードの独立レビュー"),
    # review_mid is reserved for the legacy preference group.
    "review_medium": Purpose("レビュー中", (("solr", "sonnet"), ("helium",)),
                             review=True, why="中", scope="中規模の非本番コードの独立レビュー"),
    "review_prod": Purpose("レビュー本番", (("opus",), ("astra",)), review=True, why="本番",
                           scope="本番・認証・決済・データ削除・設計の難所の独立レビュー"),
    "consult": Purpose("相談", (("opus", "astra"),), why="相談", scope="難しい設計の読み取り専用相談"),
}
ALIASES = {key: key for key in PURPOSES}
ALIASES.update({purpose.label: key for key, purpose in PURPOSES.items()})
ALIASES.update({"research": "investigate", "中実装仕様固定": "impl_fixed",
                "中実装設計あり": "impl_design", "review_production": "review_prod"})

# Equivalent groups also supply their configured tie-break order. Read-only
# DeepSeek aliases share the slots of their editing counterparts.
PREFER_GROUPS = {
    "impl_light": "deepseek", "impl_fixed": "deepseek", "review_light": "deepseek",
    "review_medium": "review_mid",
}
PREFER_ALIASES = {"ccdsr": "ccds", "dsgor": "dsgo"}
RANK = {"reserve": 1, "go": 2, "boost": 3}


def add_arguments(parser):
    selector = parser.add_mutually_exclusive_group(required=True)
    selector.add_argument("group", nargs="?", metavar="用途|グループ")
    selector.add_argument("--list", action="store_true", help="用途・英字別名・説明を一覧表示")
    parser.add_argument("--parent", metavar="系統", help="親の AI 系統")
    parser.add_argument("--impl", metavar="系統,...", help="実装に関わった全 AI 系統（人のみは human）")
    parser.add_argument("--skip", metavar="名前,...", help="起動に失敗した担当名")
    parser.add_argument("--json", action="store_true", help="用途の選定結果を JSON で出力")


def _csv(value):
    return {item.strip().lower() for item in (value or "").split(",") if item.strip()}


def _identities(names):
    unknown = names - IDENTITIES.keys()
    if unknown:
        raise ValueError("系統を特定できません（%s）。モデル名か系統名を指定してください" %
                         ", ".join(sorted(unknown)))
    families = {IDENTITIES[name] for name in names}
    return families, {COMPANIES[family] for family in families}


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        value = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return value if value.tzinfo is not None else value.astimezone()
    except ValueError:
        return None


def _timestamp(value):
    return value.timestamp() if value is not None else math.inf


def _active_burn(value, now):
    if value == "until_reset":
        return True
    until = _time(value)
    return until is not None and until > now


def _exclude(name, state, skip, key, parent_companies, implemented, now):
    model = MODELS[name]
    purpose = PURPOSES[key]
    if name in skip:
        return "--skip"
    families, companies = implemented
    if purpose.review and (model.family in families or model.company in companies):
        return "実装と同系統・同社"
    if key == "consult" and model.company in parent_companies:
        return "親と同じ会社"
    if name == "helium" and model.company in parent_companies:
        return "親の Gemini 枠を温存"
    if model.company in parent_companies and purpose.volume and model.tier >= 3:
        return "親の上位枠を温存"
    slots = state["models"]
    if name not in slots:
        return "台帳に無いか無効"
    slot = slots[name]
    verdict = slot.get("verdict", "unknown")
    if verdict not in RANK:
        return {"stop": "stop", "unknown": "判定不能"}.get(verdict, "判定不能")
    if slot.get("burn_until") and not _active_burn(slot["burn_until"], now):
        return "使い切り期限切れのため更新待ち"
    if purpose.write and slot.get("edit") is not True:
        return "台帳で編集不可"
    if verdict == "reserve" and (not parent_companies or model.company in parent_companies or model.tier == 3
                                 or model.family in ("deepseek", "glm")):
        return "reserve"
    if name in ("helium", "odds") and (verdict != "boost" or slot.get("reason") == "burn"):
        return "boost 限定"
    if name == "luna" and verdict != "boost" and not slot.get("burn_until"):
        return "Codex の boost／使い切り限定"
    if name == "terra" and not (slot.get("burn_until") or verdict == "boost"
                                or (slot.get("slack") or 0) > 0):
        return "Codex の余りなし"
    if name == "odds":
        # A free GX10 slot must not hold OpenDesign back: pick never returns GX10.
        for other in ("ccds", "dsgo"):
            if other in skip:
                continue
            other_slot = slots.get(other, {})
            if other_slot.get("verdict") not in ("reserve", "stop"):
                return "Command Code Go・OpenCode Go の停止／保留を確認できない"
    return ""


def _priority(model, slot, now):
    if model.tier >= 3:
        return 0, ""
    if _active_burn(slot.get("burn_until"), now):
        return 2, "使い切り指定"
    expires = _time(slot.get("reset_credit_expires"))
    if expires is not None and now < expires <= now + timedelta(days=7):
        return 1, "リセット権の期限間近"
    return 0, ""


def _parent_note(key, name):
    """What the calling agent must do. Research and consultation need nothing extra."""
    purpose = PURPOSES[key]
    notes = []
    if purpose.write:
        if MODELS[name].tier <= 2:
            notes.append(NOTE_LIGHT_MODEL)
        notes.append(NOTE_FINAL_REVIEWER)
    if purpose.review:
        notes.append(NOTE_AFTER_REVIEW)
        if key == "review_prod":
            notes.append(NOTE_HARD_DESIGN)
        if name == "helium":
            notes.append(NOTE_HELIUM)
    if notes:
        notes.append(NOTE_PART_LOG)
    return "".join(notes)


def choose(key, args, state, now):
    purpose = PURPOSES[key]
    parents, parent_companies = _identities(_csv(args.parent))
    if len(parents) > 1:
        raise ValueError("--parent には親の系統を 1 つ指定してください")
    if key == "consult" and not parents:
        return None, "別の会社に聞くため --parent に自分の系統を指定してください"
    impl_names = _csv(args.impl)
    implemented = _identities(impl_names)
    if purpose.review and not impl_names:
        return None, "独立性を確認するため --impl に実装した全系統を指定してください"
    skip = _csv(args.skip)
    slots = state["models"]
    prefer = state["prefer"].get(PREFER_GROUPS.get(key), [])
    excluded = []
    options = []
    for row, names in enumerate(purpose.rows):
        for i, name in enumerate(names):
            why = _exclude(name, state, skip, key, parent_companies, implemented, now)
            if why:
                excluded.append(f"{name}={why}")
                continue
            model, slot = MODELS[name], slots[name]
            priority, label = _priority(model, slot, now)
            slack = slot.get("slack")
            verdict = slot["verdict"]
            base_name = PREFER_ALIASES.get(name, name)
            order = prefer.index(base_name) if base_name in prefer else len(prefer) + i
            # Equivalent groups keep the existing verdict/slack/reset order.
            # Elsewhere prepaid slack is compared before verdict.
            quota_rank = -RANK[verdict]
            spare_rank = (slack is None, -(slack or 0))
            metrics = ((quota_rank, *spare_rank) if PREFER_GROUPS.get(key)
                       else (*spare_rank, quota_rank))
            prefer_other = (
                "anthropic" in parent_companies and model.company == "anthropic"
                and key in ("impl_design", "impl_hard")
            )
            rank = (row, -priority, prefer_other, *metrics,
                    _timestamp(_time(slot.get("resets_at"))), order)
            options.append((rank, name, label))
    if not options:
        return None, "候補なし（%s）" % "、".join(excluded)
    _, name, priority_label = min(options)
    slot, model = slots[name], MODELS[name]
    why = purpose.why if model.tier >= 3 else ""
    if name == "astra" and key == "review_prod" and impl_names & {
            "opus", "opusimpl", "claude-opus-5-5", "claude-opus-5-6"}:
        why = "opus実装"
    cli = None
    if model.cli:
        cli = "~/.claude/bin/" + model.cli
        if purpose.write:
            cli += " --write"
        if why and model.family in ("claude", "codex"):
            cli += " --why " + why
    prompt = COMMON
    if purpose.write:
        prompt += MEMO + CHECKS
    else:
        prompt += "読み取り専用で作業する。"
    if key == "investigate":
        prompt += RESEARCH
    if purpose.review:
        prompt += REVIEW
    if key == "consult":
        prompt += CONSULT
    if name == "helium":
        prompt += ("依頼された 1 つの機能の差分を確認する。別の機能の差分が混ざっていたら、"
                   "範囲を狭めずに、その旨を報告の先頭に書く。")
    if why:
        prompt = f"レビュー理由: {why}\n" + prompt
    reason = [purpose.scope, slot["verdict"]]
    if slot.get("slack") is not None:
        reason.append("余り%+d" % slot["slack"])
    if priority_label:
        reason.append(priority_label)
    if slot.get("reason") == "credits":
        reason.append("クレジット使用")
    t3 = {"providerInstanceId": model.provider, "model": model.model,
          "options": model.options} if model.provider else None
    return {"name": name, "purpose": purpose.label, "reason": "・".join(reason),
            "cli": cli, "t3": t3, "prompt": prompt, "parent_note": _parent_note(key, name)}, ""


def _emit_catalog(args, error=None):
    purposes = [{"name": purpose.label, "alias": key, "description": purpose.scope}
                for key, purpose in PURPOSES.items()]
    if getattr(args, "json", False):
        payload = {"purposes": purposes}
        if error:
            payload.update(name=None, reason=error)
        print(json.dumps(payload, ensure_ascii=False))
    else:
        out = sys.stderr if error else sys.stdout
        if error:
            print("quota-gate pick  " + error, file=out)
        for purpose in purposes:
            print("{name}\t{alias}\t{description}".format(**purpose), file=out)
    return 2 if error else 0


def emit(args, state=None, reason="", now=None):
    if getattr(args, "list", False):
        return _emit_catalog(args)
    key = ALIASES.get(args.group)
    if key is None:
        return _emit_catalog(args, error="未定義の用途・グループ")
    if state is None:
        code, result = 3, None
    else:
        try:
            result, reason = choose(key, args, state, now or datetime.now().astimezone())
            code = 0 if result else 3
        except ValueError as exc:
            code, result, reason = 2, None, str(exc)
    if args.json:
        print(json.dumps(result or {"name": None, "reason": reason}, ensure_ascii=False))
    elif result:
        print(f"{result['name']}  {result['reason']}")
        print(result["cli"] or "T3 専用")
        print("T3  " + (json.dumps(result["t3"], ensure_ascii=False) if result["t3"] else "CLI 専用"))
        if result["parent_note"]:
            print("親へ（依頼文には貼らない）: " + result["parent_note"])
        print(result["prompt"])
    else:
        print("quota-gate pick  " + reason, file=sys.stderr)
        # Other failures (bad arguments, missing or stale status) need a different fix.
        if reason.startswith("候補なし"):
            print("親へ: " + NOTE_NO_CANDIDATE, file=sys.stderr)
    return code


def lite_main(argv, routing, reason):
    parser = argparse.ArgumentParser(prog="quota-gate pick", allow_abbrev=False)
    add_arguments(parser)
    args = parser.parse_args(argv)
    state = (routing or {}).get("purpose_pick")
    if not isinstance(state, dict) or state.get("version") != 1:
        return emit(args, reason=reason or "status.json に用途別の判定がありません")
    try:
        return emit(args, state)
    except (AttributeError, KeyError, TypeError, OverflowError):
        return emit(args, reason="status.json の用途別の判定が壊れています")
