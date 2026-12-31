"""Gemini (Antigravity CLI `agy` の /usage) プロバイダのテスト。

agy の場所 (_find_agy) と subprocess (Popen / communicate) はすべてモックし、
実機の agy は絶対に実行しない (conftest の autouse も _find_agy と _read_entry
を塞いでいる。このモジュールの fake_agy フィクスチャがさらに上書きする)。
キーチェーンを読むテストは本物の _read_entry に戻して FakeKeychain を使う。
トークンの値はテストに書かない (ダミー文字列だけ)。
バージョン確認 (`agy --version`) も偽物で、既定は /usage を使える 1.5.19。
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import replace
import logging
import shutil
import signal
import stat
import subprocess
import tempfile
import textwrap
import time
import types
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import tomllib

from quotacanvas import providers
from quotacanvas.providers import gemini
from test_refresh_support import assert_atexit_registration

# conftest の autouse が _read_entry を塞ぐので、キーチェーンを使うテストでは
# このモジュールで本物に戻す
REAL_READ_ENTRY = gemini._read_entry
REAL_FIND_AGY = gemini._find_agy

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
FRESH_ISO = "2026-10-25T21:15:00+09:00"  # NOW + 75分 (JST 21:15 = UTC 12:15)

RESET_WEEKLY = datetime(2026, 11, 1, 8, 47, 7, tzinfo=timezone.utc)
RESET_ARGON = datetime(2026, 11, 1, 8, 44, 4, tzinfo=timezone.utc)
RESET_5H = datetime(2026, 10, 25, 13, 47, 7, tzinfo=timezone.utc)

# agy /usage の command.data (2026-12-10 の Google AI Ultra 実応答と同じ形・
# 数値はダミー)。グループは Gemini Models と Claude and GPT models のみで、
# モデル別の gemini-<モデル名>-wtu-weekly バケットは返らない。3p-* の
# reset_time は実測では null。バケットはグループ名でなく id で識別するので、
# グループ名・並びは壊れていてもよい。
USAGE_GROUPS = [
    {"name": "Gemini Models", "description": "...", "buckets": [
        {"id": "gemini-weekly", "name": "Weekly Limit Remaining",
         "window": "weekly", "remaining_fraction": 0.99,
         "reset_time": "2026-11-01T08:47:07Z"},
        {"id": "gemini-5h", "name": "Five Hour Limit Remaining",
         "window": "5h", "remaining_fraction": 0.9772,
         "reset_time": "2026-10-25T13:47:07Z"},
    ]},
    {"name": "Claude and GPT models", "buckets": [
        {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.97977,
         "reset_time": None},
        {"id": "3p-5h", "window": "5h", "remaining_fraction": 0.95955,
         "reset_time": None},
    ]},
]

# v1internal:loadCodeAssist (プラン名だけに使う)。paidTier (Ultra) と
# currentTier (Antigravity) が違う実測の形で、paidTier が優先されることを
# 確かめる。
ASSIST = {"paidTier": {"id": "g1-ultra-tier", "name": "Google AI Ultra"},
          "currentTier": {"id": "free-tier", "name": "Antigravity"},
          "cloudaicompanionProject": "aicode-consumers"}


def _agy_stdout(groups=None, status="SUCCESS", drop_data=False):
    """agy の stdout 1 回ぶん (JSON 1 個)。"""
    data = {"description": "...", "groups": USAGE_GROUPS if groups is None else groups}
    body = {"conversation_id": "", "status": status, "response": "tsv...",
            "command": {"name": "usage"}}
    if not drop_data:
        body["command"]["data"] = data
    return json.dumps(body).encode("utf-8")


# ------------------------------------------------------------------ fakes

class PopenError(Exception):
    """FakeAgy 用: Popen 自体の失敗 (OSError 相当) を表す。"""

    def __init__(self, exc):
        super().__init__(str(exc))
        self.exc = exc


class StuckAgy:
    """FakeAgy 用: communicate がタイムアウトし、killpg 後の wait も終わらない子。"""


class FakeProc:
    """Popen の戻り値の置き換え。outcome: communicate の出力 (bytes) か例外。

    wait_timeout=True は killpg 後の wait もタイムアウトし続ける子 (終了を
    確認できない子)。stop_ok=False はプロセスグループを止められない子
    (process.stop_group が False を返す)。poll は生きているあいだ None を返す。
    """

    def __init__(self, outcome, wait_timeout=False, stop_ok=True):
        self.pid = 42424
        self.outcome = outcome
        self.wait_timeout = wait_timeout
        self.stop_ok = stop_ok
        self.comm_timeouts = []
        self.waits = []
        self.stops = []
        self.alive = True

    def communicate(self, timeout=None):
        self.comm_timeouts.append(timeout)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return (self.outcome or b"", b"")

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.wait_timeout:
            raise subprocess.TimeoutExpired(cmd="agy", timeout=timeout)
        self.alive = False
        return 0

    def poll(self):
        return None if self.alive else 0


class FakeAgy:
    """gemini.subprocess の置き換え。outcomes: /usage の communicate の出力
    (bytes) か例外 / PopenError (起動失敗) / StuckAgy。足りなければ最後の
    outcome を使い回す。version: `agy --version` の出力 (None なら版が読めない)。

    version_outcome: 版確認の communicate の出力・例外 (指定時は version より優先。
    版確認の時間切れなどを試すため)。version_calls / usage_calls で回数を見る。
    """

    def __init__(self, monkeypatch, outcomes=None, version=b"1.5.19\n",
                 version_outcome=None):
        self.outcomes = list(outcomes) if outcomes is not None else [_agy_stdout()]
        self.version = version
        self.version_outcome = version_outcome
        self.calls = []  # /usage の (argv, kwargs) (版確認は version_calls)
        self.version_calls = []  # 版確認の (argv, kwargs)
        self.usage_calls = []    # /usage の (argv, kwargs)
        self.procs = []          # 起動順の FakeProc (版確認と /usage の両方)
        self.usage_procs = []    # /usage の FakeProc だけ
        monkeypatch.setattr(gemini, "subprocess", types.SimpleNamespace(
            Popen=self._popen, DEVNULL=subprocess.DEVNULL, PIPE=subprocess.PIPE,
            TimeoutExpired=subprocess.TimeoutExpired))
        # 実カーネルのプロセスグループには触れない: stop_group は FakeProc の
        # stop_ok を見て結果を返すだけにする
        monkeypatch.setattr(gemini.process, "stop_group",
                            lambda proc, **kw: self._stop(proc))

    def _stop(self, proc):
        proc.stops.append(True)
        return proc.stop_ok

    def _popen(self, argv, **kwargs):
        argv = list(argv)
        is_version = "--version" in argv
        if is_version:
            self.version_calls.append((argv, kwargs))
            if self.version_outcome is None:
                proc = FakeProc(self.version if self.version is not None else b"")
                self.procs.append(proc)
                return proc
            outcome = self.version_outcome
        else:
            self.calls.append((argv, kwargs))
            self.usage_calls.append((argv, kwargs))
            outcome = self.outcomes[
                min(len(self.usage_calls) - 1, len(self.outcomes) - 1)]
        if isinstance(outcome, PopenError):
            raise outcome.exc
        if isinstance(outcome, StuckAgy):
            proc = FakeProc(subprocess.TimeoutExpired(cmd="agy", timeout=gemini.USAGE_TIMEOUT),
                            wait_timeout=True)
        else:
            proc = FakeProc(outcome)
        self.procs.append(proc)
        if not is_version:
            self.usage_procs.append(proc)
        return proc


@pytest.fixture()
def fake_agy(monkeypatch):
    """実機の agy を実行しない: 場所は偽物、実行は FakeAgy (既定は成功応答)。"""
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    return FakeAgy(monkeypatch)


@pytest.fixture()
def real_keychain(monkeypatch):
    """conftest の guard を上書きして本物の _read_entry を使う
    (実際の I/O は FakeKeychain が吸収する)。"""
    monkeypatch.setattr(gemini, "_read_entry", REAL_READ_ENTRY)


class FakeKeychain:
    """keychain.read_available の置き換え。values: 生の値か例外。足りなければ最後を使い回す。"""

    def __init__(self, monkeypatch, values):
        self.values = list(values)
        self.calls = 0
        monkeypatch.setattr(gemini.keychain, "read_available", self)

    def __call__(self, account, service=None):
        assert (account, service) == (gemini.KEYCHAIN_ACCOUNT, gemini.KEYCHAIN_SERVICE)
        value = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        if isinstance(value, BaseException):
            raise value
        return value


def _raw(token="tok", expiry=None):
    payload = {"token": {"access_token": token, "token_type": "Bearer",
                         "refresh_token": "r", "expiry": expiry}}
    return "go-keyring-base64:" + base64.b64encode(
        json.dumps(payload).encode("utf-8")).decode("ascii")


class FakeHttp:
    """http_post_json の置き換え。outcomes: dict (成功) か例外インスタンス。"""

    def __init__(self, monkeypatch, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []  # (url, headers, body)
        monkeypatch.setattr(gemini, "http_post_json", self)

    def __call__(self, url, headers, body, timeout=None):
        self.calls.append((url, headers, body))
        outcome = self.outcomes[min(len(self.calls) - 1, len(self.outcomes) - 1)]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


# ------------------------------------------------------------------ agy 実行

def test_usage_env_is_a_whitelist(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "secret")
    monkeypatch.setenv("GOOGLE_API_KEY", "secret")
    monkeypatch.setenv("HOME", "/home/tester")
    monkeypatch.setenv("PATH", "/usr/original/bin")
    monkeypatch.setenv("EXTRA", "must not pass")
    env = gemini.process.limited_env()
    assert set(env) <= set(gemini.process.ENV_KEYS)  # os.environ 全部は渡さない
    assert "GEMINI_API_KEY" not in env and "GOOGLE_API_KEY" not in env
    assert env["PATH"].startswith(gemini.process.PATH_PREFIX)


def test_agy_usage_success(fake_agy):
    payload = gemini._agy_usage()
    assert payload["groups"] == USAGE_GROUPS
    # 先に版を確認し、そのあと /usage を 1 回だけ実行する
    assert len(fake_agy.version_calls) == 1
    vargv, vkwargs = fake_agy.version_calls[0]
    assert vargv == ["/fake/bin/agy", "--version"]
    assert vkwargs["cwd"] == tempfile.gettempdir()
    assert vkwargs["start_new_session"] is True
    assert fake_agy.procs[0].comm_timeouts == [gemini.VERSION_TIMEOUT]

    argv, kwargs = fake_agy.calls[0]
    assert argv == ["/fake/bin/agy", "-p", "/usage", "--output-format", "json",
                    "--print-timeout", "90s"]
    assert kwargs["cwd"] == tempfile.gettempdir()  # 無害な場所で実行
    assert kwargs["start_new_session"] is True     # 時間切れで killpg できるように
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert set(kwargs["env"]) <= set(gemini.process.ENV_KEYS) | {"BROWSER"}
    # ブラウザを開かせない: PATH 先頭と BROWSER が失敗スタブを指す
    stub_dir = kwargs["env"]["PATH"].split(os.pathsep)[0]
    assert os.path.basename(stub_dir).startswith("quota-canvas-browser-")
    assert kwargs["env"]["BROWSER"] == os.path.join(stub_dir, "open")
    # スタブは実行後に掃除される
    for command in gemini.BROWSER_STUBS:
        assert not os.path.exists(os.path.join(stub_dir, command))
    proc = fake_agy.usage_procs[0]
    assert proc.comm_timeouts == [gemini.USAGE_TIMEOUT]  # 30 秒で見限る


def test_agy_usage_browser_stubs_exist_while_running(monkeypatch, fake_agy):
    """実行中は open / xdg-open の失敗スタブが owner 実行のみで置かれている。"""
    seen = {}

    class SpyFakeAgy(FakeAgy):
        def _popen(self, argv, **kwargs):
            if "--version" not in argv:
                path = kwargs["env"]["PATH"].split(os.pathsep)[0]
                seen["dir"] = path
                seen["files"] = {
                    command: os.path.join(path, command)
                    for command in gemini.BROWSER_STUBS}
                seen["modes"] = {
                    command: (stat.S_IMODE(os.stat(p).st_mode), os.stat(p).st_uid)
                    for command, p in seen["files"].items()}
                seen["dir_mode"] = stat.S_IMODE(os.stat(path).st_mode)
                seen["body"] = {
                    command: Path(p).read_bytes() for command, p in seen["files"].items()}
            return super()._popen(argv, **kwargs)

    SpyFakeAgy(monkeypatch)
    gemini._agy_usage()
    assert seen["dir_mode"] == 0o700
    for command in gemini.BROWSER_STUBS:
        mode, uid = seen["modes"][command]
        assert mode == 0o700 and uid == os.getuid()
        assert seen["body"][command] == b"#!/bin/sh\nexit 1\n"
    # 抜けたあとはディレクトリごと消えている
    assert not os.path.exists(seen["dir"])


@pytest.mark.parametrize("version", [b"1.1.10\n", b"1.0.99\n", b"0.9.0\n"])
def test_agy_usage_refuses_old_version(monkeypatch, fake_agy, version):
    """1.1.11 未満なら /usage を実行せず、版が古いことを明示する。"""
    fake = FakeAgy(monkeypatch, version=version)
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "Antigravity CLI (agy) が古い (1.1.11 以上が必要)"
    assert len(fake.version_calls) == 1
    assert fake.calls == []  # /usage は実行しない


@pytest.mark.parametrize("version", [b"", b"not a version\n", b"1.1\n",
                                     b"1.1.11-rc1\n", b"1.1.11\n2.0.0\n"])
def test_agy_usage_refuses_unknown_version(monkeypatch, fake_agy, version):
    """版が読めないときも /usage は実行しない (古い版の可能性を排除できない)。"""
    fake = FakeAgy(monkeypatch, version=version)
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "Antigravity CLI (agy) が古い (1.1.11 以上が必要)"
    assert fake.calls == []


def test_agy_usage_accepts_minimum_version(monkeypatch, fake_agy):
    fake = FakeAgy(monkeypatch, version=b"1.1.11\n")
    assert gemini._agy_usage()["groups"] == USAGE_GROUPS
    assert len(fake.calls) == 1


def test_agy_version_timeout_is_reported(monkeypatch, fake_agy):
    """版確認も timeout 付き: 時間切れなら /usage を実行しない。"""
    fake = FakeAgy(monkeypatch, version_outcome=subprocess.TimeoutExpired(
        cmd="agy", timeout=gemini.VERSION_TIMEOUT))
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が時間内に応答しない"
    assert len(fake.version_calls) == 1  # 版確認だけ
    assert fake.calls == []              # /usage は実行しない
    assert gemini._child is None         # 停止を確認したので手放す
    assert len(fake.procs) == 1 and fake.procs[0].stops == [True]


def test_parse_version_accepts_plain_triple():
    assert gemini._parse_version("1.5.19\n") == (1, 5, 19)
    assert gemini._parse_version("  1.1.11  ") == (1, 1, 11)
    assert gemini._parse_version("2.0.0") == (2, 0, 0)


def test_parse_version_rejects_noise():
    for bad in ("", "1.1", "1.1.11.1", "v1.1.11", "1.1.11-rc1", "1.x.11",
                "1.1.11\n2.0.0", "1.1.11 (build 7)",
                "１.１.１２", "1.1.１2", "١.1.12"):  # 全角・アラビア数字も不明版
        assert gemini._parse_version(bad) is None, bad


# --------------------------- 実体の偽 agy を PATH に置いて動かす (モック無し)

# limited_env は RECORD_DIR / FAKE_* を子に渡さないので、記録先と応答は
# スクリプトに焼き込む。
_FAKE_AGY_SCRIPT = textwrap.dedent("""\
    #!/bin/sh
    # args と、子が見た PATH / BROWSER / `open` の解決先を記録する。
    printf '%s\\n' "$@" > {record}/argv
    printf '%s\\n' "$PATH" > {record}/path
    printf '%s\\n' "$BROWSER" > {record}/browser
    printf '%s\\n' "$(command -v open)" > {record}/open
    if [ "$1" = "--version" ]; then
        printf '%s\\n' {version}
        exit 0
    fi
    : > {record}/usage_ran
    if ! open https://example.test >/dev/null 2>&1; then
        : > {record}/open_blocked
    fi
    printf '%s' {usage}
    exit 0
