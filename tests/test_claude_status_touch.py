"""token_refresh = "cli" の /status touch (PTY) のテスト。

claude の代わりに一時ディレクトリの小さな Python スクリプトを PTY で起動する。
実際の claude / キーチェーン / ネットワークには触れない。
"""

from __future__ import annotations

import json
import os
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
"""

# /status を受け付けて実行するところまで (入力欄の表示つき)
SUBMIT = """
say("> ready")
read_until(b"/status")
say("\\r\\n> /status")
read_until(b"\\r")
"""

NORMAL = """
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
                        ("STATUS_TIMEOUT", 15.0), ("STATUS_STARTUP_QUIET", 0.4),
                        ("STATUS_INPUT_QUIET", 0.2), ("STATUS_QUIET", 0.3),
                        ("STATUS_MIN_HOLD", 0.3), ("STATUS_EXIT_GRACE", 2.0)):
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


def spy_sent(monkeypatch):
    """親が PTY へ送ったもの。子は直後に強制終了されうるので、子の記録より確実。"""
    sent = []
    original = claude._PtySession.send

    def send(session, data):
        sent.append(data)
        original(session, data)

    monkeypatch.setattr(claude._PtySession, "send", send)
    return sent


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
    assert launch["argv"] == ["--setting-sources", "project", "--strict-mcp-config"]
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
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say("\\r\\n> /status\\r\\nEnter to confirm")
    time.sleep(60)
    """)
    expire(monkeypatch, BEFORE, AFTER if advanced else BEFORE)
    sent = spy_sent(monkeypatch)
    assert claude._refresh_via_cli() is advanced
    assert sent == [b"/status", b"\x1b"]
    assert len(fake.launches()) == 1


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


def test_timeout_kills_process_group(monkeypatch, tmp_path):
    """出力が止まらないまま上限に達したら、孫ごと killpg して失敗にする。"""
    fake = install(monkeypatch, tmp_path, """
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    record(child=child.pid)
    while True:
        say(".")
        time.sleep(0.05)
    """)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 3.0)

    assert claude._refresh_via_cli() is False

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
    fake = install(monkeypatch, tmp_path, NORMAL + "time.sleep(60)\n")
    monkeypatch.setattr(claude, "STATUS_EXIT_GRACE", 0.5)

    assert claude._refresh_via_cli() is True  # /status 自体は完了している
    assert_gone(fake.launches()[0]["pid"])
    assert claude._child is None


def test_off_during_session_kills_child_and_does_not_fall_back(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, 'say("ready")\ntime.sleep(60)\n')
    monkeypatch.setattr(claude, "STATUS_STARTUP_QUIET", 10.0)
    result = []
    thread = threading.Thread(target=lambda: result.append(claude._refresh_via_cli()))
    thread.start()
    deadline = time.monotonic() + 5
    while not fake.launches() and time.monotonic() < deadline:
        time.sleep(0.05)

    claude.set_token_refresh("off")
    thread.join(10)

    assert result == [False]
    assert len(fake.launches()) == 1
    assert_gone(fake.launches()[0]["pid"])


@pytest.mark.parametrize("dialog", ["Do you trust the files in this folder?",
                                    "Some unknown question\\r\\n\u276f 1. Yes"])
def test_late_dialog_receives_neither_status_nor_enter(monkeypatch, tmp_path, dialog):
    """起動表示のあと静止し、遅れて確認画面が出ても何も打ち込まない。"""
    fake = install(monkeypatch, tmp_path, """
    say("Welcome to Claude Code")
    time.sleep(1.2)
    say("\\r\\n%s")
    read_until(b"\\x1b")
    time.sleep(60)
    """ % dialog)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 3.0)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False

    assert sent == [b"\x1b"]
    assert len(fake.launches()) == 1


def test_control_only_output_does_not_count_as_screen(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, 'say("\\x1b[2J\\x1b[?25l")\ntime.sleep(60)\n')
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 2.0)

    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False

    assert sent == []
    assert len(fake.launches()) == 1


@pytest.mark.parametrize("reply", [
    "",                                                 # 何も表示されない
    "\\r\\nunknown command /status",                    # 入力欄ではない場所
    "\\x1b[2J\\x1b[1;1H> /status\\x1b[2J\\x1b[1;1Hwait",  # 表示後に消えた
])
@pytest.mark.parametrize("advanced", [False, True])
def test_enter_requires_echo_in_input_line(monkeypatch, tmp_path, reply, advanced):
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say("%s")
    read_until(b"\\x1b")
    time.sleep(60)
    """ % reply)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 3.0)
    expire(monkeypatch, BEFORE, AFTER if advanced else BEFORE)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is advanced

    assert sent == [b"/status", b"\x1b"]
    assert len(fake.launches()) == 1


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
    sent = spy_sent(monkeypatch)
    assert claude._refresh_via_cli() is True
    assert sent == [b"/status", b"\r", b"\x1b"]
    assert len(fake.launches()) == 1
    assert claude._soon_retries == 0


