"""Claude のキーチェーン読み出し: 停止スイッチと失敗の冷却のテスト。

security コマンドの起動 (security.subprocess.run)・HTTP 取得・claude CLI の探索は
すべてモックし、実キーチェーン・実 security・実ネットワーク・実 claude には
絶対に触れない。判定と冷却は platform_support.security が持つので、本物の
security.run を通したうえで、その下の subprocess.run だけを差し替える。
冷却は壁時計 (time.time) で数える (macOS のスリープ中も進む)。
"""

from __future__ import annotations

import json
import subprocess
import types
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas.i18n import t
from quotacanvas.platform_support import security
from quotacanvas.providers import claude

NOW = datetime(2030, 1, 10, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    """time モジュールの差し替え。sleep は待たずに記録するだけ。

    wall は time.time()、mono は time.monotonic() が返す値。sleep_suspend は
    「macOS がスリープした」状態 (壁時計だけが進み、monotonic は止まる) を作る。
    """

    def __init__(self, wall=1_000_000.0, mono=1000.0):
        self.wall = wall
        self.mono = mono
        self.sleeps = []

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds

    def sleep_suspend(self, seconds):
        self.wall += seconds  # スリープ中に monotonic は進まない


class SecurityStub:
    """subprocess.run の代わり (security コマンドの起動だけを吸収する)。

    results を呼び出し順に返す (例外なら投げる。callable なら呼んだ結果を返す)。
    足りなくなったら最後の要素を使い回す。calls に (args, kwargs) を記録する。
    """

    def __init__(self, monkeypatch, *results):
        self.calls = []
        self.results = list(results)
        monkeypatch.setattr(security.subprocess, "run", self)

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        result = self.results[min(len(self.calls) - 1, len(self.results) - 1)]
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return result()
        return result


def payload(token="dummy-token", expires_in=3600):
    """security が返す Claude Code-credentials の JSON (ダミー値のみ)。"""
    expires = NOW + timedelta(seconds=expires_in)
    return types.SimpleNamespace(returncode=0, stdout=json.dumps({
        "claudeAiOauth": {
            "accessToken": token,
            "subscriptionType": "max",
            "expiresAt": int(expires.timestamp() * 1000),
        },
    }))


def not_found():
    """項目が無いときの security の終了コード (errSecItemNotFound)。"""
    return types.SimpleNamespace(returncode=security.ITEM_NOT_FOUND, stdout="")


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    """冷却などのモジュール状態と環境変数をテストごとに戻す。"""
    security.note_success()
    for name, value in (("_last_expiry", None), ("_soon_retries", 0),
                        ("_refresh_mode", None), ("_refresh_thread", None),
                        ("_refresh_started_at", None), ("_cooldown_until", None),
                        ("_last_not_found", None), ("_child", None),
                        ("_status_child", None)):
        monkeypatch.setattr(claude, name, value)
    monkeypatch.delenv(claude.KEYCHAIN_DISABLE_ENV, raising=False)


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(claude, "time", fake)
    monkeypatch.setattr(security, "time", fake)
    return fake


# ------------------------------------------------------- 停止スイッチ

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " 1 "])
def test_disable_switch_never_calls_security(monkeypatch, clock, value):
    """停止スイッチ中は security を 1 回も起動せず、読み取り不可として失敗する。"""
    monkeypatch.setenv(claude.KEYCHAIN_DISABLE_ENV, value)
    stub = SecurityStub(monkeypatch, payload())

    with pytest.raises(claude.CredentialError) as exc:
        claude.read_claude_credentials()

    assert str(exc.value) == t("providers.keychain_unavailable")
    assert stub.calls == []
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None  # 失敗の冷却にも入らない


def test_disable_switch_makes_detect_undetected(monkeypatch, clock):
    stub = SecurityStub(monkeypatch, payload())
    monkeypatch.setenv(claude.KEYCHAIN_DISABLE_ENV, "1")

    detection = claude.detect()

    assert detection.detected is False
    assert detection.error == t("providers.keychain_unavailable")
    assert stub.calls == []


