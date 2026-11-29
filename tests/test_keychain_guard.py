"""キーチェーン境界 (platform_support.security) の停止スイッチと失敗の冷却。

`QUOTA_CANVAS_DISABLE_KEYCHAIN` は security を起動する全経路 (Claude の読み出し・
keychain.read / write / delete 経由の Gemini・ローカル LLM) に効く必要がある。
そのため判定は security.run の 1 か所に置き、ここで境界そのものを試す。

冷却は項目 (service / account) ごと。1 つの provider の項目が失敗しても、別の
provider の項目や環境変数・CLI auth ファイルの経路は止めない。実キーチェーン・
実 security には触れず、subprocess.run だけを差し替える。
"""

from __future__ import annotations

import json
import subprocess
import types

import pytest

from quotacanvas import keychain
from quotacanvas.i18n import t
from quotacanvas.platform_support import security
from quotacanvas.providers import CredentialError, claude, gemini, glm, opencode

# conftest は実ログインを読ませないため gemini._read_entry を差し替える。
# 本物 (keychain.read を通る版) をここで覚えておき、必要なテストだけ戻す。
_REAL_GEMINI_READ = gemini._read_entry
_REAL_KEYCHAIN_READ = keychain.read  # conftest のラッパー (service 非対応) を外す

GLM_ITEM = (keychain.SERVICE, "glm")


class FakeClock:
    """security.time の差し替え (冷却は壁時計で数える)。"""

    def __init__(self, wall=1_000_000.0):
        self.wall = wall
        self.mono = 1000.0

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds


class SecurityStub:
    """subprocess.run の代わり。results を呼び出し順に返す (例外なら投げる)。"""

    def __init__(self, monkeypatch, *results):
        self.calls = []
        self.results = list(results)
        monkeypatch.setattr(security.subprocess, "run", self)

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        result = self.results[min(len(self.calls) - 1, len(self.results) - 1)]
        if isinstance(result, BaseException):
            raise result
        return result


def proc(returncode=0, stdout=""):
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr="")


def not_found():
    return proc(security.ITEM_NOT_FOUND)


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    security.note_success()
    monkeypatch.delenv(security.DISABLE_ENV, raising=False)


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(security, "time", fake)
    return fake


# ------------------------------------------------ security.run の一括ガード

@pytest.mark.parametrize("value", ["1", "true", "YES", "on", " 1 "])
def test_run_refuses_to_launch_while_disabled(monkeypatch, clock, value):
    stub = SecurityStub(monkeypatch, proc())
    monkeypatch.setenv(security.DISABLE_ENV, value)

    with pytest.raises(security.SecurityDisabled):
        security.run(["find-generic-password", "-s", "x", "-w"], timeout=1)

    assert stub.calls == []
    assert security.blocked_kind() is None


@pytest.mark.parametrize("value", ["0", "", "off", "no"])
def test_run_launches_when_switch_is_off(monkeypatch, clock, value):
    stub = SecurityStub(monkeypatch, proc(returncode=0, stdout="x\n"))
    monkeypatch.setenv(security.DISABLE_ENV, value)

    result = security.run(["find-generic-password", "-s", "x", "-w"], timeout=1)

    assert result.stdout == "x\n"
    assert stub.calls[0][0] == ["security", "find-generic-password", "-s", "x", "-w"]


# ------------------------------------------------------- 冷却の項目の決め方

def test_item_from_args_reads_service_and_account():
    """args から項目を読む。account の無い項目は service だけ。"""
    assert security.item_from_args(
        ["find-generic-password", "-a", "glm", "-s", "quota-canvas", "-w"]) == GLM_ITEM
    assert security.item_from_args(
        ["find-generic-password", "-s", "Claude Code-credentials", "-w"]) == (
            "Claude Code-credentials", None)
    assert security.item_from_args(["-i"]) is None  # 項目は標準入力の中


def test_run_cools_down_only_the_item_it_touched(monkeypatch, clock):
    """args から項目が分かるときは、その項目だけを冷やす。"""
    SecurityStub(monkeypatch, proc(returncode=51))

    security.run(["find-generic-password", "-a", "glm", "-s", "quota-canvas", "-w"],
                 timeout=1)

    assert security.blocked_kind(GLM_ITEM) == "failed"
    assert security.blocked_kind((keychain.SERVICE, "openrouter")) is None
    assert security.blocked_kind() is None  # 全体は止めない


def test_launch_failure_cools_down_every_item(monkeypatch, clock):
    """security バイナリ自体を起動できない失敗は、どの項目にも届かないので全体。"""
    stub = SecurityStub(monkeypatch, OSError("missing"))

    with pytest.raises(OSError):
        security.run(["find-generic-password", "-a", "glm", "-s", "quota-canvas", "-w"],
                     timeout=1)
    assert security.blocked_kind() == "unavailable"

    with pytest.raises(security.SecurityBlocked) as exc:
        security.run(["find-generic-password", "-a", "openrouter",
                      "-s", "quota-canvas", "-w"], timeout=1)
    assert exc.value.kind == "unavailable"
    assert len(stub.calls) == 1  # 2 回目は起動しない