def test_exit_enter_requires_echo(monkeypatch, tmp_path):
    fake = install(monkeypatch, tmp_path, SUBMIT + "time.sleep(60)\n")
    monkeypatch.setattr(claude, "STATUS_EXIT_GRACE", 0.5)

    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is True

    assert sent == [b"/status", b"\r", b"\x1b", b"/exit"]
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
    real_members = claude.process._group_members
    calls = []
    monkeypatch.setattr(claude.process, "_group_members",
                        lambda pgid: calls.append(pgid) and None)
    monkeypatch.setattr(claude.process, "KILL_WAIT_TIMEOUT", 0.3)

    assert claude._refresh_via_cli() is True
    pid = fake.launches()[0]["pid"]
    proc = claude._status_child
    assert proc is not None and proc.pid == pid and set(calls) == {pid}
    assert proc.returncode is None and is_zombie(pid)  # 回収していない

    monkeypatch.setattr(claude, "_cooldown_until", None)
    assert claude._refresh_via_cli() is False  # 止め直せないあいだは起動しない
    assert len(fake.launches()) == 1 and claude._status_child is proc

    monkeypatch.setattr(claude.process, "_group_members", real_members)
    claude.set_token_refresh("off")  # atexit / off でも止め直す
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
        deadline = time.monotonic() + 5
        while not [r for r in fake.records() if "child" in r] and time.monotonic() < deadline:
            time.sleep(0.05)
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
    "\\r\\n> /status\\x1b[?2027h",                 # 未対応の端末制御 (モード 2027 の有効化)
    "\\r\\n> /status\\x1bP1;1q#0\\x1b\\\\",           # 画像 (sixel) の DCS
    "\\r\\n> /status\\x1b[5i",                     # 印刷制御 (未対応の CSI)
    "\\r\\n> /status\\x1b[1;2;3\\x07",                # 途中で切れた制御列
])
def test_unknown_control_blocks_enter(monkeypatch, tmp_path, reply):
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say("%s")
    read_until(b"\\x1b")
    time.sleep(60)
    """ % reply)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 3.0)
    expire(monkeypatch, BEFORE, BEFORE)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False
    assert sent == [b"/status", b"\x1b"]
    assert len(fake.launches()) == 1


@pytest.mark.parametrize("reply", [
    "\\r\\n> /status\\x1b[1G> /st\\x1b[K",            # 描き直しで文字が欠けた
    "\\r\\n> /status\\x1b[2;3H/stop  ",                 # カーソル移動で入力欄が上書きされた
    "\\r\\n> /status\\r\\n> /status",                  # 同じ入力欄が 2 行ある
    "\\r\\n\\u0301\\b> /status",                        # 幅の不確かな文字のあとで桁位置が確かでない
    "\\x1b[1;2H\\u0301" + "x" * 160 + "\\r\\n> /status",  # 不確かな文字のあと行末で折り返した
    "\\x1b[1;2H\\U0001f44d\\U0001f3fd" + "x" * 160 + "\\r\\n> /status",  # 肌色修飾つき絵文字のあと
    "\\r\\n> /status\\r\\n\\u276f 1. Yes\\r\\n  2. No",  # 入力欄は残ったまま選択肢が重なった
    "\\r\\n> /status\\x1b[5;1H\\u2502 \\u276f 2) Continue \\u2502",  # 枠の中の選択肢
])
def test_redrawn_or_uncertain_echo_blocks_enter(monkeypatch, tmp_path, reply):
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say("%s")
    read_until(b"\\x1b")
    time.sleep(60)
    """ % reply)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 3.0)
    expire(monkeypatch, BEFORE, BEFORE)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False
    assert b"\r" not in sent and sent[0] == b"/status"
    assert len(fake.launches()) == 1