""")


def _fake_agy_script(record, version="1.5.19", usage=None):
    """記録先・版・/usage の応答を焼き込んだ偽 agy のスクリプト。"""
    import shlex

    body = _agy_stdout().decode("utf-8") if usage is None else usage
    return _FAKE_AGY_SCRIPT.format(
        record=shlex.quote(str(record)),
        version=shlex.quote(version),
        usage=shlex.quote(body))


@pytest.fixture()
def real_agy(monkeypatch, tmp_path):
    """本物の名前の偽 agy を一時 bin に置き、PATH 経由で見つけさせる。

    conftest の autouse (_find_agy を None) と、実機の AGY_PATH を上書きする。
    実機の agy は絶対に呼ばない。
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    record = tmp_path / "record"
    record.mkdir()
    exe = bindir / "agy"
    exe.write_text(_fake_agy_script(record), encoding="utf-8")
    exe.chmod(0o700)
    monkeypatch.setattr(gemini, "_find_agy", REAL_FIND_AGY)
    monkeypatch.setattr(gemini, "AGY_PATH", str(tmp_path / "no-such-agy"))
    # 偽 bin を先頭に、基本コマンド (sleep など) は本物のまま残す
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setattr(gemini.process, "PATH_PREFIX",
                        os.pathsep.join([str(bindir), "/usr/bin", "/bin"]))
    return record