# ------------------------------------------- keychain.read / write / delete

def test_keychain_operations_do_not_launch_security_while_disabled(monkeypatch, clock):
    """停止スイッチ中は security を起動しない。

    読み出しは None (呼び出し側は env / CLI auth へ進める)。書き込み・削除は
    利用者の明示的な操作なので失敗を返す。
    """
    stub = SecurityStub(monkeypatch, proc(stdout="secret"))
    monkeypatch.setenv(security.DISABLE_ENV, "1")

    assert keychain.read("glm") is None
    with pytest.raises(keychain.KeychainError) as write_error:
        keychain.write("glm", "secret")
    with pytest.raises(keychain.KeychainError) as delete_error:
        keychain.delete("glm")

    for error in (write_error, delete_error):
        assert str(error.value) == t("cli.keychain.disabled")
    assert stub.calls == []


def test_keychain_read_timeout_cools_down(monkeypatch, clock):
    stub = SecurityStub(monkeypatch, subprocess.TimeoutExpired("security", 15),
                        not_found())

    with pytest.raises(keychain.KeychainError) as exc:
        keychain.read("glm")
    assert str(exc.value) == t("cli.keychain.timeout")
    assert security.blocked_kind(GLM_ITEM) == "timeout"
    assert security.blocked_kind() is None  # 別の項目は止めない
    assert len(stub.calls) == 1

    # 冷却中は起動せず、値なしとして次の候補 (env など) へ進める
    assert keychain.read("glm") is None
    assert len(stub.calls) == 1

    # 壁時計で 6 時間たてば 1 回だけ試し直す
    clock.advance(security.FAILURE_COOLDOWN + 1.0)
    assert keychain.read("glm") is None  # 項目なし (rc 44)
    assert len(stub.calls) == 2


@pytest.mark.parametrize("returncode", [1, 51, 128])
def test_keychain_read_failure_cools_down(monkeypatch, clock, returncode):
    stub = SecurityStub(monkeypatch, proc(returncode=returncode), not_found())

    with pytest.raises(keychain.KeychainError) as exc:
        keychain.read("glm")
    assert str(exc.value) == t("cli.keychain.read_failed", rc=returncode)
    assert security.blocked_kind(GLM_ITEM) == "failed"

    # 同じ項目は冷却中なので起動しない (値なし = fallback 可)
    assert keychain.read("glm") is None
    assert len(stub.calls) == 1

    # 別の provider の項目は止められていない
    assert keychain.read("local:test-server") is None
    assert len(stub.calls) == 2
    assert security.blocked_kind((keychain.SERVICE, "local:test-server")) is None


def test_keychain_missing_item_is_not_cooled_down(monkeypatch, clock):
    stub = SecurityStub(monkeypatch, not_found(), not_found())

    assert keychain.read("glm") is None
    assert keychain.read("glm") is None

    assert len(stub.calls) == 2
    assert security.blocked_kind(GLM_ITEM) is None


def test_keychain_write_failure_cools_down(monkeypatch, clock):
    """security -i (書き込み) の失敗も冷却に入り、同じ項目の読み出しは起動しない。

    削除は利用者の明示的な操作なので、読み出しの冷却では止めない。
    """
    stub = SecurityStub(monkeypatch, proc(returncode=1), not_found())

    with pytest.raises(keychain.KeychainError) as exc:
        keychain.write("glm", "secret")
    assert str(exc.value) == t("cli.keychain.write_failed", rc=1)
    assert security.blocked_kind(GLM_ITEM) == "failed"

    assert keychain.read("glm") is None  # 冷却中の読み出しは起動しない
    assert len(stub.calls) == 1

    assert keychain.delete("glm") is False  # 明示的な削除は冷却中でも試す
    assert len(stub.calls) == 2
    assert stub.calls[1][0] == [
        "security", "delete-generic-password", "-a", "glm", "-s", "quota-canvas"]


# ------------------------------------- 冷却の解除 (note_success) と秘密の扱い

def test_note_success_clears_timeout_cooldown(monkeypatch, clock):
    security.note_failure("timeout")
    assert security.blocked_kind() == "timeout"

    security.note_success()
    assert security.blocked_kind() is None
    assert security._cooldowns == {}


def test_item_success_does_not_clear_another_items_cooldown(monkeypatch, clock):
    """1 つの項目が通っても、まだ失敗している別の項目は冷えたままにする。"""
    security.note_failure("timeout", GLM_ITEM)
    security.note_success((keychain.SERVICE, "opencode"))

    assert security.blocked_kind(GLM_ITEM) == "timeout"


def test_cooldown_state_never_holds_secret_output(monkeypatch, clock):
    """冷却に残すのは失敗の種類だけで、security の出力 (秘密) は持たない。"""
    SecurityStub(monkeypatch, proc(returncode=51, stdout="super-secret"))
    with pytest.raises(keychain.KeychainError):
        keychain.read("glm")

    assert security._cooldowns[GLM_ITEM] == (
        clock.wall + security.FAILURE_COOLDOWN, "failed")
    assert "super-secret" not in repr(security.__dict__)


