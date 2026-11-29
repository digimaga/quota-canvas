"""Platform boundaries retain the current behavior with dummy inputs."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from quotacanvas import i18n, keychain
from quotacanvas.platform_support import appearance, paths, process, security
from quotacanvas.providers import claude


@pytest.fixture(autouse=True)
def no_waitid(monkeypatch):
    """Python 3.11 / 3.12 の macOS と同じく os.waitid が無い状態で試す。"""
    import os

    monkeypatch.delattr(os, "waitid", raising=False)


def test_paths_keep_existing_defaults(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert paths.config_path() == tmp_path / ".config" / "quota-canvas" / "config.toml"
    assert paths.data_dir() == tmp_path / "Library" / "Application Support" / "quota-canvas"


def test_discovery_order_and_limited_env(monkeypatch, tmp_path):
    candidate = tmp_path / "agy"
    candidate.write_text("dummy", encoding="utf-8")
    candidate.chmod(0o700)
    called = []
    def which(name, path=None):
        called.append((name, path))
        return "/dummy/path"
    assert process.find_cli("agy", "p", (str(candidate),), candidates_first=True, which=which) == str(candidate)
    assert called == []
    assert process.find_cli("agy", "p", (str(candidate),), which=which) == "/dummy/path"
    monkeypatch.setenv("PATH", "/dummy/bin")
    monkeypatch.setenv("GROK_HOME", "/dummy/grok")
    monkeypatch.setenv("QUOTA_CANVAS_TEST_SECRET", "dummy-secret")
    env = process.limited_env(grok_home=True)
    assert env["GROK_HOME"] == "/dummy/grok"
    assert env["PATH"] == process.PATH_PREFIX + process.os.pathsep + "/dummy/bin"
    assert "QUOTA_CANVAS_TEST_SECRET" not in env
    assert "GROK_HOME" not in process.limited_env()


def test_browser_block_dir_adds_private_failing_stubs(monkeypatch, tmp_path):
    """open / xdg-open の失敗スタブを 0700 の一時ディレクトリに置き、
    抜けるときに (例外でも) ディレクトリごと消す。"""
    import os
    import stat

    monkeypatch.setattr(process.tempfile, "gettempdir", lambda: str(tmp_path))
    with process.browser_block_dir() as base:
        assert os.path.isdir(base)
        assert stat.S_IMODE(os.stat(base).st_mode) == 0o700
        for command in ("open", "xdg-open"):
            path = os.path.join(base, command)
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o700
            assert Path(path).read_bytes() == b"#!/bin/sh\nexit 1\n"
    assert not os.path.exists(base)

    with pytest.raises(RuntimeError):
        with process.browser_block_dir(("open",)) as base:
            raise RuntimeError("boom")
    assert not os.path.exists(base)  # 例外でも掃除する


def test_browser_block_dir_stub_really_fails(tmp_path):
    """スタブは実行しても成功しない (ブラウザを開かない)。"""
    import os
    import subprocess as sp

    with process.browser_block_dir(("open",)) as base:
        result = sp.run([os.path.join(base, "open"), "https://example.test"],
                        capture_output=True)
    assert result.returncode != 0


def test_kill_group_ignores_finished_child_and_logs_other_failures(monkeypatch, caplog):
    waited = []

    class Proc:
        pid = 4242

        def wait(self, timeout=None):
            waited.append(timeout)
            return 0

    monkeypatch.setattr(process.os, "getpgid", lambda pid: pid)

    def gone(pgid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(process.os, "killpg", gone)
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.kill_group(Proc()) is True  # wait で終了を確認できた
    assert waited == [process.KILL_WAIT_TIMEOUT]
    assert caplog.text == ""  # 終了済み (ESRCH) は警告しない

    def denied(pgid, sig):
        raise PermissionError("dummy permission denied")

    monkeypatch.setattr(process.os, "killpg", denied)
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.kill_group(Proc()) is True  # 終了自体は確認できた
    assert "dummy permission denied" in caplog.text  # 失敗理由を残す
    assert waited == [process.KILL_WAIT_TIMEOUT, process.KILL_WAIT_TIMEOUT]


def test_kill_group_wait_is_bounded(monkeypatch, caplog):
    class HangingProc:
        pid = 4343

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("dummy", timeout)

    monkeypatch.setattr(process.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(process.os, "killpg", lambda pgid, sig: None)
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.kill_group(HangingProc(), wait_timeout=0.1) is False
    assert "待っても終了しません" in caplog.text


def test_kill_group_reports_unconfirmed_wait_error(monkeypatch, caplog):
    class BrokenProc:
        pid = 4444

        def wait(self, timeout=None):
            raise OSError("dummy wait failed")

    monkeypatch.setattr(process.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(process.os, "killpg", lambda pgid, sig: None)
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.kill_group(BrokenProc()) is False
    assert "dummy wait failed" in caplog.text


def test_stop_group_kills_descendants_and_confirms(monkeypatch):
    """親が先に終了しても、置き去りにした子孫をグループごと止めて空を確認する。"""
    import os
    import signal
    import subprocess as sp

    monkeypatch.setattr(process.tempfile, "gettempdir", lambda: os.getcwd())
    proc = process.start(
        sp.Popen, ["/bin/sh", "-c", "sleep 30 & wait"],
        stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
    pgid = proc.pid
    assert process.stop_group(proc, wait_timeout=2.0) is True
    # グループが空になった (子孫も残っていない)
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        pass
    else:
        os.killpg(pgid, signal.SIGKILL)
        pytest.fail("プロセスグループの子孫が残っている")


def _start_sh(script):
    import subprocess as sp

    return process.start(sp.Popen, ["/bin/sh", "-c", script],
                         stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)


def _wait_gone(pid, timeout=5.0):
    import os
    import signal
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("pid %d が残っている" % pid)


def _ps_stat(pid):
    import subprocess as sp

    return sp.run(["/bin/ps", "-o", "stat=", "-p", str(pid)],
                  capture_output=True, text=True).stdout.strip()


def _still_unreaped(proc):
    """回収されずにゾンビのまま残っている (pid / pgid を押さえている)。"""
    return proc.returncode is None and "Z" in _ps_stat(proc.pid)


def _wait_zombie(proc, timeout=5.0):
    import time

    deadline = time.monotonic() + timeout
    while not _still_unreaped(proc):
        assert time.monotonic() < deadline, "代表が終了しない"
        time.sleep(0.05)


def test_wait_exit_returns_exit_code_without_waitid():
    import os

    assert not hasattr(os, "waitid")
    proc = _start_sh("exit 3")
    assert process.wait_exit(proc, 5.0) == 3
    assert proc.returncode == 3  # グループに誰も残っていないと確かめてから回収した
    assert process.exit_code(proc) == 3
    assert process.stop_group(proc, wait_timeout=2.0) is True
    killed = _start_sh("kill -9 $$")
    assert process.wait_exit(killed, 5.0) == -9
    assert process.stop_group(killed, wait_timeout=2.0) is True


def test_exit_code_keeps_zombie_while_descendant_lives(monkeypatch):
    import os

    proc = _start_sh("sleep 30 & echo $!; exit 0")
    grandchild = int(proc.stdout.readline())
    _wait_zombie(proc)
    real_killpg = os.killpg
    monkeypatch.setattr(process.os, "killpg",
                        lambda *a: pytest.fail("exit_code は signal を送らない"))
    assert process.exit_code(proc) is None  # 生きた孫が居るあいだは回収しない
    assert _still_unreaped(proc)
    monkeypatch.setattr(process.os, "killpg", real_killpg)
    assert process.wait_exit(proc, 5.0) == 0  # 代表は終わった: 残った孫を止めてから回収
    _wait_gone(grandchild)
    proc.stdout.close()


def test_wait_exit_never_signals_running_leader(monkeypatch):
    import os

    proc = _start_sh("sleep 30")
    real_killpg = os.killpg
    monkeypatch.setattr(process.os, "killpg",
                        lambda *a: pytest.fail("動いている代表には signal を送らない"))
    assert process.wait_exit(proc, 0.3) is None
    assert process.exit_code(proc) is None and proc.returncode is None
    monkeypatch.setattr(process.os, "killpg", real_killpg)
    assert process.stop_group(proc, wait_timeout=2.0) is True
    assert proc.returncode == -9


def test_group_members_ignores_foreign_process_on_leader_pid(monkeypatch):
    # 代表の pid を自分の子でない (親が違う) プロセスが使っていれば代表と見なさず、
    # killpg も回収もしない
    import os

    me = os.getpid()
    out = ("  100     1   100 Ss\n  101   100   100 S\n"
           "  200 %d   200 Z\n  201   200   200 Z+\n" % me)
    monkeypatch.setattr(process, "_PS_CANDIDATES", ("/bin/ps",))
    monkeypatch.setattr(process.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=out.encode()))
    assert process._group_members(100) == [(101, False)]
    assert process._group_members(200) == [(200, True), (201, True)]
    monkeypatch.setattr(process.os, "killpg", lambda *a: pytest.fail("signal を送らない"))
    foreign = SimpleNamespace(pid=100, returncode=None,
                              poll=lambda: pytest.fail("回収しない"))
    assert process.stop_group(foreign, wait_timeout=0.1) is False
    assert process.exit_code(foreign) is None
    assert process.wait_exit(foreign, 0) is None


def test_stop_group_kills_grandchild_left_by_exited_leader():
    proc = _start_sh("sleep 30 & echo $!; exit 0")
    grandchild = int(proc.stdout.readline())
    assert process.wait_exit(proc, 5.0) == 0
    assert process.stop_group(proc, wait_timeout=3.0) is True
    _wait_gone(grandchild)
    assert proc.returncode == 0
    proc.stdout.close()


def test_stop_group_never_signals_group_of_reaped_leader(monkeypatch):
    # 代表を回収済み (returncode あり) なら pgid は他人に再利用されうるので signal は送らない
    sent = []
    monkeypatch.setattr(process.os, "killpg", lambda pgid, sig: sent.append(pgid))
    reaped = SimpleNamespace(pid=424242, returncode=0)
    monkeypatch.setattr(process, "_group_members", lambda pgid: [])
    assert process.stop_group(reaped, wait_timeout=0.1) is True
    monkeypatch.setattr(process, "_group_members", lambda pgid: [(424243, False)])
    assert process.stop_group(reaped, wait_timeout=0.1) is False  # 生きた他人が居ても触らない
    assert sent == []


def test_stop_group_keeps_zombie_when_ps_is_unavailable(monkeypatch, caplog):
    proc = _start_sh("exit 0")
    _wait_zombie(proc)
    monkeypatch.setattr(process, "_PS_CANDIDATES", ("/nonexistent/ps",))
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.stop_group(proc, wait_timeout=0.2) is False
    assert "停止を確認できません" in caplog.text and "ps" in caplog.text
    # 確かめられないあいだは、終了コードも分からないことにして回収しない
    assert process.exit_code(proc) is None and process.wait_exit(proc, 0.2) is None
    assert _still_unreaped(proc)
    monkeypatch.setattr(process, "_PS_CANDIDATES", ("/bin/ps", "/usr/bin/ps"))
    assert process.stop_group(proc, wait_timeout=2.0) is True


def test_stop_group_times_out_when_leader_keeps_running(monkeypatch, caplog):
    proc = _start_sh("sleep 30")
    real_killpg = process.os.killpg
    monkeypatch.setattr(process.os, "killpg", lambda pgid, sig: None)  # signal が効かない
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.stop_group(proc, wait_timeout=0.2) is False
    assert "代表がまだ終了していない" in caplog.text
    assert proc.returncode is None
    monkeypatch.setattr(process.os, "killpg", real_killpg)
    assert process.stop_group(proc, wait_timeout=2.0) is True


def test_stop_group_reports_killpg_error(monkeypatch, caplog):
    import errno

    proc = _start_sh("sleep 30")
    real_killpg = process.os.killpg

    def broken(pgid, sig):
        raise OSError(errno.EINVAL, "dummy killpg failure")

    monkeypatch.setattr(process.os, "killpg", broken)
    with caplog.at_level("WARNING", logger="quotacanvas"):
        assert process.stop_group(proc, wait_timeout=0.2) is False
    assert "dummy killpg failure" in caplog.text
    monkeypatch.setattr(process.os, "killpg", real_killpg)
    assert process.stop_group(proc, wait_timeout=2.0) is True


def test_read_bounded_stops_at_limit():
    """上限を超えた出力は読み続けず、すぐ overflow で打ち切る。"""
    import subprocess as sp

    proc = process.start(
        sp.Popen, ["/bin/sh", "-c", "while :; do printf 'AAAAAAAAAAAAAAAA'; done"],
        stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
    try:
        data, timed_out, overflow = process.read_bounded(
            proc, timeout=10.0, limit=1024)
        assert overflow is True
        assert timed_out is False
        assert len(data) <= 1024  # 1MiB ではなくて limit までしか貯めない
    finally:
        process.stop_group(proc, wait_timeout=2.0)


def test_read_bounded_reads_to_eof():
    import subprocess as sp

    proc = process.start(
        sp.Popen, ["/bin/sh", "-c", "printf 'hello'"],
        stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
    try:
        data, timed_out, overflow = process.read_bounded(
            proc, timeout=5.0, limit=1024)
    finally:
        process.stop_group(proc, wait_timeout=2.0)
    assert (data, timed_out, overflow) == (b"hello", False, False)


def test_read_bounded_reports_timeout():
    import subprocess as sp

    proc = process.start(
        sp.Popen, ["/bin/sh", "-c", "sleep 30"],
        stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
    try:
        data, timed_out, overflow = process.read_bounded(
            proc, timeout=0.2, limit=1024)
    finally:
        process.stop_group(proc, wait_timeout=2.0)
    assert (data, timed_out, overflow) == (b"", True, False)


def test_browser_block_dir_can_be_preserved(monkeypatch, tmp_path):
    """preserve=True にすると、止められない子孫のためにスタブを残せる。"""
    import os

    monkeypatch.setattr(process.tempfile, "gettempdir", lambda: str(tmp_path))
    with process.browser_block_dir(("open",)) as base:
        base.preserve = True
    assert os.path.isdir(base)  # 消さない
    import shutil
    shutil.rmtree(base, ignore_errors=True)


def test_security_boundary_preserves_provider_errors(monkeypatch, mocked_keychain_transport):
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=44, stdout="")
    monkeypatch.setattr(security.subprocess, "run", run)
    assert keychain.read("glm") is None
    with pytest.raises(claude.CredentialError):
        claude.read_claude_credentials()
    assert calls[0][0] == ["security", "find-generic-password", "-a", "glm", "-s", "quota-canvas", "-w"]
    assert calls[1][0] == ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"]


def test_security_unavailable_and_timeout_remain_distinct(monkeypatch, mocked_keychain_transport):
    def fail(*args, **kwargs):
        raise OSError("missing")
    monkeypatch.setattr(security.subprocess, "run", fail)
    with pytest.raises(keychain.KeychainError):
        keychain.read("glm")
    with pytest.raises(claude.CredentialError) as cooling:
        claude.read_claude_credentials()
    assert str(cooling.value) == i18n.t("providers.keychain_unavailable")
    security.note_success()
    with pytest.raises(claude.CredentialError, match="security"):
        claude.read_claude_credentials()
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("security", 1)
    monkeypatch.setattr(security.subprocess, "run", timeout)
    # 直前の OSError で失敗の冷却に入っているので、timeout を試す前に解除する
    # (このテストは 2 種類の文言を比べるため。冷却自体は
    #  test_claude_keychain_guard.py で確かめる。conftest がテスト後に戻す)
    security.note_success()
    with pytest.raises(claude.CredentialError, match="timeout"):
        claude.read_claude_credentials()


def test_language_and_font_candidates_keep_current_behavior(monkeypatch):
    monkeypatch.setattr(appearance, "language_output", lambda: '(\n    "en-US",\n)')
    assert i18n.system_language() == "en"
    def unavailable():
        raise OSError("missing")
    monkeypatch.setattr(appearance, "language_output", unavailable)
    assert i18n.system_language() == "ja"
    assert appearance.font_paths("w8") == (
        appearance.FONT_ROOT + "ヒラギノ角ゴシック W8.ttc",
        appearance.FONT_ROOT + "ヒラギノ角ゴシック W7.ttc",
        appearance.FONT_ROOT + "ヒラギノ角ゴシック W3.ttc",
    )


def test_default_state_paths_share_the_existing_directory():
    from quotacanvas import gate, history, lastgood, periods, refresh, status

    root = paths.data_dir()
    assert history.DEFAULT_PATH == root / "history.jsonl"
    assert periods.DEFAULT_PATH == root / "periods.jsonl"
    assert lastgood.DEFAULT_PATH == root / "last-good.json"
    assert status.STATUS_PATH == root / "status.json"
    assert status.FRAME_PATH == root / "frame.png"
    assert gate.BURN_PATH == root / "routing-burn.json"
    assert refresh.REFRESH_REQUEST_PATH == root / "refresh-request"


def test_turzx_pattern_uses_existing_font_without_usb(monkeypatch):
    from turzx import cli

    img = object()
    font_calls = []
    draw = SimpleNamespace(rectangle=lambda *a, **kw: None, text=lambda *a, **kw: None)
    monkeypatch.setattr(cli.Image, "new", lambda *a, **kw: img)
    monkeypatch.setattr(cli.ImageDraw, "Draw", lambda image: draw)
    monkeypatch.setattr(cli.ImageFont, "truetype", lambda path, size: font_calls.append((path, size)))
    assert cli.test_pattern() is img
    assert font_calls == [("/System/Library/Fonts/Helvetica.ttc", 200),
                          ("/System/Library/Fonts/Helvetica.ttc", 60)]