def _record(record, name):
    path = record / name
    return path.read_text(encoding="utf-8") if path.exists() else None


def _write_agy(real_agy, script):
    """real_agy の偽 agy を任意のスクリプトで置き換える。"""
    exe = real_agy.parent / "bin" / "agy"
    exe.write_text(script, encoding="utf-8")
    exe.chmod(0o700)
    return exe


def _add_real_open_sentinel(real_agy):
    """スタブが消えたあとに `open` が解決される先 (本物の代役)。

    呼ばれたら record/real_open_called を書く。スタブが PATH の先頭にある
    あいだは呼ばれない (だから、これが書かれたら遮断が破れた証拠)。
    """
    import shlex

    path = real_agy.parent / "bin" / "open"
    path.write_text(
        "#!/bin/sh\n: > %s\nexit 0\n" % shlex.quote(str(real_agy / "real_open_called")),
        encoding="utf-8")
    path.chmod(0o700)
    return path


# 成功応答を返しつつ、1 秒後に `open` を呼ぶ子孫を置き去りにする偽 agy。
# 子孫は stdout を継がないので、親が終わると EOF が返る。
_FORKING_AGY_SCRIPT = textwrap.dedent("""\
    #!/bin/sh
    printf '%s\\n' "$@" > {record}/argv
    printf '%s\\n' "$PATH" > {record}/path
    if [ "$1" = "--version" ]; then
        printf '%s\\n' {version}
        exit 0
    fi
    : > {record}/usage_ran
    ( sleep 1; open https://example.test >/dev/null 2>&1; : > {record}/grandchild_opened ) >/dev/null 2>&1 &
    printf '%s' {usage}
    exit 0
""")


def test_real_fake_agy_kills_leftover_grandchild_before_removing_stubs(real_agy):
    """成功して即終了した親が子孫を残しても、子孫はスタブ削除後に open できない。"""
    import shlex
    import time

    _add_real_open_sentinel(real_agy)
    body = _agy_stdout().decode("utf-8")
    _write_agy(real_agy, _FORKING_AGY_SCRIPT.format(
        record=shlex.quote(str(real_agy)),
        version=shlex.quote("1.5.19"),
        usage=shlex.quote(body)))

    payload = gemini._agy_usage()
    assert payload["groups"] == USAGE_GROUPS  # 親の応答は成功

    stub_dir = _record(real_agy, "path").strip().split(os.pathsep)[0]
    assert not os.path.exists(stub_dir)  # スタブは消えている

    # 子孫が open を呼ぶはずの時刻を過ぎても、本物 (sentinel) には到達しない
    time.sleep(1.5)
    assert not (real_agy / "grandchild_opened").exists()
    assert not (real_agy / "real_open_called").exists()


def _flood_script(record, *, on_version):
    """上限が無ければ timeout まで出力し続ける偽 agy。

    on_version=True のときは `--version` で、False のときは /usage で出力する。
    1KB ずつ 64 回 (64KB) 出して 0.02 秒休むのを繰り返すので、上限が無いと
    timeout まで終わらず、上限があればすぐ打ち切れる。
    """
    import shlex

    chunk = shlex.quote("A" * 1024)
    loop = (
        "while :; do\n"
        "    i=0\n"
        "    while [ $i -lt 64 ]; do printf '%s' " + chunk + "; i=$((i+1)); done\n"
        "    sleep 0.02\n"
        "done\n"
    )
    if on_version:
        body = ('if [ "$1" = "--version" ]; then\n' + loop + "fi\n"
                ": > " + shlex.quote(str(record)) + "/usage_ran\n"
                "printf '%s\\n' 1.5.19\n")
    else:
        body = ('if [ "$1" = "--version" ]; then printf \'%s\\n\' 1.5.19; exit 0; fi\n'
                ": > " + shlex.quote(str(record)) + "/usage_ran\n"
                + loop)
    return "#!/bin/sh\n" + body


def test_real_fake_agy_infinite_usage_stdout_fails_without_buffering(real_agy):
    """壊れた /usage が無限に出力しても、上限で打ち切って失敗する (全量を貯めない)。"""
    _write_agy(real_agy, _flood_script(real_agy, on_version=False))
    start = time.monotonic()
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    elapsed = time.monotonic() - start
    # 上限で打ち切る (timeout で打ち切られた "時間内に応答しない" ではない)
    assert str(ei.value) == "agy の応答を読めない"
    assert elapsed < gemini.USAGE_TIMEOUT  # 30 秒待たずに打ち切る
    assert (real_agy / "usage_ran").exists()


def test_real_fake_agy_infinite_version_stdout_does_not_run_usage(real_agy):
    """壊れた --version が無限に出力しても、上限で打ち切って /usage は実行しない。"""
    _write_agy(real_agy, _flood_script(real_agy, on_version=True))
    start = time.monotonic()
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    elapsed = time.monotonic() - start
    # 上限で打ち切る (版確認の timeout で打ち切られた "時間内に応答しない" ではない)
    assert str(ei.value) == "agy の応答を読めない"
    assert elapsed < gemini.VERSION_TIMEOUT + 2.0
    assert not (real_agy / "usage_ran").exists()


def test_real_fake_agy_fullwidth_version_does_not_run_usage(real_agy):
    """全角数字の版 (１.１.１２) は不明版として扱い、/usage を実行しない。"""
    _write_agy(real_agy, _fake_agy_script(real_agy, version="１.１.１２"))
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "Antigravity CLI (agy) が古い (1.1.11 以上が必要)"
    assert not (real_agy / "usage_ran").exists()