@pytest.mark.parametrize("tail", [b"\x1b[", b"\x1b]0;title", b"\x1bP+q", b"\xe3\x81"])
def test_partial_control_or_utf8_at_quiet_holds_enter(monkeypatch, tmp_path, tail):
    """読み切った時点で制御列や UTF-8 の 1 文字が途中なら、Enter を送らない。"""
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say(b"\\r\\n> /status" + %r)
    read_until(b"\\x1b")
    time.sleep(60)
    """ % tail)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 3.0)
    expire(monkeypatch, BEFORE, BEFORE)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False
    assert sent == [b"/status", b"\x1b"]
    assert len(fake.launches()) == 1


def test_dialog_found_only_on_rendered_screen_blocks_enter(monkeypatch, tmp_path):
    # 出力の順番では目印にならず、カーソル移動で描いた画面にだけ現れる確認画面
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say("\\r\\n> /status\\x1b[5;10Hconfirm\\x1b[5;1HEnter to")
    read_until(b"\\x1b")
    time.sleep(60)
    """)
    expire(monkeypatch, BEFORE, BEFORE)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False
    assert sent == [b"/status", b"\x1b"]
    assert len(fake.launches()) == 1


def test_redraw_after_quiet_waits_again_before_enter(monkeypatch, tmp_path):
    # 静止のあと遅れて描き直しが届いても、読み切って落ち着いてから Enter を送る
    fake = install(monkeypatch, tmp_path, """
    say("> ready")
    read_until(b"/status")
    say("\\r\\n> /status")
    time.sleep(0.3)
    say("\\x1b[2K\\r> /status")
    read_until(b"\\r")
    """)
    sent = spy_sent(monkeypatch)
    assert claude._refresh_via_cli() is True
    assert sent[:2] == [b"/status", b"\r"]
    assert len(fake.launches()) == 1


# ----------------------------------------------------------- 同期出力 (?2026)

@pytest.mark.parametrize("body, typed", [
    # 入力欄は見えるが、同期出力が閉じないまま止まった: /status も打たない
    ("""
    say("\\x1b[?2026h> ready")
    time.sleep(60)
    """, False),
    # /status を打ったあとの描き直しが同期出力の途中で止まった: Enter は送らない
    ("""
    say("> ready")
    read_until(b"/status")
    say("\\x1b[?2026h\\r\\n> /status")
    time.sleep(60)
    """, True),
], ids=["before_typing", "after_typing"])
def test_unclosed_synchronized_output_never_gets_enter(monkeypatch, tmp_path, body, typed):
    fake = install(monkeypatch, tmp_path, body)
    monkeypatch.setattr(claude, "STATUS_TIMEOUT", 2.0)
    expire(monkeypatch, BEFORE, BEFORE)
    sent = spy_sent(monkeypatch)

    assert claude._refresh_via_cli() is False
    assert sent == ([b"/status", b"\x1b"] if typed else [b"\x1b"])  # Escape だけ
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
