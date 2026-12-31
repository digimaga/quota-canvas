import atexit
import ipaddress
import os
import socket
import subprocess
import tempfile
import urllib.error
from pathlib import Path

# Set HOME before test modules import application path constants.
_test_home = tempfile.TemporaryDirectory(prefix="quota-canvas-tests-")
_original_home = os.environ.get("HOME")
os.environ["HOME"] = _test_home.name


def _restore_home():
    if _original_home is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = _original_home
    _test_home.cleanup()


atexit.register(_restore_home)

import pytest


@pytest.fixture(autouse=True)
def _isolate_test_environment(monkeypatch):
    """Keep paths, Python sockets and security calls away from real user data.

    Socket guards apply only in this Python process, not to child processes.
    Tests that exercise keychain logic can replace subprocess.run with a stub.
    """
    monkeypatch.setenv("HOME", _test_home.name)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_run = subprocess.run

    def check_address(sock, address):
        if sock.family not in (socket.AF_INET, socket.AF_INET6):
            return
        host = address[0]
        try:
            allowed = ipaddress.ip_address(host).is_loopback
        except ValueError:
            allowed = host.lower() == "localhost"
        if not allowed:
            raise OSError("non-loopback network disabled in tests")

    def getaddrinfo(host, *args, **kwargs):
        if host is not None:
            text = os.fsdecode(host)
            try:
                allowed = ipaddress.ip_address(text).is_loopback
            except ValueError:
                allowed = text.lower() == "localhost"
            if not allowed:
                raise OSError("non-loopback DNS disabled in tests")
        return real_getaddrinfo(host, *args, **kwargs)

    def connect(sock, address):
        check_address(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check_address(sock, address)
        return real_connect_ex(sock, address)

    def run(args, *positional, **kwargs):
        executable = args[0] if isinstance(args, (list, tuple)) and args else args
        if isinstance(executable, (str, bytes, os.PathLike)) and Path(os.fsdecode(executable)).name == "security":
            raise OSError("real keychain disabled in tests")
        return real_run(args, *positional, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(subprocess, "run", run)


@pytest.fixture(autouse=True)
def _reset_security_keychain_state(monkeypatch):
    """キーチェーン (security) の失敗の冷却 (モジュール状態) と停止スイッチを
    テストごとに戻す。

    失敗を試すテストが冷却を残したまま次のテストへ進むと、無関係なテストが
    security を起動せずに失敗してしまう。外部環境の QUOTA_CANVAS_DISABLE_KEYCHAIN
    も消しておく (立ったままだと keychain.read が値を返さず、テストが環境に
    左右されるため)。
    """
    from quotacanvas.platform_support import security

    monkeypatch.delenv(security.DISABLE_ENV, raising=False)
    security.note_success()
    yield
    security.note_success()


@pytest.fixture(autouse=True)
def _no_real_grok_login(tmp_path, monkeypatch):
    """Point the Grok provider at an empty home so tests never use the real login."""
    monkeypatch.setenv("GROK_HOME", str(tmp_path / "grok-home"))


@pytest.fixture(autouse=True)
def _no_real_devin_free_limit(tmp_path, monkeypatch):
    """Devin の無料枠の利用制限ファイルは実機のものを読ませない (既定は無いファイル)。"""
    monkeypatch.setenv("QUOTA_CANVAS_DEVIN_FREE_LIMIT_FILE", str(tmp_path / "devin-ratelimit-none"))


@pytest.fixture(autouse=True)
def _no_real_opencode_free_limit(tmp_path, monkeypatch):
    """OpenCode の無料枠の利用制限ファイルも実機のものを読ませない。"""
    monkeypatch.setenv("QUOTA_CANVAS_OPENCODE_FREE_EXHAUSTED_FILE",
                       str(tmp_path / "opencode-free-exhausted-none"))


@pytest.fixture(autouse=True)
def _no_real_gemini_login(monkeypatch):
    """キーチェーン gemini/antigravity (Antigravity CLI の実ログイン) を読ませない。
    使いたいテストは自分でもう一度 monkeypatch すればよい (test_gemini.py)。"""
    from quotacanvas import providers

    def no_entry(*args, **kwargs):
        raise providers.CredentialError(providers.t("providers.no_credentials"))

    monkeypatch.setattr(providers.gemini, "_read_entry", no_entry)


@pytest.fixture(autouse=True)
def _no_real_agy(monkeypatch):
    """実機の agy (Antigravity CLI) を実行させない: agy は常に見つからないことに
    する (detect は未検出、fetch は agy 見つからないのエラーになる)。agy を
    使うテストは自分でもう一度 monkeypatch すればよい (test_gemini.py)。"""
    from quotacanvas import providers

    monkeypatch.setattr(providers.gemini, "_find_agy", lambda path=None: None)


@pytest.fixture(autouse=True)
def _no_mac_power(monkeypatch):
    """実機のディスプレイ状態・IOKit に触れない: Mac スリープ連携は既定で無効。
    スリープ連携を試すテストは、この後に自分でもう一度 monkeypatch すればよい。"""
    from quotacanvas import macpower

    monkeypatch.setattr(macpower, "display_asleep", lambda: False)
    monkeypatch.setattr(macpower, "start_watch", lambda on_sleep, on_wake: False)


@pytest.fixture(autouse=True)
def _japanese_ui():
    """既存テストは日本語の文言を前提にしている: 既定では表示言語を ja に固定する。"""
    from quotacanvas import i18n

    i18n.set_language("ja")
    yield
    i18n.set_language("ja")


@pytest.fixture(autouse=True)
def _no_real_routing_environment(monkeypatch):
    """routing の status パスや強制フラグを実行環境から引き継がない (実 HOME の
    status.json を予備として読んだり、判定を強制したりしないため)。必要なテストは
    自分で設定する。"""
    for variable in ("QUOTA_STATUS_PATH", "QUOTA_STATUS_FALLBACK", "QUOTA_GATE_FORCE",
                     "QUOTA_CANVAS_EXAMPLE_CONFIG"):
        monkeypatch.delenv(variable, raising=False)


@pytest.fixture(autouse=True)
def _no_real_api_credentials(monkeypatch):
    """Hide API provider credentials unless a test explicitly supplies a mock."""
    from quotacanvas import keychain
    from quotacanvas.accounts import API_KEY_PROVIDERS

    original = keychain.read
    original_available = keychain.read_available

    def read(provider, service=keychain.SERVICE):
        if service == keychain.SERVICE and blocked(provider):
            return None
        return original(provider, service)

    def blocked(provider):
        return provider in API_KEY_PROVIDERS or provider in {"muse", "kimicode"} or "@" in provider

    def read_available(provider, service=keychain.SERVICE):
        if service == keychain.SERVICE and blocked(provider):
            return None
        return original_available(provider, service)

    monkeypatch.setattr(keychain, "read", read)
    monkeypatch.setattr(keychain, "read_available", read_available)
    for variable in ("OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "KIMI_CODE_API_KEY",
                     "ZAI_API_KEY", "OPENCODE_API_KEY", "MUSE_COOKIE", "VELA_CONTROL_KEY",
                     "VELA_API_URL", "AMR_PROFILE", "COMMANDCODE_API_KEY",
                     "AI_GATEWAY_API_KEY", "FIREWORKS_API_KEY"):
        monkeypatch.delenv(variable, raising=False)
    return original, original_available


@pytest.fixture
def mocked_keychain_transport(monkeypatch, _no_real_api_credentials):
    """For Keychain unit tests, exercise its real logic behind a mock subprocess."""
    from quotacanvas import keychain
    from quotacanvas.platform_support import security

    def unexpected(*args, **kwargs):
        pytest.fail("Keychain unit test must stub the security command")

    monkeypatch.setattr(security.subprocess, "run", unexpected)
    original, original_available = _no_real_api_credentials
    monkeypatch.setattr(keychain, "read", original)
    monkeypatch.setattr(keychain, "read_available", original_available)


@pytest.fixture(autouse=True)
def _no_real_opencode_login(tmp_path, monkeypatch):
    """Point the OpenCode provider at a nonexistent auth.json so tests never
    read the real opencode CLI login."""
    from quotacanvas import providers

    monkeypatch.setattr(providers.opencode, "_auth_file",
                        lambda: tmp_path / "opencode-auth.json")


@pytest.fixture(autouse=True)
def _no_real_commandcode_login(tmp_path, monkeypatch):
    """Point the Command Code provider at a nonexistent auth.json so tests never
    read the real cmd login."""
    from quotacanvas import providers

    monkeypatch.setattr(providers.commandcode, "_auth_file",
                        lambda: tmp_path / "commandcode-auth.json")


@pytest.fixture(autouse=True)
def _no_real_devin_login(tmp_path, monkeypatch):
    """Point the Devin provider at nonexistent credential files so tests never
    read the real Devin CLI login or desktop app state database."""
    from quotacanvas import providers

    monkeypatch.setattr(providers.devin, "_credentials_file",
                        lambda: tmp_path / "devin-credentials.toml")
    monkeypatch.setattr(providers.devin, "_desktop_state_db",
                        lambda: tmp_path / "devin-state.vscdb")


@pytest.fixture(autouse=True)
def _no_real_opendesign_login(tmp_path, monkeypatch):
    """Point the OpenDesign provider at a nonexistent config dir so tests never
    read the real vela CLI login."""
    monkeypatch.setenv("AMR_HOME", str(tmp_path / "amr-home"))


@pytest.fixture(autouse=True)
def _no_real_detect_cache(tmp_path, monkeypatch):
    """detect-cache.json を実データディレクトリではなく tmp_path に向ける。
    detect コマンドや常駐側の更新を試すテストが実キャッシュを上書きしない。"""
    from quotacanvas import detect_cache

    monkeypatch.setattr(detect_cache, "DETECT_CACHE_PATH",
                        tmp_path / "detect-cache.json")


@pytest.fixture(autouse=True)
def _no_real_muse_cache(tmp_path, monkeypatch):
    """Point the Muse provider at a nonexistent action-id cache so tests never
    read or write the real cache file."""
    from quotacanvas import providers

    monkeypatch.setattr(providers.muse, "_action_cache_file",
                        lambda: tmp_path / "muse-action.json")


@pytest.fixture(autouse=True)
def _no_real_app_state(tmp_path, monkeypatch):
    """app-state.json / app-relaunch-at を tmp_path に向け、run ループを回す
    テストが実アプリの状態ファイルを読んだり `open` を呼んだりしない。"""
    from quotacanvas import app_watchdog

    monkeypatch.setattr(app_watchdog, "APP_STATE_PATH",
                        tmp_path / "app-state.json")
    monkeypatch.setattr(app_watchdog, "RELAUNCH_MARK_PATH",
                        tmp_path / "app-relaunch-at")


@pytest.fixture(autouse=True)
def _no_real_service_status(monkeypatch):
    """公式 status 源へ実ネットワークで取りに行かせない。

    run ループはサービス障害をバックグラウンド取得するが、テストでは HTTP の
    入口を塞ぎ、既定で「取得できなかった」(unknown) として扱わせる。
    status 源を試すテストは、自分で service_status._open を差し替える。"""
    from quotacanvas import service_status

    def blocked(request, timeout):
        raise urllib.error.URLError(OSError("network disabled in tests"))

    monkeypatch.setattr(service_status, "_open", blocked)


@pytest.fixture(autouse=True)
def _isolate_claude_state(monkeypatch):
    """前のテストの claude の更新設定や予備の状態を持ち越さない (実 CLI を起動させない)。"""
    from quotacanvas.providers import claude

    for name in ("_refresh_mode", "_primary_ok_at", "_usage_sample",
                 "_usage_cooldown_until", "_api_hold_until", "_usage_handoff", "_api_reading", "_api_resets"):
        monkeypatch.setattr(claude, name, None)