def test_real_fake_agy_unconfirmed_stop_keeps_stubs_and_fails(real_agy, monkeypatch):
    """グループの停止を確認できないときは、成功扱いにせずスタブも残す。"""
    import shlex

    _add_real_open_sentinel(real_agy)
    body = _agy_stdout().decode("utf-8")
    _write_agy(real_agy, _FORKING_AGY_SCRIPT.format(
        record=shlex.quote(str(real_agy)),
        version=shlex.quote("1.5.19"),
        usage=shlex.quote(body)))
    # /usage の子だけ、killpg はするがグループが空になったことは確認できない
    # 状況を作る (ps が使えない)。版の確認は本物の ps で止められる
    real_members = gemini.process._group_members
    monkeypatch.setattr(gemini.process, "_group_members",
                        lambda pgid: None if (real_agy / "usage_ran").exists()
                        else real_members(pgid))
    monkeypatch.setattr(gemini.process, "KILL_WAIT_TIMEOUT", 0.5)

    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が利用枠を返さない"  # 成功にしない
    stub_dir = _record(real_agy, "path").strip().split(os.pathsep)[0]
    assert os.path.basename(stub_dir).startswith("quota-canvas-browser-")
    # 止められない子孫が本物の open に到達しないよう、スタブは残す
    assert os.path.exists(os.path.join(stub_dir, "open"))
    assert gemini._child is not None  # 追跡は手放さない
    assert gemini._child.returncode is None  # 代表は回収しない (pgid を守ったまま)
    assert gemini._kept_stub_dirs == [stub_dir]
    # ps で確かめられるようになれば、次の機会に止め直して回収する
    monkeypatch.setattr(gemini.process, "_group_members", real_members)
    assert gemini._stop_previous_child() is True
    assert gemini._child is None
    assert not os.path.exists(stub_dir)  # 止め直せたので残したスタブも消す
    assert not (real_agy / "grandchild_opened").exists()


def test_real_fake_agy_end_to_end(real_agy):
    """版を確かめてから /usage を実行し、子にはスタブ PATH と BROWSER を渡す。"""
    payload = gemini._agy_usage()

    assert payload["groups"] == USAGE_GROUPS
    # /usage の引数 (版確認は別の起動なので argv は /usage が上書きする)
    assert _record(real_agy, "argv").splitlines() == [
        "-p", "/usage", "--output-format", "json", "--print-timeout", "90s"]
    assert (real_agy / "usage_ran").exists()
    # 子が見た PATH の先頭は失敗スタブのディレクトリ
    child_path = _record(real_agy, "path").strip().split(os.pathsep)
    stub_dir = child_path[0]
    assert os.path.basename(stub_dir).startswith("quota-canvas-browser-")
    assert child_path[1] == str(real_agy.parent / "bin")
    # open はスタブに解決され、BROWSER もそこを指す
    assert _record(real_agy, "open").strip() == os.path.join(stub_dir, "open")
    assert _record(real_agy, "browser").strip() == os.path.join(stub_dir, "open")
    # 終わったらスタブは消えている
    assert not os.path.exists(stub_dir)


def test_real_fake_agy_browser_stub_prevents_open(real_agy):
    """スタブは実際に失敗する: 偽 agy から `open` を呼んでも成功しない。"""
    gemini._agy_usage()
    assert (real_agy / "open_blocked").exists()


def test_real_fake_agy_old_version_does_not_run_usage(real_agy):
    """偽 agy が古い版を名乗ったら /usage は実行しない。"""
    exe = real_agy.parent / "bin" / "agy"
    exe.write_text(_fake_agy_script(real_agy, version="1.1.10"), encoding="utf-8")
    exe.chmod(0o700)

    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "Antigravity CLI (agy) が古い (1.1.11 以上が必要)"
    assert not (real_agy / "usage_ran").exists()


def test_real_fake_agy_version_timeout_does_not_run_usage(real_agy, monkeypatch):
    """版確認が時間内に返らなければ /usage は実行しない (timeout 付き)。"""
    exe = real_agy.parent / "bin" / "agy"
    exe.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
    exe.chmod(0o700)
    monkeypatch.setattr(gemini, "VERSION_TIMEOUT", 0.3)
    killed = []
    real_killpg = os.killpg

    def killpg(pgid, sig):
        killed.append((pgid, sig))
        real_killpg(pgid, sig)

    monkeypatch.setattr(gemini.process.os, "killpg", killpg)

    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が時間内に応答しない"
    assert killed and killed[0][1] == signal.SIGKILL  # グループごと止める
    assert not (real_agy / "usage_ran").exists()


def test_agy_usage_missing():
    # fake_agy を使わず、agy が見つからない状態にする (conftest の autouse と同じ)
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "Antigravity CLI (agy) が見つからない"


@pytest.mark.parametrize("status", ["ERROR", "DUMMY_TOKEN https://example.test/private"])
def test_agy_usage_error_status(monkeypatch, fake_agy, caplog, status):
    caplog.set_level(logging.INFO, logger=gemini.__name__)
    FakeAgy(monkeypatch, [_agy_stdout(status=status)])
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が利用枠を返さない"
    assert providers.describe_error(ei.value).startswith("permanent:")
    assert "DUMMY_TOKEN" not in caplog.text


def test_agy_usage_invalid_output(monkeypatch, fake_agy):
    for bad in (b"", b"not json", b"[]", b"{}", _agy_stdout(drop_data=True)):
        FakeAgy(monkeypatch, [bad])
        with pytest.raises(gemini.CredentialError) as ei:
            gemini._agy_usage()
        assert str(ei.value) == "agy の応答を読めない", bad
        assert providers.describe_error(ei.value).startswith("parse:")


def test_agy_usage_timeout_kills_process_group(monkeypatch):
    """時間切れ: プロセスグループを止めてから時間切れのエラー。"""
    fake = FakeAgy(monkeypatch, [subprocess.TimeoutExpired(cmd="agy", timeout=30)])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が時間内に応答しない"
    # 親が終了していても、置き去りにした子孫まで含めてグループを止める
    assert fake.usage_procs[0].stops == [True]
    assert gemini._child is None  # グループが空になったので手放す


def test_agy_usage_timeout_waits_after_kill(monkeypatch):
    fake = FakeAgy(monkeypatch, [subprocess.TimeoutExpired(cmd="agy", timeout=30)])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    with pytest.raises(gemini.CredentialError):
        gemini._agy_usage()
    assert fake.usage_procs[0].stops == [True]
    assert gemini._child is None         # 終了を確認できたので手放す


def test_agy_usage_timeout_keeps_child_when_kill_cannot_be_confirmed(monkeypatch):
    """killpg 後も終了を確認できない agy は追跡を続ける (次の取得前に止め直す)。"""
    fake = FakeAgy(monkeypatch, [subprocess.TimeoutExpired(cmd="agy", timeout=30)])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    # この子はグループを止められない
    original_popen = fake._popen

    def popen(argv, **kwargs):
        proc = original_popen(argv, **kwargs)
        if "--version" not in argv:
            proc.stop_ok = False
        return proc

    monkeypatch.setattr(gemini.subprocess, "Popen", popen)

    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が時間内に応答しない"
    assert gemini._child is fake.usage_procs[0]  # 止められないので手放さない