def test_disable_switch_fails_fetch_without_network(monkeypatch, clock):
    """fetch も資格情報の読み出しで止まり、HTTP へは進まない。"""
    monkeypatch.setenv(claude.KEYCHAIN_DISABLE_ENV, "1")
    stub = SecurityStub(monkeypatch, payload())
    monkeypatch.setattr(claude, "http_get_json",
                        lambda *a, **k: pytest.fail("HTTP を呼んではいけない"))

    with pytest.raises(claude.CredentialError) as exc:
        claude.fetch(NOW)

    assert str(exc.value) == t("providers.keychain_unavailable")
    assert stub.calls == []


@pytest.mark.parametrize("value", ["0", "", "off", "no"])
def test_non_switch_values_still_read_the_keychain(monkeypatch, clock, value):
    monkeypatch.setenv(claude.KEYCHAIN_DISABLE_ENV, value)
    stub = SecurityStub(monkeypatch, payload())

    token, subscription = claude.read_claude_credentials()

    assert (token, subscription) == ("dummy-token", "max")
    assert len(stub.calls) == 1
    assert stub.calls[0][0] == [
        "security", "find-generic-password", "-s", "Claude Code-credentials", "-w"]
    assert stub.calls[0][1]["timeout"] == claude.TIMEOUT


# ----------------------------------------------------------- 失敗の冷却

def test_timeout_cools_down_for_six_hours_then_retries(monkeypatch, clock):
    stub = SecurityStub(monkeypatch, subprocess.TimeoutExpired("security", 15),
                        payload())

    with pytest.raises(claude.CredentialError, match="timeout"):
        claude.read_claude_credentials()
    assert len(stub.calls) == 1
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) == "timeout"
    assert security._cooldowns[claude.KEYCHAIN_ITEM][0] == (
        clock.wall + security.FAILURE_COOLDOWN)
    assert security.FAILURE_COOLDOWN >= 6 * 60 * 60

    # 冷却中は security を起動せず、同じ「timeout」で失敗する
    clock.advance(security.FAILURE_COOLDOWN - 1.0)
    with pytest.raises(claude.CredentialError, match="timeout"):
        claude.read_claude_credentials()
    assert len(stub.calls) == 1

    # 冷却が明けたら 1 回だけ試し直す
    clock.advance(2.0)
    assert claude.read_claude_credentials() == ("dummy-token", "max")
    assert len(stub.calls) == 2
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None


def test_cooldown_follows_wall_clock_across_sleep(monkeypatch, clock):
    """冷却は壁時計で数える: macOS がスリープしても 6 時間で明ける。

    (monotonic で数えると、スリープ中に止まったまま明けない)
    """
    stub = SecurityStub(monkeypatch, subprocess.TimeoutExpired("security", 15),
                        payload())
    with pytest.raises(claude.CredentialError, match="timeout"):
        claude.read_claude_credentials()

    # スリープ 6 時間 + 1 秒: 壁時計だけが進む (monotonic は止まったまま)
    clock.sleep_suspend(security.FAILURE_COOLDOWN + 1.0)
    assert claude.read_claude_credentials() == ("dummy-token", "max")
    assert len(stub.calls) == 2


def test_cooldown_does_not_expire_by_monotonic(monkeypatch, clock):
    """monotonic だけが進んでも冷却は明けない (壁時計で数えている証拠)。"""
    SecurityStub(monkeypatch, subprocess.TimeoutExpired("security", 15), payload())
    with pytest.raises(claude.CredentialError, match="timeout"):
        claude.read_claude_credentials()

    clock.mono += security.FAILURE_COOLDOWN + 1.0
    with pytest.raises(claude.CredentialError, match="timeout"):
        claude.read_claude_credentials()