# ---------------------------------------------- Gemini (antigravity) 経路

def test_gemini_antigravity_entry_does_not_launch_security_while_disabled(
        monkeypatch, clock):
    """停止スイッチ中は gemini/antigravity の読み出しでも security を起動しない。"""
    monkeypatch.setattr(gemini, "_read_entry", _REAL_GEMINI_READ)
    monkeypatch.setattr(keychain, "read", _REAL_KEYCHAIN_READ)
    stub = SecurityStub(monkeypatch, proc(stdout="go-keyring-base64:e30="))
    monkeypatch.setenv(security.DISABLE_ENV, "1")

    with pytest.raises(CredentialError) as exc:
        gemini._read_entry()

    # Keychain だけが頼りの経路は、これまでどおり認証情報なしに見える
    assert str(exc.value) == t("providers.no_credentials")
    assert stub.calls == []


def test_claude_failure_does_not_block_gemini_read(monkeypatch, clock):
    """Claude の項目の失敗は、Gemini の項目 (別 service) を止めない。"""
    monkeypatch.setattr(gemini, "_read_entry", _REAL_GEMINI_READ)
    monkeypatch.setattr(keychain, "read", _REAL_KEYCHAIN_READ)
    stub = SecurityStub(monkeypatch, proc(returncode=51), not_found())

    with pytest.raises(claude.CredentialError):
        claude.read_claude_credentials()
    assert len(stub.calls) == 1

    with pytest.raises(CredentialError) as exc:
        gemini._read_entry()
    assert str(exc.value) == t("providers.no_credentials")
    assert len(stub.calls) == 2  # Gemini は冷却されておらず、読みに行けた


# ----------------------- 別 provider の env / CLI auth fallback を止めない

def test_claude_failure_does_not_block_other_provider_env_key(monkeypatch, clock):
    """Claude のキー読み取り失敗 1 回で、GLM の env key まで使えなくしない。"""
    monkeypatch.setattr(keychain, "read", _REAL_KEYCHAIN_READ)
    stub = SecurityStub(monkeypatch, proc(returncode=51), not_found())
    monkeypatch.setenv("ZAI_API_KEY", "dummy-zai-key")

    with pytest.raises(claude.CredentialError):
        claude.read_claude_credentials()
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) == "failed"

    key, source = glm.locate_glm_key()
    assert key == "dummy-zai-key"
    assert source == t("providers.detect.glm_env")
    assert len(stub.calls) == 2  # GLM の項目は冷却されておらず、読みに行けた
    assert stub.calls[1][0] == [
        "security", "find-generic-password", "-a", "glm", "-s", "quota-canvas", "-w"]
    assert security.blocked_kind(GLM_ITEM) is None


def test_same_provider_failure_uses_env_fallback(monkeypatch, clock):
    """GLM の項目が失敗して冷却中でも、GLM は env key で取得を続けられる。"""
    monkeypatch.setattr(keychain, "read", _REAL_KEYCHAIN_READ)
    stub = SecurityStub(monkeypatch, proc(returncode=51), not_found())
    monkeypatch.setenv("ZAI_API_KEY", "dummy-zai-key")

    with pytest.raises(keychain.KeychainError):
        keychain.read("glm")
    assert security.blocked_kind(GLM_ITEM) == "failed"

    key, source = glm.locate_glm_key()
    assert key == "dummy-zai-key"
    assert source == t("providers.detect.glm_env")
    assert len(stub.calls) == 1  # 冷却中の項目は起動しない


def test_disable_switch_falls_back_to_env_key(monkeypatch, clock):
    """停止スイッチ中でも、env var で動ける provider は失敗にしない。"""
    monkeypatch.setattr(keychain, "read", _REAL_KEYCHAIN_READ)
    stub = SecurityStub(monkeypatch, proc(stdout="keychain-key"))
    monkeypatch.setenv(security.DISABLE_ENV, "1")
    monkeypatch.setenv("ZAI_API_KEY", "dummy-zai-key")

    key, source = glm.locate_glm_key()

    assert key == "dummy-zai-key"
    assert source == t("providers.detect.glm_env")
    assert stub.calls == []


def test_disable_switch_falls_back_to_cli_auth_file(monkeypatch, clock, tmp_path):
    """停止スイッチ中でも、CLI の auth ファイルで動ける provider は失敗にしない。"""
    monkeypatch.setattr(keychain, "read", _REAL_KEYCHAIN_READ)
    stub = SecurityStub(monkeypatch, proc(stdout="keychain-key"))
    monkeypatch.setenv(security.DISABLE_ENV, "1")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    auth = tmp_path / "opencode-auth.json"
    auth.write_text(json.dumps({"opencode-go": {"key": "dummy-cli-key"}}),
                    encoding="utf-8")
    monkeypatch.setattr(opencode, "_auth_file", lambda: auth)

    key, source = opencode.locate_opencode_key()

    assert key == "dummy-cli-key"
    assert source == t("providers.detect.opencode_auth")
    assert stub.calls == []