def test_agy_usage_success_keeps_stubs_when_stop_unconfirmed(monkeypatch):
    """成功応答でもグループの停止を確認できなければ、スタブを消さずに失敗する。

    スタブを消すと、残った子孫が本物の `open` に到達してしまうため。
    """
    fake = FakeAgy(monkeypatch, [_agy_stdout()])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    seen = {}
    original_popen = fake._popen

    def popen(argv, **kwargs):
        proc = original_popen(argv, **kwargs)
        if "--version" not in argv:
            proc.stop_ok = False  # グループを止められない
            seen["stub"] = kwargs["env"]["PATH"].split(os.pathsep)[0]
        return proc

    monkeypatch.setattr(gemini.subprocess, "Popen", popen)

    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が利用枠を返さない"  # 成功扱いにしない
    assert gemini._child is fake.usage_procs[0]
    # 止められない子孫が本物の open に到達しないよう、スタブは残す
    assert os.path.exists(os.path.join(seen["stub"], "open"))


@pytest.mark.parametrize("failure", [RuntimeError("dummy read failure"),
                                     KeyboardInterrupt()])
def test_read_error_with_unconfirmed_stop_keeps_stubs(monkeypatch, failure):
    """読み取りの例外と停止の失敗が重なっても、スタブを消さずに追跡を続ける。

    停止の結果を優先して「停止を確認できない」失敗にし、元の例外は原因に残す。
    割り込み (KeyboardInterrupt) はそのまま上げるが、スタブはやはり残す。
    """
    fake = FakeAgy(monkeypatch, [failure])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    seen = {}
    original_popen = fake._popen

    def popen(argv, **kwargs):
        proc = original_popen(argv, **kwargs)
        if "--version" not in argv:
            proc.stop_ok = False  # グループを止められない
            seen["stub"] = kwargs["env"]["PATH"].split(os.pathsep)[0]
        return proc

    monkeypatch.setattr(gemini.subprocess, "Popen", popen)

    try:
        if isinstance(failure, Exception):
            with pytest.raises(gemini._UnconfirmedStop) as ei:
                gemini._agy_usage()
            assert isinstance(ei.value, gemini.CredentialError)
            assert str(ei.value) == "agy が利用枠を返さない"
            assert ei.value.__cause__ is failure  # 元の例外は原因として残す
        else:
            with pytest.raises(KeyboardInterrupt):
                gemini._agy_usage()
        assert gemini._child is fake.usage_procs[0]  # 追跡は手放さない
        assert os.path.exists(os.path.join(seen["stub"], "open"))  # スタブは残す
        assert gemini._kept_stub_dirs == [seen["stub"]]
    finally:
        shutil.rmtree(seen.get("stub", ""), ignore_errors=True)


def test_read_error_with_confirmed_stop_raises_original_and_removes_stubs(monkeypatch):
    """停止を確認できたなら、読み取りの例外をそのまま上げてスタブは消す。"""
    fake = FakeAgy(monkeypatch, [RuntimeError("dummy read failure")])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    seen = {}
    original_popen = fake._popen

    def popen(argv, **kwargs):
        proc = original_popen(argv, **kwargs)
        if "--version" not in argv:
            seen["stub"] = kwargs["env"]["PATH"].split(os.pathsep)[0]
        return proc

    monkeypatch.setattr(gemini.subprocess, "Popen", popen)

    with pytest.raises(RuntimeError, match="dummy read failure"):
        gemini._agy_usage()
    assert gemini._child is None and gemini._kept_stub_dirs == []
    assert not os.path.exists(seen["stub"])


def test_agy_usage_skips_launch_while_previous_child_alive(monkeypatch, caplog):
    """止められない agy が生きているあいだは、新しい agy を起動しない。"""
    fake = FakeAgy(monkeypatch, [StuckAgy(), _agy_stdout()])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    original_popen = fake._popen

    def popen(argv, **kwargs):
        proc = original_popen(argv, **kwargs)
        if "--version" not in argv and len(fake.usage_calls) == 1:
            proc.stop_ok = False
        return proc

    monkeypatch.setattr(gemini.subprocess, "Popen", popen)

    with pytest.raises(gemini.CredentialError):
        gemini._agy_usage()
    with caplog.at_level(logging.WARNING, logger="quotacanvas.gemini"):
        with pytest.raises(gemini.CredentialError) as ei:
            gemini._agy_usage()
    assert str(ei.value) == "agy が時間内に応答しない"
    assert len(fake.calls) == 1  # 2 つ目を並走させない
    assert len(fake.version_calls) == 1  # 並走を疑う前に版も確認し直さない
    assert gemini._child is fake.usage_procs[0]
    assert any("見送る" in record.getMessage() for record in caplog.records)


def test_agy_usage_retries_kill_before_next_launch(monkeypatch):
    """次の取得の前に止め直せたら、取得を続ける (ずっと詰まらせない)。"""
    fake = FakeAgy(monkeypatch, [StuckAgy(), _agy_stdout()])
    monkeypatch.setattr(gemini, "_find_agy", lambda path=None: "/fake/bin/agy")
    original_popen = fake._popen

    def popen(argv, **kwargs):
        proc = original_popen(argv, **kwargs)
        if "--version" not in argv and len(fake.usage_calls) == 1:
            proc.stop_ok = False  # 最初の取得では止められない
        return proc

    monkeypatch.setattr(gemini.subprocess, "Popen", popen)

    with pytest.raises(gemini.CredentialError):
        gemini._agy_usage()
    # 次回の _stop_previous_child では止められる
    fake.usage_procs[0].stop_ok = True

    assert gemini._agy_usage()["groups"] == USAGE_GROUPS
    assert len(fake.calls) == 2
    assert gemini._child is None


def test_agy_usage_oserror(monkeypatch, fake_agy):
    FakeAgy(monkeypatch, [PopenError(OSError("cannot start"))])
    with pytest.raises(gemini.CredentialError) as ei:
        gemini._agy_usage()
    assert str(ei.value) == "agy が利用枠を返さない"
    assert providers.describe_error(ei.value).startswith("permanent:")


# ------------------------------------------------------------------ parser

def test_parse_usage_four_windows():
    """Ultra の現在の応答: Gemini 本体の週間・5時間と Claude / GPT の 2 窓。
    モデル別バケットは返らず、3p-* の reset_time は null。"""
    windows = gemini.parse_usage({"groups": USAGE_GROUPS})
    assert [w.id for w in windows] == [
        "gemini:weekly", "gemini:5h", "gemini:claude", "gemini:claude_5h"]
    weekly, five, claude, claude5 = windows
    # メイン窓: 他プロバイダと同じ「週間」
    assert (weekly.key, weekly.label) == ("weekly", "週間")
    assert weekly.used_percent == pytest.approx((1.0 - 0.99) * 100.0)
    assert weekly.resets_at == RESET_WEEKLY
    assert weekly.length == timedelta(days=7)
    assert (five.key, five.label) == ("5h", "5時間")
    assert five.used_percent == pytest.approx((1.0 - 0.9772) * 100.0)
    assert five.resets_at == RESET_5H
    assert five.length == timedelta(hours=5)
    # 3p = Antigravity 経由の Claude / GPT。意味は週間 (claude) と
    # 5 時間 (claude_5h) の 2 窓。reset_time が null のときは None
    assert (claude.key, claude.label) == ("claude", "Claude")
    assert claude.used_percent == pytest.approx((1.0 - 0.97977) * 100.0)
    assert claude.resets_at is None
    assert claude.length == timedelta(days=7)
    assert (claude5.key, claude5.label) == ("claude_5h", "Claude 5時間")
    assert claude5.used_percent == pytest.approx((1.0 - 0.95955) * 100.0)
    assert claude5.resets_at is None
    assert claude5.length == timedelta(hours=5)
    # どの窓も内訳ではない
    assert all(w.part_of is None for w in windows)


def _model_bucket(model, remaining, reset="2026-11-01T08:44:04Z"):
    return {"id": "gemini-%s-wtu-weekly" % model,
            "name": "Gemini 4 %s Weekly Limit" % model.capitalize(),
            "window": "weekly", "remaining_fraction": remaining,
            "reset_time": reset}