def test_security_unavailable_cools_down(monkeypatch, clock):
    stub = SecurityStub(monkeypatch, OSError("missing"), payload())

    with pytest.raises(claude.CredentialError) as exc:
        claude.read_claude_credentials()
    assert str(exc.value) == t("providers.security_unavailable")
    assert len(stub.calls) == 1
    assert security.blocked_kind() == "unavailable"  # 起動できない失敗は全体
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) == "unavailable"

    with pytest.raises(claude.CredentialError) as again:
        claude.read_claude_credentials()
    assert str(again.value) == t("providers.keychain_unavailable")
    assert len(stub.calls) == 1  # 冷却中は起動しない


@pytest.mark.parametrize("returncode", [1, 51, 128])
def test_denied_or_failed_read_cools_down(monkeypatch, clock, returncode):
    """アクセス拒否など security の失敗も、同じ呼び出しを繰り返さない。"""
    denied = types.SimpleNamespace(returncode=returncode, stdout="")
    stub = SecurityStub(monkeypatch, denied, payload())

    with pytest.raises(claude.CredentialError) as exc:
        claude.read_claude_credentials()
    assert str(exc.value) == t("providers.keychain_unavailable")
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) == "failed"

    with pytest.raises(claude.CredentialError) as again:
        claude.read_claude_credentials()
    assert str(again.value) == t("providers.keychain_unavailable")
    assert len(stub.calls) == 1


def test_missing_item_is_not_cooled_down(monkeypatch, clock):
    """項目が無いだけ (エラーではなく未ログイン) は冷却せず、すぐ試し直せる。"""
    stub = SecurityStub(monkeypatch, not_found(), not_found())

    for _ in range(2):
        with pytest.raises(claude.CredentialError) as exc:
            claude.read_claude_credentials()
        assert str(exc.value) == t("providers.no_credentials")

    assert len(stub.calls) == 2
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None


def test_success_after_cooldown_clears_state_and_reads_again(monkeypatch, clock):
    stub = SecurityStub(monkeypatch, OSError("missing"),
                        payload("dummy-token-1"), payload("dummy-token-2"))

    with pytest.raises(claude.CredentialError):
        claude.read_claude_credentials()
    clock.advance(security.FAILURE_COOLDOWN + 1.0)

    assert claude.read_claude_credentials()[0] == "dummy-token-1"
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None
    assert claude.read_claude_credentials()[0] == "dummy-token-2"
    assert len(stub.calls) == 3


def test_success_clears_cooldown_recorded_by_another_thread(monkeypatch, clock):
    """読み出しの途中で別スレッドが同じ項目の失敗を記録しても、成功したら解除する。

    (note_success の解除処理を消すと、このテストが落ちる)
    """
    def record_failure_then_succeed():
        security.note_failure("timeout", claude.KEYCHAIN_ITEM)  # 同時に走った読み出しの失敗
        return payload("dummy-token")

    SecurityStub(monkeypatch, record_failure_then_succeed)
    assert claude.read_claude_credentials()[0] == "dummy-token"
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None
    assert claude._keychain_off_limits() is False


def test_cooldown_does_not_hide_malformed_payload_errors(monkeypatch, clock):
    """JSON の形式不正はキーチェーンには触れられているので冷却しない。"""
    malformed = types.SimpleNamespace(returncode=0, stdout="not-json")
    stub = SecurityStub(monkeypatch, malformed, payload())

    with pytest.raises(claude.CredentialError) as exc:
        claude.read_claude_credentials()
    assert str(exc.value) == t("providers.malformed")
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None

    assert claude.read_claude_credentials() == ("dummy-token", "max")
    assert len(stub.calls) == 2


# --------------------------------------- 冷却中は claude CLI も起動しない

