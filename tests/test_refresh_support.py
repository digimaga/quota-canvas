"""Claude、Grok、Codex のリフレッシュ試験で使う共通の検証。

test_ で始めるのは、ここで失敗した assert でも pytest が値を表示できるようにするため。
"""

import json
import logging
import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path


class FakeClock:
    """プロバイダーの time の差し替え。sleep は待たずに記録する。"""

    def __init__(self, start=1000.0):
        self.now = start
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def advance(self, seconds):
        self.now += seconds


def assert_previous_child_blocks_refresh(mod, clock, cli, caplog, *, logger):
    assert mod._refresh_via_cli() is False  # タイムアウトした子を止められない
    assert len(cli.popens) == 1
    clock.advance(mod.CLI_REFRESH_COOLDOWN + 1.0)

    with caplog.at_level(logging.WARNING, logger=logger):
        assert mod._refresh_via_cli() is False  # 止め直しにも失敗
    assert len(cli.popens) == 1
    assert mod._child is cli.procs[0]
    assert any("見送る" in record.getMessage() for record in caplog.records)


def set_launch_env(monkeypatch, home):
    for key, value in (("HOME", home), ("USER", "tester"), ("LOGNAME", "tester"),
                       ("TMPDIR", "/tmp"), ("LANG", "ja_JP.UTF-8"), ("SHELL", "/bin/zsh")):
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", "/usr/original/bin:/usr/bin")
    monkeypatch.setenv("QUOTA_CANVAS_SECRET", "leak-me")


def assert_restricted_launch_options(kwargs):
    env = kwargs["env"]
    assert set(env) == {"HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "PATH", "SHELL"}
    assert "leak-me" not in env.values()
    parts = env["PATH"].split(":")
    assert parts[:4] == ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    assert "/usr/original/bin" in parts and "/usr/bin" in parts
    assert parts[-1] == "/fake/bin"  # 見つけたバイナリのディレクトリも足す
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL


def assert_single_refresh_thread(monkeypatch, mod, real_spawn):
    """実スレッドで同時起動の拒否と終了後の再起動を確認する。"""
    monkeypatch.setattr(mod, "_spawn_refresh_thread", real_spawn)
    started, release = threading.Event(), threading.Event()
    done = []

    def blocking_worker():
        started.set()
        release.wait(5)
        done.append(1)

    monkeypatch.setattr(mod, "_refresh_worker", blocking_worker)

    assert mod._spawn_refresh_thread() is True
    assert started.wait(5)
    assert mod._spawn_refresh_thread() is False
    release.set()
    mod._refresh_thread.join(5)
    assert done == [1]
    assert mod._spawn_refresh_thread() is True
    mod._refresh_thread.join(5)


# 別プロセスで import し、共有モジュールの状態を変えずに登録を捕まえる。
_ATEXIT_SPY = textwrap.dedent("""
    import atexit, json, sys
    registered = []
    real_register = atexit.register
    def spy(func=None, *args, **kwargs):
        registered.append(func)
        return func
    atexit.register = spy
    try:
        mod = __import__(sys.argv[1], fromlist=["*"])
    finally:
        atexit.register = real_register
    print(json.dumps({
        "registered": [str(getattr(f, "__module__", None)) + ":"
                       + str(getattr(f, "__qualname__", repr(f)))
                       for f in registered],
        "target_index": [i for i, f in enumerate(registered)
                         if f is getattr(mod, "_kill_running_child", None)],
    }))
""")


def assert_atexit_registration(mod, name):
    src_root = Path(mod.__file__).resolve().parents[2]
    proc = subprocess.run([sys.executable, "-c", _ATEXIT_SPY, name],
                          capture_output=True, text=True,
                          env=dict(os.environ, PYTHONPATH=str(src_root)), timeout=120)
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout.splitlines()[-1])
    assert name + ":_kill_running_child" in report["registered"]
    assert report["target_index"]  # モジュールの _kill_running_child そのものが登録された