def test_parse_usage_model_windows_carbon_hydrogen():
    """現在の Ultra 応答にはモデル別バケットは無いが、同じ形の id が返れば
    Argon と同じく窓になる (動的収集の仕様)。並びは 週間・5時間・Argon・
    Carbon・Hydrogen・Claude…。"""
    groups = list(USAGE_GROUPS) + [
        {"name": "Gemini 4 Argon", "buckets": [_model_bucket("argon", 0.98351)]},
        {"name": "Gemini 4 Hydrogen", "buckets": [_model_bucket("hydrogen", 0.6)]},
        {"name": "Gemini 4 Carbon", "buckets": [_model_bucket("carbon", 0.25)]},
    ]
    windows = gemini.parse_usage({"groups": groups})
    assert [w.id for w in windows] == [
        "gemini:weekly", "gemini:5h", "gemini:argon", "gemini:carbon",
        "gemini:hydrogen", "gemini:claude", "gemini:claude_5h"]
    carbon = windows[3]
    assert (carbon.key, carbon.label) == ("carbon", "Carbon")
    assert carbon.used_percent == pytest.approx(75.0)
    assert carbon.length == timedelta(days=7)
    assert carbon.resets_at == RESET_ARGON
    assert (windows[4].key, windows[4].label) == ("hydrogen", "Hydrogen")
    assert windows[4].used_percent == pytest.approx(40.0)
    assert all(w.part_of is None for w in windows)


def test_parse_usage_without_carbon():
    """返らなかったモデル (Carbon) の窓は作らず、返った Argon / Hydrogen
    だけ増える。"""
    groups = list(USAGE_GROUPS) + [
        {"name": "Gemini 4 Argon", "buckets": [_model_bucket("argon", 0.98351)]},
        {"name": "Gemini 4 Hydrogen", "buckets": [_model_bucket("hydrogen", 0.9)]}]
    windows = gemini.parse_usage({"groups": groups})
    assert [w.id for w in windows] == [
        "gemini:weekly", "gemini:5h", "gemini:argon", "gemini:hydrogen",
        "gemini:claude", "gemini:claude_5h"]


def test_parse_usage_future_model_and_reserved_names():
    """未知の新モデルも id が同じ形なら拾う (既知の後ろ)。窓 key が既存の窓と
    衝突する名前 (weekly など) は無視する。"""
    groups = [{"name": "G", "buckets": [
        _model_bucket("zinc", 0.5), _model_bucket("carbon", 0.5),
        _model_bucket("weekly", 0.5), _model_bucket("claude", 0.5),
        {"id": "gemini-x-wtu-5h", "remaining_fraction": 0.5},   # 形が違う
    ]}]
    windows = gemini.parse_usage({"groups": groups})
    assert [w.id for w in windows] == ["gemini:carbon", "gemini:zinc"]
    assert [w.label for w in windows] == ["Carbon", "Zinc"]


def test_parse_usage_model_windows_keep_response_order_and_skip_bad():
    """未知モデルが複数なら応答に出た順。値が数値でないモデル枠・大文字や
    ハイフンを含む名前は窓にしない。"""
    groups = [{"name": "G", "buckets": [
        _model_bucket("zinc", 0.5), _model_bucket("neon", 0.4),
        {"id": "gemini-hydrogen-wtu-weekly", "remaining_fraction": "0.5"},
        {"id": "gemini-Flash-Lite-wtu-weekly", "remaining_fraction": 0.5},
        {"id": "gemini-flash-lite-wtu-weekly", "remaining_fraction": 0.5},
    ]}]
    windows = gemini.parse_usage({"groups": groups})
    assert [w.id for w in windows] == ["gemini:zinc", "gemini:neon"]


def test_parse_usage_identifies_by_bucket_id():
    """グループ名・バケット名・並びが変わっても id で集められる。"""
    shuffled = list(reversed(USAGE_GROUPS))
    renamed = [{"name": "Unknown group %d" % i, "buckets": g["buckets"]}
               for i, g in enumerate(shuffled)]
    windows = gemini.parse_usage({"groups": renamed})
    assert [w.id for w in windows] == [
        "gemini:weekly", "gemini:5h", "gemini:claude", "gemini:claude_5h"]


def test_parse_usage_ignores_unknown_and_broken_buckets():
    groups = [{"name": "G", "buckets": [
        {"id": "future-bucket", "remaining_fraction": 0.5,
         "reset_time": "2026-11-01T00:00:00Z"},        # 未知の id は無視
        {"id": "gemini-weekly", "remaining_fraction": "0.5"},  # 数値でない
        {"id": "gemini-weekly", "remaining_fraction": 0.8},    # 重複は最初の 1 つ…
        {"id": "gemini-5h"},                                   # fraction 無し
        {"remaining_fraction": 0.9},                           # id 無し
        "not-a-dict",
    ]}, "not-a-group", {}]
    windows = gemini.parse_usage({"groups": groups})
    # 数値でない最初の weekly は無視されるが、id 辞書には入ったままなので
    # あとの値には置き換わらない → weekly はこのグループからは作れない
    assert [w.id for w in windows] == []


def test_parse_usage_broken_payload_is_empty():
    for payload in ({}, {"groups": None}, {"groups": []}, None, "oops",
                    {"groups": [{"buckets": []}]}):
        assert gemini.parse_usage(payload) == [], payload


def test_parse_usage_used_percent_is_clamped():
    groups = [{"name": "G", "buckets": [
        {"id": "gemini-weekly", "remaining_fraction": 1.2,
         "reset_time": "2026-11-01T00:00:00Z"},
        {"id": "3p-weekly", "remaining_fraction": -0.2,
         "reset_time": "2026-11-01T00:00:00Z"},
    ]}]
    windows = gemini.parse_usage({"groups": groups})
    assert [w.used_percent for w in windows] == [0.0, 100.0]


def test_parse_usage_labels_english():
    from quotacanvas import i18n

    i18n.set_language("en")
    try:
        windows = gemini.parse_usage({"groups": USAGE_GROUPS})
        assert [w.label for w in windows] == [
            "Weekly", "5h", "Claude", "Claude 5h"]
    finally:
        i18n.set_language("ja")


# -------------------------------------------------------------------- fetch

def test_fetch_success(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO)])
    http = FakeHttp(monkeypatch, [ASSIST])

    usage = gemini.fetch(NOW)

    assert usage.provider == "gemini"
    assert usage.name == "Gemini Google AI Ultra"
    assert usage.error is None
    assert usage.fetched_at == NOW
    assert [w.id for w in usage.windows] == [
        "gemini:weekly", "gemini:5h", "gemini:claude", "gemini:claude_5h"]
    # agy は 1 回だけ (モデルは呼ばない)
    assert len(fake_agy.calls) == 1
    # プラン名の HTTP は loadCodeAssist 1 回だけ (fetchAvailableModels は廃止)
    assert [url for url, _, _ in http.calls] == [gemini.LOAD_CODE_ASSIST_URL]
    url, headers, body = http.calls[0]
    assert body == {"metadata": {"ideType": "ANTIGRAVITY"}}
    assert headers["Authorization"] == "Bearer tok"
    assert headers["User-Agent"] == gemini.API_USER_AGENT


def test_plan_name_prefers_paid_tier(real_keychain, fake_agy, monkeypatch):
    """paidTier と currentTier が違うときは paidTier を使う。

    Ultra の実測では paidTier="Google AI Ultra"・currentTier="Antigravity"
    (free-tier) が返る。currentTier 側の名前ではなく paidTier が出ること。
    """
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO)])
    FakeHttp(monkeypatch, [ASSIST])

    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"


