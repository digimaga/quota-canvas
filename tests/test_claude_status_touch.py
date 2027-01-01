"""token_refresh = "cli" の /status touch (PTY) のテスト。

claude の代わりに一時ディレクトリの小さな Python スクリプトを PTY で起動する。
実際の claude / キーチェーン / ネットワークには触れない。
"""

from __future__ import annotations

import json
import os
import select
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas.providers import claude

BEFORE = datetime(2026, 10, 25, tzinfo=timezone.utc)
AFTER = BEFORE + timedelta(hours=1)
QUIET = 0.02
CHILD_WAIT = 10

# 共通部: 起動引数を記録し、-p なら "exec" として exit 0。対話なら受け取った入力を残す。
_FAKE_PREAMBLE = """#!{python}
import json, os, signal, subprocess, sys, time, tty
LOG = {log!r}
def record(**item):
    with open(LOG, "a") as f:
        f.write(json.dumps(item) + "\\n")
record(argv=sys.argv[1:], cwd=os.getcwd(), pid=os.getpid(), tty=os.isatty(0),
       env=sorted(os.environ), entries=os.listdir("."))
if "-p" in sys.argv:
    sys.exit(0)
tty.setraw(0)
def say(text):
    os.write(1, text.encode() if isinstance(text, str) else text)
def read_until(end):
    data = b""
    while not data.endswith(end):
        chunk = os.read(0, 1)
        if not chunk:
            sys.exit(3)
        data += chunk
        record(byte=chunk.decode("latin-1"))
    return data
def park(until=None):
    # これ以降は意図して PTY へ出力しない。
    with open(LOG + ".parked", "w"):
        pass
    if until is not None:
        read_until(until)
    time.sleep(60)
"""

# /status を受け付けて実行するところまで (入力欄の表示つき)
SUBMIT = """
say("> ready")
read_until(b"/status")
say("\\r\\n> /status")
read_until(b"\\r")
"""

NORMAL = """
say("\\x1b]7501;?\\x1b\\\\")
say("\\x1b[2J\\x1b[1;1H> ready \\x1b[6n")
read_until(b"\\x1b[1;9R")  # カーソル位置の問い合わせには再現した画面の位置が返る
read_until(b"/status")
say("\\r\\n> /status")
read_until(b"\\r")
say("\\r\\nVersion 1.0")
read_until(b"/exit")
say("\\r\\n> /exit")
read_until(b"\\r")
"""