@pytest.mark.parametrize("switch", [True, False])
def test_refresh_is_skipped_while_keychain_is_off_limits(monkeypatch, clock, switch):
    """停止スイッチ中・冷却中は、CLI 自身にキーチェーンを読ませない。"""
    monkeypatch.setattr(claude, "_refresh_mode", "exec")
    if switch:
        monkeypatch.setenv(claude.KEYCHAIN_DISABLE_ENV, "1")
    else:
        security.note_failure("timeout", claude.KEYCHAIN_ITEM)
    monkeypatch.setattr(claude, "_find_claude_cli",
                        lambda path=None: pytest.fail("claude CLI を探してはいけない"))

    assert claude._refresh_via_cli() is False
    assert claude._spawn_refresh_thread() is False
    assert claude._refresh_thread is None


def test_refresh_starts_again_after_cooldown_expires(monkeypatch, clock):
    """冷却が明けたら CLI 更新の道が戻り、更新スレッドもまた起動できる。"""
    monkeypatch.setattr(claude, "_refresh_mode", "exec")
    security.note_failure("timeout", claude.KEYCHAIN_ITEM)
    assert claude._spawn_refresh_thread() is False
    assert claude._refresh_thread is None

    clock.advance(security.FAILURE_COOLDOWN + 1.0)
    monkeypatch.setattr(claude, "_find_claude_cli", lambda path=None: None)
    monkeypatch.setattr(claude, "_stop_previous_child", lambda: True)

    assert claude._keychain_off_limits() is False
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) is None  # 期限切れの状態は消える
    assert claude._spawn_refresh_thread() is True
    claude._refresh_thread.join(5.0)
    assert not claude._refresh_thread.is_alive()


def test_expiry_read_failure_prevents_cli_launch(monkeypatch, clock):
    """期限の確認 (_current_expiry) が timeout で失敗したら、その回は CLI を起動しない。"""
    monkeypatch.setattr(claude, "_refresh_mode", "exec")
    monkeypatch.setattr(claude, "_find_claude_cli", lambda path=None: "/fake/bin/claude")
    SecurityStub(monkeypatch, subprocess.TimeoutExpired("security", 15))
    monkeypatch.setattr(claude, "_run_exec",
                        lambda *a: pytest.fail("claude CLI を起動してはいけない"))
    monkeypatch.setattr(claude, "_touch_via_status",
                        lambda *a: pytest.fail("claude CLI を起動してはいけない"))

    assert claude._refresh_via_cli() is False
    assert security.blocked_kind(claude.KEYCHAIN_ITEM) == "timeout"  # 失敗は冷却に残る


def test_switch_turned_on_after_expiry_read_prevents_cli_launch(monkeypatch, clock):
    """期限を読んだ直後に停止スイッチが入っても、CLI は起動しない。"""
    monkeypatch.setattr(claude, "_refresh_mode", "exec")
    monkeypatch.setattr(claude, "_find_claude_cli", lambda path=None: "/fake/bin/claude")

    def payload_then_switch_on():
        monkeypatch.setenv(claude.KEYCHAIN_DISABLE_ENV, "1")
        return payload()

    SecurityStub(monkeypatch, payload_then_switch_on)
    monkeypatch.setattr(claude, "_run_exec",
                        lambda *a: pytest.fail("claude CLI を起動してはいけない"))
    monkeypatch.setattr(claude, "_touch_via_status",
                        lambda *a: pytest.fail("claude CLI を起動してはいけない"))

    assert claude._refresh_via_cli() is False


def test_cli_refresh_runs_when_keychain_is_readable(monkeypatch, clock):
    """冷却が明けてキーチェーンが読めれば、CLI の起動まで進む (締めすぎていない)。"""
    monkeypatch.setattr(claude, "_refresh_mode", "exec")
    monkeypatch.setattr(claude, "_find_claude_cli", lambda path=None: "/fake/bin/claude")
    SecurityStub(monkeypatch, payload())
    launched = []
    monkeypatch.setattr(claude, "_run_exec", lambda *a: launched.append(a) or False)

    assert claude._refresh_via_cli() is False  # _run_exec が False を返す
    assert len(launched) == 1