def test_fetch_plan_unavailable_still_returns_windows(fake_agy):
    """キーチェーンが読めなくても (プラン名が取れなくても) 枠は失敗にしない。"""
    usage = gemini.fetch(NOW)  # conftest の autouse が _read_entry を塞いでいる
    assert usage.name == "Gemini"
    assert usage.error is None
    assert len(usage.windows) == 4


def test_fetch_plan_http_error_falls_back(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO)])
    FakeHttp(monkeypatch, [urllib.error.URLError("boom")])
    usage = gemini.fetch(NOW)
    assert usage.name == "Gemini"
    assert usage.error is None and len(usage.windows) == 4


def test_fetch_plan_expired_token_falls_back(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(expiry="2026-10-25T11:00:00+09:00")])  # NOW より前
    http = FakeHttp(monkeypatch, [])
    usage = gemini.fetch(NOW)
    assert usage.name == "Gemini"
    assert http.calls == []  # 期限切れのトークンで HTTP は叩かない


def test_fetch_no_buckets_is_an_error(monkeypatch, fake_agy):
    FakeAgy(monkeypatch, [_agy_stdout(groups=[])])
    usage = gemini.fetch(NOW)
    assert usage.windows == []
    assert usage.error == "利用枠の情報を取得できない"


def test_fetch_agy_failure_propagates_reason():
    with pytest.raises(gemini.CredentialError) as ei:
        gemini.fetch(NOW)  # agy 無し (conftest の autouse)
    assert str(ei.value) == "Antigravity CLI (agy) が見つからない"


# ------------------------------------------------------- プラン名のキャッシュ

class FakeClock:
    """gemini.time の置き換え (プラン名キャッシュの TTL の進み方の確認用)。"""

    def __init__(self, monkeypatch, start=1000.0):
        self.now = start
        monkeypatch.setattr(gemini, "time",
                            types.SimpleNamespace(monotonic=lambda: self.now))

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def _reset_plan_cache(monkeypatch):
    """プラン名のキャッシュをテスト間で持ち越さない。"""
    monkeypatch.setattr(gemini, "_plan_cache", None)
    monkeypatch.setattr(gemini, "_plan_fetched_at", None)
    monkeypatch.setattr(gemini, "_plan_fingerprint", None)


@pytest.fixture(autouse=True)
def _reset_child(monkeypatch):
    """止められなかった agy の追跡をテスト間で持ち越さない。"""
    monkeypatch.setattr(gemini, "_child", None)
    monkeypatch.setattr(gemini, "_kept_stub_dirs", [])


def test_plan_name_is_cached_for_6h(real_keychain, fake_agy, monkeypatch):
    """成功したプラン名は 6 時間は取り直さない (常駐ループで毎回 HTTP しない)。"""
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO)])
    http = FakeHttp(monkeypatch, [ASSIST])
    clock = FakeClock(monkeypatch)

    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"  # キャッシュで HTTP なし
    assert len(http.calls) == 1

    clock.advance(gemini._PLAN_TTL + 1.0)
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"  # 6 時間経過で取り直し
    assert len(http.calls) == 2


def test_plan_name_failure_is_not_cached(real_keychain, fake_agy, monkeypatch):
    """失敗はキャッシュしない: 次の取得で再試行する。"""
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO)])
    http = FakeHttp(monkeypatch, [urllib.error.URLError("boom"), ASSIST])
    FakeClock(monkeypatch)

    assert gemini.fetch(NOW).name == "Gemini"
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"
    assert len(http.calls) == 2


def test_plan_cache_rechecks_changed_credential(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(token="dummy-a", expiry=FRESH_ISO),
                              _raw(token="dummy-b", expiry=FRESH_ISO)])
    http = FakeHttp(monkeypatch, [ASSIST, {"paidTier": {"name": "Other plan"}}])
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"
    assert gemini.fetch(NOW).name == "Gemini Other plan"
    assert len(http.calls) == 2


def test_plan_cache_does_not_hide_unavailable_credential(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO), None])
    http = FakeHttp(monkeypatch, [ASSIST])
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"
    assert gemini.fetch(NOW).name == "Gemini"
    assert len(http.calls) == 1


def test_plan_cache_does_not_hide_expired_credential(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO),
                              _raw(expiry="2026-10-25T11:00:00+00:00")])
    http = FakeHttp(monkeypatch, [ASSIST])
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"
    assert gemini.fetch(NOW).name == "Gemini"
    assert len(http.calls) == 1


def test_plan_cache_changed_credential_failure_falls_back(real_keychain, fake_agy, monkeypatch):
    FakeKeychain(monkeypatch, [_raw(token="dummy-a", expiry=FRESH_ISO),
                              _raw(token="dummy-b", expiry=FRESH_ISO)])
    http = FakeHttp(monkeypatch, [ASSIST, urllib.error.URLError("boom")])
    assert gemini.fetch(NOW).name == "Gemini Google AI Ultra"
    assert gemini.fetch(NOW).name == "Gemini"
    assert len(http.calls) == 2


def test_plan_cache_uses_only_matching_fingerprint_within_ttl():
    usable = gemini._plan_cache_usable
    assert usable("Plan", 100.0, b"a", b"a", 101.0)
    assert not usable("Plan", 100.0, b"a", b"b", 101.0)
    assert not usable("Plan", 100.0, b"a", None, 101.0)
    assert not usable("Plan", 100.0, None, b"a", 101.0)
    assert not usable("Plan", 100.0, b"a", b"a", 100.0 + gemini._PLAN_TTL)
    assert not usable("Plan", 100.0, b"a", b"a", 99.0)


def test_credential_fingerprint_changes_without_storing_credential():
    first = gemini._credential_fingerprint("dummy-a")
    assert first == gemini._credential_fingerprint("dummy-a")
    assert first != gemini._credential_fingerprint("dummy-b")
    assert b"dummy-a" not in first


# ------------------------------------------------------------------- detect

def test_detect_success(fake_agy):
    det = gemini.detect()
    assert det.detected is True
    assert det.source == "Antigravity CLI (agy) の /usage"
    assert fake_agy.calls == []  # /usage は実行しない (利用枠の取得は fetch の 1 回)


def test_detect_missing_agy():
    det = gemini.detect()  # agy 無し (conftest の autouse)
    assert det.detected is False
    assert det.error == "Antigravity CLI (agy) が見つからない"


def test_detect_all_reports_gemini(real_keychain, fake_agy, monkeypatch):
    """REGISTRY に加わっていることの確認: detect --json に plan / windows が出る。"""
    for pid in ("claude", "codex", "glm", "grok"):
        def detect_off(pid=pid):
            return providers.Detection(False, None, "テスト")
        monkeypatch.setitem(providers.REGISTRY, pid,
                            replace(providers.REGISTRY[pid],
                                              detect=detect_off))
    FakeKeychain(monkeypatch, [_raw(expiry=FRESH_ISO)])
    FakeHttp(monkeypatch, [ASSIST])

    entries = {e["provider"]: e for e in providers.detect_all(NOW)}
    entry = entries["gemini"]
    assert entry["detected"] is True
    assert entry["name"] == "Gemini (Antigravity)"
    assert entry["plan"] == "Google AI Ultra"
    assert entry["windows"] == [
        {"key": "weekly", "label": "週間"},
        {"key": "5h", "label": "5時間"},
        {"key": "claude", "label": "Claude"},
        {"key": "claude_5h", "label": "Claude 5時間"},
    ]
    assert entry["needs_key"] is False


# ------------------------------------------------- 互換: token_refresh 設定
# トークンの更新は agy 自身が行うが、"off" への切り替えと終了時 (atexit) には
# 走っている agy を止め直す (claude / grok / codex と同じ形)。

def test_atexit_register_is_executed_on_import():
    assert_atexit_registration(gemini, "quotacanvas.providers.gemini")