class Fake:
    def __init__(self, tmp_path, body):
        self.log = tmp_path / "fake.log"
        self.parked = tmp_path / "fake.log.parked"
        self.path = tmp_path / "claude"
        self.path.write_text(_FAKE_PREAMBLE.format(python=sys.executable, log=str(self.log))
                             + textwrap.dedent(body))
        self.path.chmod(0o755)

    def records(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def launches(self):
        return [r for r in self.records() if "argv" in r]

    def typed(self):
        return "".join(r["byte"] for r in self.records() if "byte" in r)


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    # Python 3.11 / 3.12 の macOS と同じく os.waitid が無い状態で試す
    monkeypatch.delattr(os, "waitid", raising=False)
    for name, value in (("_refresh_mode", "cli"), ("_cooldown_until", None),
                        ("_last_not_found", None), ("_soon_retries", 0), ("_child", None),
                        ("_status_child", None),
                        ("STATUS_TIMEOUT", 15.0), ("STATUS_STARTUP_QUIET", QUIET),
                        ("STATUS_INPUT_QUIET", QUIET), ("STATUS_QUIET", QUIET),
                        ("STATUS_MIN_HOLD", QUIET), ("STATUS_EXIT_GRACE", CHILD_WAIT)):
        monkeypatch.setattr(claude, name, value)
    monkeypatch.setattr(claude, "_read_keychain_payload",
                        lambda: pytest.fail("実キーチェーンに触れてはいけない"))
    expiries = iter([BEFORE, AFTER])
    monkeypatch.setattr(claude, "_current_expiry", lambda: next(expiries))


def install(monkeypatch, tmp_path, body):
    fake = Fake(tmp_path, body)
    monkeypatch.setattr(claude, "_find_claude_cli", lambda path: str(fake.path))
    return fake


def expire(monkeypatch, *values):
    expiries = iter(values)
    monkeypatch.setattr(claude, "_current_expiry", lambda: next(expiries))


def wait_for_output(session):
    assert select.select([session.fd], [], [], CHILD_WAIT)[0], "子の PTY 出力が届かない"


def release_output(session):
    """偽 CLI が信号待ちにした画面を出させ、PTY で読めるまで待つ。"""
    os.kill(session.proc.pid, signal.SIGUSR1)
    wait_for_output(session)


def spy_sent(monkeypatch, *, wait_after=None):
    """親が PTY へ送ったもの。子は直後に強制終了されうるので、子の記録より確実。"""
    sent = []
    original = claude._PtySession.send

    def send(session, data):
        sent.append(data)
        original(session, data)
        if data == wait_after:
            wait_for_output(session)

    monkeypatch.setattr(claude._PtySession, "send", send)
    return sent


def expire_after_idle(monkeypatch, fake):
    """偽 CLI の出力完了と、画面の静止を判定する時間を確保してから期限を進める。"""
    original = claude._PtySession._read
    output = bytearray()
    idle_since = None

    def read(session, wait):
        nonlocal idle_since
        started = time.monotonic()
        chunk = original(session, wait)
        if chunk:
            output.extend(chunk)
            idle_since = None
        elif chunk == b"" and wait > 0 and fake.parked.exists():
            if idle_since is None:
                idle_since = started
            elif started - idle_since >= QUIET:
                # 静止を判定できるだけ待ったあと、実装がもう一度読み取りを試みた。
                session.deadline = min(session.deadline, time.monotonic())
        return chunk

    monkeypatch.setattr(claude._PtySession, "_read", read)
    return output


def assert_status_echo_blocks_enter(monkeypatch, tmp_path, reply, *, advanced=False):
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say(%r)
    park(b"\\x1b")
    """ % reply)
    expire(monkeypatch, BEFORE, AFTER if advanced else BEFORE)
    sent = spy_sent(monkeypatch)
    output = expire_after_idle(monkeypatch, fake)

    assert claude._refresh_via_cli() is advanced
    assert b"> ready" + reply in output
    assert sent == [b"/status", b"\x1b"]
    assert fake.typed() in ("/status", "/status\x1b")
    assert len(fake.launches()) == 1


def is_zombie(pid):
    """回収されずにゾンビとして残っているか (ps で見る)。"""
    stat_field = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)],
                                capture_output=True, text=True).stdout
    return "Z" in stat_field


def assert_gone(pid):
    """プロセスが消えるまで少し待つ (孫は init の回収を待つ必要がある)。"""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    pytest.fail("pid %d が残っている" % pid)


def test_status_is_sent_over_pty_without_model_call(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy")

    assert claude._refresh_via_cli() is True

    [launch] = fake.launches()  # claude -p は起動しない
    assert launch["argv"] == ["--setting-sources", "project", "--strict-mcp-config",
                              "--no-chrome"]
    assert launch["tty"] is True
    assert "ANTHROPIC_API_KEY" not in launch["env"]
    assert {"TERM", "DISABLE_AUTOUPDATER"} <= set(launch["env"])
    assert fake.typed() == "\x1b[1;9R/status\r\x1b/exit\r"
    base = tmp_path / "Library" / "Caches" / "quota-canvas"
    assert os.path.realpath(launch["cwd"]) == os.path.realpath(base / "claude-status")
    assert stat.S_IMODE(os.stat(launch["cwd"]).st_mode) == 0o700
    assert os.listdir(base) == ["claude-status"]  # 一時ディレクトリは残さない
    assert claude._child is None and claude._status_child is None
    assert claude._cooldown_until is not None
    assert claude._refresh_via_cli() is False  # クールダウン中は起動しない
    assert len(fake.launches()) == 1


def test_status_directory_is_emptied_before_launch(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL)
    status = tmp_path / "Library" / "Caches" / "quota-canvas" / "claude-status"
    (status / ".claude").mkdir(parents=True)
    (status / ".claude" / "settings.json").write_text("{}")
    (status / "CLAUDE.md").write_text("stale")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    (status / "link").symlink_to(outside, target_is_directory=True)

    assert claude._refresh_via_cli() is True
    assert fake.launches()[0]["entries"] == []
    assert (outside / "keep").is_file()


def test_symlink_status_directory_prevents_launch(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL)
    base = tmp_path / "Library" / "Caches" / "quota-canvas"
    base.mkdir(parents=True, mode=0o700)
    (tmp_path / "target").mkdir()
    (base / "claude-status").symlink_to(tmp_path / "target", target_is_directory=True)

    assert claude._refresh_via_cli() is False
    assert fake.launches() == []
    assert claude._cooldown_until is None


def test_unadvanced_expiry_is_failure_with_short_retry(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL)
    monkeypatch.setattr(claude, "_current_expiry", lambda: BEFORE)

    assert claude._refresh_via_cli() is False
    assert len(fake.launches()) == 1  # 更新されないだけでは claude -p に切り替えない
    assert claude._soon_retries == 1


def test_clean_exit_after_status_counts_as_completed(monkeypatch, tmp_path):
    install(monkeypatch, tmp_path, SUBMIT)
    assert claude._refresh_via_cli() is True


@pytest.mark.parametrize("body", [
    'sys.exit(0)',                                        # 入力前に終了
    SUBMIT + 'sys.exit(1)',                               # /status の後に異常終了
])
def test_bad_exit_is_failure(monkeypatch, tmp_path, body):
    fake = install(monkeypatch, tmp_path, body)
    assert claude._refresh_via_cli() is False
    assert len(fake.launches()) == 1
    assert claude._child is None


@pytest.mark.parametrize("dialog", [
    "Do you trust the files in this folder?",
    "Quick\\x1b[1Csafety\\x1b[1Ccheck:",
    "Press Enter to continue",
    "Select login method:",
])
def test_dialog_is_escaped_never_accepted_and_never_runs_exec(monkeypatch, tmp_path, dialog):
    fake = install(monkeypatch, tmp_path,
                   'say("%s")\nread_until(b"\\x1b")\ntime.sleep(60)\n' % dialog)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False  # /status 前に止まれば期限に関係なく失敗

    assert sent == [b"\x1b"]
    [launch] = fake.launches()
    assert "-p" not in launch["argv"]
    assert "--dangerously-skip-permissions" not in launch["argv"]
    assert_gone(launch["pid"])
    assert claude._child is None


@pytest.mark.parametrize("advanced", [False, True])
def test_dialog_after_typing_blocks_enter(monkeypatch, tmp_path, advanced):
    assert_status_echo_blocks_enter(monkeypatch, tmp_path,
                                    b"\r\n> /status\r\nEnter to confirm", advanced=advanced)


def test_pty_unavailable_fails_without_exec(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL)

    def no_pty():
        raise OSError("no pty")

    monkeypatch.setattr(claude.os, "openpty", no_pty)
    assert claude._refresh_via_cli() is False
    assert fake.launches() == []
    assert claude._cooldown_until is None


def test_exec_mode_skips_status(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL)
    claude.set_token_refresh("exec")
    assert claude._refresh_via_cli() is True
    [launch] = fake.launches()
    assert "-p" in launch["argv"] and launch["tty"] is False


def test_timeout_kills_process_group(monkeypatch, tmp_path, caplog):
    """出力が止まらないまま上限に達したら、孫ごと killpg して失敗にする。"""
    fake = install(monkeypatch, tmp_path, """
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    record(child=child.pid)
    while True:
        say(".")
        time.sleep(0.05)
    """)
    monkeypatch.setattr(claude, "STATUS_STARTUP_QUIET", 0.4)
    original = claude._PtySession._take

    def take(session, chunk):
        if (session.output + chunk).count(b".") >= 3:
            # 孫の起動後に出力が続いているあいだに、実装の全体上限に到達させる。
            session.deadline = time.monotonic()
        return original(session, chunk)

    monkeypatch.setattr(claude._PtySession, "_take", take)

    assert claude._refresh_via_cli() is False
    assert "(timeout)" in caplog.text

    [launch] = fake.launches()
    assert fake.typed() == ""
    assert_gone(launch["pid"])
    [grandchild] = [r["child"] for r in fake.records() if "child" in r]
    assert_gone(grandchild)
    assert claude._child is None


def test_output_limit_kills_session(monkeypatch, tmp_path, caplog):
    fake = install(monkeypatch, tmp_path, 'while True:\n    say("x" * 4096)\n')
    monkeypatch.setattr(claude, "STATUS_MAX_OUTPUT", 20000)

    assert claude._refresh_via_cli() is False
    assert "overflow" in caplog.text
    [launch] = fake.launches()
    assert_gone(launch["pid"])


def test_hung_exit_is_killed_after_grace(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, NORMAL + "park()\n")
    expire_after_idle(monkeypatch, fake)

    assert claude._refresh_via_cli() is True  # /status 自体は完了している
    assert fake.parked.is_file() and fake.typed().endswith("/exit\r")
    assert_gone(fake.launches()[0]["pid"])
    assert claude._child is None


def test_off_during_session_kills_child_and_does_not_fall_back(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, 'say("ready")\ntime.sleep(60)\n')
    ready = threading.Event()
    original = claude._PtySession._take

    def take(session, chunk):
        result = original(session, chunk)
        if b"ready" in session.output:
            ready.set()
        return result

    monkeypatch.setattr(claude._PtySession, "_take", take)
    result = []
    thread = threading.Thread(target=lambda: result.append(claude._refresh_via_cli()))
    thread.start()
    try:
        assert ready.wait(CHILD_WAIT), "子の起動表示が届かない"
    finally:
        claude.set_token_refresh("off")
        thread.join(CHILD_WAIT)

    assert not thread.is_alive()
    assert result == [False]
    assert len(fake.launches()) == 1
    assert_gone(fake.launches()[0]["pid"])


@pytest.mark.parametrize("dialog", ["Do you trust the files in this folder?",
                                    "Some unknown question\\r\\n\u276f 1. Yes"])
def test_late_dialog_receives_neither_status_nor_enter(monkeypatch, tmp_path, dialog):
    """起動表示のあと静止し、遅れて確認画面が出ても何も打ち込まない。"""
    fake = install(monkeypatch, tmp_path, """
    signal.signal(signal.SIGUSR1, lambda *_: say("\\r\\n%s"))
    say("Welcome to Claude Code")
    read_until(b"\\x1b")
    time.sleep(60)
    """ % dialog)
    sessions = []
    original = claude._PtySession.shows

    def shows(session, line, *, only=False):
        result = original(session, line, only=only)
        if not sessions and b"Welcome to Claude Code" in session.output:
            # 確認画面のない起動画面が静止し、入力欄を調べた直後にダイアログが届く。
            sessions.append(session)
            release_output(session)
        return result

    monkeypatch.setattr(claude._PtySession, "shows", shows)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False

    assert sent == [b"\x1b"]
    [session] = sessions
    assert session.blocked()
    assert len(fake.launches()) == 1


def test_control_only_output_does_not_count_as_screen(monkeypatch, tmp_path):
    controls = b"\x1b[2J\x1b[?25l"
    fake = install(monkeypatch, tmp_path, f"say({controls!r})\npark()\n")
    sent = spy_sent(monkeypatch)
    output = expire_after_idle(monkeypatch, fake)

    assert claude._refresh_via_cli() is False

    assert sent == []
    assert output == controls
    assert len(fake.launches()) == 1


@pytest.mark.parametrize("reply", [
    b"",                                                   # 何も表示されない
    b"\r\nunknown command /status",                        # 入力欄ではない場所
    b"\x1b[2J\x1b[1;1H> /status\x1b[2J\x1b[1;1Hwait",     # 表示後に消えた
])
@pytest.mark.parametrize("advanced", [False, True])
def test_enter_requires_echo_in_input_line(monkeypatch, tmp_path, reply, advanced):
    assert_status_echo_blocks_enter(monkeypatch, tmp_path, reply, advanced=advanced)


def test_echo_drawn_with_cursor_moves_in_box_sends_enter(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, """
    say("\\x1b[?1049h\\x1b[10;1H\u2502\\x1b[1C\u276f\\xa0Try something\\x1b[10;40H\u2502")
    read_until(b"/status")
    say("\\x1b[10;5H\\x1b[K")
    for i, ch in enumerate("/status"):
        say("\\x1b[10;%dH%s" % (5 + i, ch))
    say("\\x1b[10;40H\u2502")
    read_until(b"\\r")
    """)
    sent = spy_sent(monkeypatch)
    assert claude._refresh_via_cli() is True
    assert sent[:2] == [b"/status", b"\r"]
    assert len(fake.launches()) == 1


def test_dialog_after_enter_succeeds_when_expiry_advanced(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, SUBMIT + """
say("\\r\\nSelect login method:")
read_until(b"\\x1b")
time.sleep(60)
""")
    sent = spy_sent(monkeypatch, wait_after=b"\r")
    assert claude._refresh_via_cli() is True
    assert sent == [b"/status", b"\r", b"\x1b"]
    assert len(fake.launches()) == 1
    assert claude._soon_retries == 0


def test_exit_enter_requires_echo(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, SUBMIT + 'read_until(b"/exit")\npark()\n')
    sent = spy_sent(monkeypatch)
    expire_after_idle(monkeypatch, fake)

    assert claude._refresh_via_cli() is True

    assert sent == [b"/status", b"\r", b"\x1b", b"/exit"]
    assert fake.parked.is_file() and fake.typed() == "/status\r\x1b/exit"
    assert_gone(fake.launches()[0]["pid"])


@pytest.mark.parametrize("ending, ok", [
    ('read_until(b"/exit")\nsay("\\r\\n> /exit")\nread_until(b"\\r")\n', True),
    ('sys.exit(0)\n', True),
    ('sys.exit(1)\n', False),
])
def test_grandchild_is_killed_after_parent_exits(monkeypatch, tmp_path, ending, ok):
    """親が自分で終了して孫だけ残っても、プロセスグループごと止める。"""
    fake = install(monkeypatch, tmp_path, """
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    record(child=child.pid)
    """ + textwrap.indent(SUBMIT + ending, "    "))

    assert claude._refresh_via_cli() is ok

    [grandchild] = [r["child"] for r in fake.records() if "child" in r]
    assert_gone(grandchild)
    assert claude._child is None and claude._status_child is None


def test_unconfirmed_group_stays_tracked_as_zombie_and_blocks_next_launch(monkeypatch, tmp_path):
    # ps で残りを確かめられないあいだは代表を回収せず (ゾンビのまま pid / pgid を
    # 押さえて) 追跡し続け、次の起動を見送る。確かめられたら回収して手放す
    fake = install(monkeypatch, tmp_path, NORMAL)
    calls = []
    original = claude._PtySession._ended

    def ended(session):
        # PTY が閉じてから、ps が復旧するまでの待ちだけ短縮する。
        session.deadline = time.monotonic()
        return original(session)

    try:
        with monkeypatch.context() as unavailable:
            unavailable.setattr(claude.process, "_group_members", calls.append)
            unavailable.setattr(claude.process, "KILL_WAIT_TIMEOUT", 0.3)
            unavailable.setattr(claude._PtySession, "_ended", ended)
            assert claude._refresh_via_cli() is True
            pid = fake.launches()[0]["pid"]
            proc = claude._status_child
            assert proc is not None and proc.pid == pid and set(calls) == {pid}
            assert proc.returncode is None and is_zombie(pid)  # 回収していない
            assert fake.typed() == "\x1b[1;9R/status\r\x1b/exit\r"

            monkeypatch.setattr(claude, "_cooldown_until", None)
            assert claude._refresh_via_cli() is False  # 止め直せないあいだは起動しない
            assert len(fake.launches()) == 1 and claude._status_child is proc
    finally:
        claude.set_token_refresh("off")  # ps が復旧すれば off でも止め直せる
    assert claude._status_child is None and proc.returncode == 0


def test_stop_failure_exception_in_session_still_stops_group(monkeypatch, tmp_path):
    # 画面操作の途中で例外が出ても、finally でグループごと止めて追跡を手放す
    fake = install(monkeypatch, tmp_path, """
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    record(child=child.pid)
    say("> ready")
    time.sleep(60)
    """)

    seen = []

    def boom(session):
        wait_for_output(session)  # 孫の PID を記録したあとに起動表示が届く
        seen.append(session.proc.pid)
        raise RuntimeError("dummy")

    monkeypatch.setattr(claude, "_drive_status", boom)
    with pytest.raises(RuntimeError):
        claude._refresh_via_cli()
    [launch] = fake.launches()
    assert seen == [launch["pid"]]
    assert_gone(launch["pid"])
    [grandchild] = [r["child"] for r in fake.records() if "child" in r]
    assert_gone(grandchild)
    assert claude._status_child is None


# --- Enter を送らない画面 (fake 出力) -------------------------------------------


@pytest.mark.parametrize("reply", [
    b"\r\n> /status\x1b[?2027h",                  # 未対応の端末制御 (モード 2027 の有効化)
    b"\r\n> /status\x1bP1;1q#0\x1b\\",            # 画像 (sixel) の DCS
    b"\r\n> /status\x1b[5i",                      # 印刷制御 (未対応の CSI)
    b"\r\n> /status\x1b[1;2;3\x07",               # 途中で切れた制御列
    b"\r\n> /status\x1b]7501;1\x1b\\",            # 本文が ? ではない 7501 OSC
    b"\r\n> /status\x1b]7501;? \x1b\\",           # 本文が正確に 7501;? ではない
    b"\r\n> /status\x1b]7502;?\x1b\\",            # 別の番号の OSC
])
def test_unknown_control_blocks_enter(monkeypatch, tmp_path, reply):
    assert_status_echo_blocks_enter(monkeypatch, tmp_path, reply)


@pytest.mark.parametrize("reply", [
    "\r\n> /status\x1b[1G> /st\x1b[K",                  # 描き直しで文字が欠けた
    "\r\n> /status\x1b[2;3H/stop  ",                   # カーソル移動で入力欄が上書きされた
    "\r\n> /status\r\n> /status",                      # 同じ入力欄が 2 行ある
    "\r\n\u0301\b> /status",                          # 幅の不確かな文字のあとで桁位置が確かでない
    "\x1b[1;2H\u0301" + "x" * 160 + "\r\n> /status",    # 不確かな文字のあと行末で折り返した
    "\x1b[1;2H\U0001f44d\U0001f3fd" + "x" * 160 + "\r\n> /status",  # 肌色修飾つき絵文字のあと
    "\r\n> /status\r\n\u276f 1. Yes\r\n  2. No",        # 入力欄は残ったまま選択肢が重なった
    "\r\n> /status\x1b[5;1H\u2502 \u276f 2) Continue \u2502",  # 枠の中の選択肢
])
def test_redrawn_or_uncertain_echo_blocks_enter(monkeypatch, tmp_path, reply):
    assert_status_echo_blocks_enter(monkeypatch, tmp_path, reply.encode())


@pytest.mark.parametrize("tail", [b"\x1b[", b"\x1b]0;title", b"\x1bP+q", b"\xe3\x81"])
def test_partial_control_or_utf8_at_quiet_holds_enter(monkeypatch, tmp_path, tail):
    """読み切った時点で制御列や UTF-8 の 1 文字が途中なら、Enter を送らない。"""
    assert_status_echo_blocks_enter(monkeypatch, tmp_path, b"\r\n> /status" + tail)


def test_dialog_found_only_on_rendered_screen_blocks_enter(monkeypatch, tmp_path):
    # 出力の順番では目印にならず、カーソル移動で描いた画面にだけ現れる確認画面
    assert_status_echo_blocks_enter(monkeypatch, tmp_path,
                                    b"\r\n> /status\x1b[5;10Hconfirm\x1b[5;1HEnter to")


def test_redraw_after_quiet_waits_again_before_enter(monkeypatch, tmp_path):
    # 静止のあと遅れて描き直しが届いても、読み切って落ち着いてから Enter を送る
    fake = install(monkeypatch, tmp_path, """
    signal.signal(signal.SIGUSR1, lambda *_: say("\\x1b[2K\\r> /status"))
    say("> ready")
    read_until(b"/status")
    say("\\r\\n> /status")
    read_until(b"\\r")
    """)
    checks = []
    redrawn_at = None
    original = claude._PtySession.confirm_enter

    def confirm_enter(session, line):
        nonlocal redrawn_at
        if redrawn_at is None:
            release_output(session)
        else:
            assert time.monotonic() - redrawn_at >= QUIET
        result = original(session, line)
        if redrawn_at is None:
            assert b"\x1b[2K\r> /status" in session.output
            redrawn_at = time.monotonic()
        checks.append(result)
        return result

    monkeypatch.setattr(claude._PtySession, "confirm_enter", confirm_enter)
    sent = spy_sent(monkeypatch, wait_after=b"\r")
    assert claude._refresh_via_cli() is True
    assert checks == [None, True]
    assert sent == [b"/status", b"\r"]
    assert fake.typed() == "/status\r"
    assert len(fake.launches()) == 1


# ----------------------------------------------------------- 同期出力 (?2026)

@pytest.mark.parametrize("body, typed", [
    # 入力欄は見えるが、同期出力が閉じないまま止まった: /status も打たない
    ("""
    say("\\x1b[?2026h> ready")
    park()
    """, False),
    # /status を打ったあとの描き直しが同期出力の途中で止まった: Enter は送らない
    ("""
    say("> ready")
    read_until(b"/status")
    say("\\x1b[?2026h\\r\\n> /status")
    park()
    """, True),
], ids=["before_typing", "after_typing"])
def test_unclosed_synchronized_output_never_gets_enter(monkeypatch, tmp_path, body, typed):
    fake = install(monkeypatch, tmp_path, body)
    expire(monkeypatch, BEFORE, BEFORE)
    sent = spy_sent(monkeypatch)
    output = expire_after_idle(monkeypatch, fake)

    assert claude._refresh_via_cli() is False
    assert sent == ([b"/status", b"\x1b"] if typed else [b"\x1b"])  # Escape だけ
    assert b"\x1b[?2026h" in output
    assert fake.typed() == ("/status" if typed else "")
    assert len(fake.launches()) == 1
    assert claude._status_child is None
    assert_gone(fake.launches()[0]["pid"])


def test_closed_synchronized_output_allows_enter(monkeypatch, tmp_path):
    body = NORMAL.replace('say("\\r\\n> /status")',
                          'say("\\x1b[?2026h\\r\\n> /status\\x1b[?2026l")')
    assert body != NORMAL
    fake = install(monkeypatch, tmp_path, body)

    assert claude._refresh_via_cli() is True
    assert fake.typed() == "\x1b[1;9R/status\r\x1b/exit\r"


# ----------------------------------------------------------- off と起動の競合

def test_off_between_launch_and_tracking_stops_status_child(monkeypatch, tmp_path):
    """Popen から _status_child 登録までのあいだに off になっても、子を残さない。

    off の停止処理からはまだ見えない子なので、登録時に off を見た更新スレッドが
    画面を操作せずにすぐ止める。
    """
    install(monkeypatch, tmp_path, NORMAL)
    procs = []
    real_start = claude.process.start

    def start_then_off(popen, argv, **kwargs):
        proc = real_start(popen, argv, **kwargs)
        procs.append(proc)
        claude.set_token_refresh("off")  # 別スレッドの off が登録の前に割り込んだ
        assert claude._status_child is None
        return proc

    monkeypatch.setattr(claude.process, "start", start_then_off)
    monkeypatch.setattr(claude, "_drive_status",
                        lambda session: pytest.fail("off のあとは画面を操作しない"))

    assert claude._refresh_via_cli() is False
    [proc] = procs
    assert proc.returncode is not None  # 止めて回収した
    assert claude._status_child is None
    assert_gone(proc.pid)