def test_kill_running_child_kills_alive_agy(monkeypatch):
    """atexit で登録したのと同じ _kill_running_child が、agy のグループを止める。"""
    stopped = []

    def fake_stop(proc, **kw):
        stopped.append(proc)
        proc.alive = False  # SIGKILL して回収したことにする
        return True

    monkeypatch.setattr(gemini.process, "stop_group", fake_stop)
    child = FakeProc(b"{}")
    gemini._child = child

    gemini._kill_running_child()
    assert stopped == [child]
    assert gemini._child is None       # 停止を確認できたので手放す
    gemini._kill_running_child()       # 終わったあとの 2 回目は何もしない
    assert stopped == [child]


def test_kill_running_child_keeps_unconfirmed_agy(monkeypatch):
    """停止を確認できない agy は _child に残す (追跡を失わない)。"""
    monkeypatch.setattr(gemini.process, "stop_group", lambda proc, **kw: False)
    child = FakeProc(b"{}")
    gemini._child = child

    gemini._kill_running_child()

    assert gemini._child is child  # 止められないので手放さない


def test_confirmed_stop_removes_kept_stub_dirs(monkeypatch, tmp_path):
    """停止を確認できなかったときに残したスタブは、止め直せたときに消す。"""
    kept = tmp_path / "quota-canvas-browser-kept"
    kept.mkdir()
    monkeypatch.setattr(gemini.process, "stop_group", lambda proc, **kw: False)
    gemini._child = FakeProc(b"{}")
    gemini._kept_stub_dirs.append(str(kept))

    assert gemini._stop_previous_child() is False
    assert kept.is_dir()  # まだ止められないので残す

    monkeypatch.setattr(gemini.process, "stop_group", lambda proc, **kw: True)
    assert gemini._stop_previous_child() is True
    assert not kept.exists()
    assert gemini._child is None and gemini._kept_stub_dirs == []


def test_set_token_refresh_off_kills_running_child(monkeypatch):
    stopped = []
    monkeypatch.setattr(gemini.process, "stop_group",
                        lambda proc, **kw: stopped.append(proc) or True)
    child = FakeProc(b"{}")
    gemini._child = child

    gemini.set_token_refresh("off")

    assert stopped == [child]
    assert gemini._child is None


def test_set_token_refresh_off_confirms_finished_child_group(monkeypatch):
    """代表が終わっていても、残った子孫が居ないことは stop_group で確かめる。"""
    stopped = []
    monkeypatch.setattr(gemini.process, "stop_group",
                        lambda proc, **kw: stopped.append(proc) or True)
    child = FakeProc(b"{}")
    child.alive = False  # すでに終わっている
    gemini._child = child

    gemini.set_token_refresh("off")

    assert stopped == [child]
    assert gemini._child is None


def test_set_token_refresh_other_modes_do_not_kill(monkeypatch):
    monkeypatch.setattr(gemini.process, "stop_group",
                        lambda proc, **kw: pytest.fail("cli では kill しない"))
    gemini._child = FakeProc(b"{}")
    gemini.set_token_refresh("cli")
    with pytest.raises(ValueError):
        gemini.set_token_refresh("auto")  # 値の検査は従来どおり


# ------------------------------------------------------- config / 例ファイル

def test_config_gemini_defaults(tmp_path):
    from quotacanvas.config import config_to_dict, format_toml, load_config

    cfg = load_config(tmp_path / "missing.toml")
    assert cfg.providers.gemini is True
    assert cfg.providers.gemini_token_refresh == "cli"
    parsed = tomllib.loads(format_toml(cfg))
    assert parsed["providers"]["gemini"]["enabled"] is True
    assert parsed["providers"]["gemini"]["token_refresh"] == "cli"
    assert config_to_dict(cfg)["providers"]["gemini"]["token_refresh"] == "cli"


def test_config_example_and_brand_color():
    root = Path(__file__).resolve().parents[1]
    example = tomllib.loads((root / "config.example.toml").read_text(encoding="utf-8"))
    assert example["providers"]["gemini"]["enabled"] is True

    from quotacanvas.render import BRAND_COLORS
    assert BRAND_COLORS["gemini"] == "#8E75F0"


def test_gemini_refresh_documentation_describes_off_behavior():
    from pathlib import Path
    from quotacanvas.config import Config, format_toml
    example = Path('config.example.toml').read_text(encoding='utf-8')
    for text in (example, format_toml(Config())):
        section = text.split('[providers.gemini]', 1)[1].split('[providers.', 1)[0]
        assert 'agy 自身' in section
        assert '"off"' in section
        assert '停止を試み' in section


@pytest.mark.parametrize("version,expected", [
    (b"1.5.21", ["-p", "/usage", "--output-format", "json", "--print-timeout", "90s"]),
    (b"1.5.22", ["usage", "--json"]),
    (b"1.6.0", ["usage", "--json"]),
])
def test_usage_command_depends_on_version(monkeypatch, fake_agy, version, expected):
    fake = FakeAgy(monkeypatch, [json.dumps({"groups": USAGE_GROUPS}).encode()],
                   version=version)
    assert gemini._agy_usage()["groups"] == USAGE_GROUPS
    assert len(fake.usage_calls) == 1
    assert fake.usage_calls[0][0][1:] == expected
    assert fake.usage_procs[0].comm_timeouts == [gemini.USAGE_TIMEOUT]


@pytest.mark.parametrize("body", [
    {"status": "ERROR", "groups": USAGE_GROUPS},
    {"disabled": True, "groups": USAGE_GROUPS},
    {"status": "SUCCESS", "command": {"data": {"status": "ERROR", "groups": USAGE_GROUPS}}},
    {"status": "ERROR", "command": {"data": {"groups": USAGE_GROUPS}}},
    {"command": {"data": {"groups": USAGE_GROUPS}}},
])
def test_new_usage_failure_never_retries(monkeypatch, fake_agy, body):
    fake = FakeAgy(monkeypatch, [json.dumps(body).encode()], version=b"1.5.22")
    with pytest.raises(gemini.CredentialError):
        gemini._agy_usage()
    assert len(fake.usage_calls) == 1


def test_new_usage_wrapped_response(monkeypatch, fake_agy):
    fake = FakeAgy(monkeypatch, [_agy_stdout()], version=b"1.5.22")
    assert gemini._agy_usage()["groups"] == USAGE_GROUPS
    assert fake.usage_calls[0][0][1:] == ["usage", "--json"]


def test_parse_new_usage_nested_remaining_and_camel_reset():
    groups = [{"buckets": [
        {"id": "gemini-weekly", "metadata": {"remainingFraction": 1},
         "extra": {"remaining": {"remainingFraction": 0}},
         "resetTime": "2026-11-01T08:47:07Z"},
        {"id": "gemini-5h", "remainingFraction": 0.5,
         "reset_time": "2026-10-25T13:47:07Z"},
        {"id": "3p-weekly", "disabled": True, "remainingFraction": 0.4},
        {"id": "3p-5h", "remaining": {"disabled": True, "remainingFraction": 0.1}},
    ]}]
    weekly, five = gemini.parse_usage({"groups": groups})
    assert (weekly.id, weekly.used_percent, weekly.resets_at) == ("gemini:weekly", 100.0, RESET_WEEKLY)
    assert (five.id, five.used_percent, five.resets_at) == ("gemini:5h", 50.0, RESET_5H)


def test_parse_new_usage_skips_disabled_failed_and_missing_values():
    groups = [
        {"disabled": True, "buckets": [{"id": "gemini-weekly", "remainingFraction": 0.1}]},
        {"status": "ERROR", "buckets": [{"id": "gemini-5h", "remainingFraction": 0.1}]},
        {"buckets": [
            {"id": "3p-weekly", "status": "ERROR", "remainingFraction": 0.1},
            {"id": "3p-5h", "remaining": {}},
        ]},
    ]
    assert gemini.parse_usage({"groups": groups}) == []
