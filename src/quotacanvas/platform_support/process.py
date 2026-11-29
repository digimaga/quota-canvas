"""Existing CLI discovery and POSIX child-process operations."""

import contextlib
import logging
import os
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from shutil import rmtree
from typing import List, Optional, Tuple

log = logging.getLogger("quotacanvas")

PATH_PREFIX = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
ENV_KEYS = ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "PATH", "SHELL")
CLAUDE_PATHS = ("/opt/homebrew/bin/claude", "/usr/local/bin/claude",
                "~/.local/bin/claude", "~/.claude/local/claude")
CODEX_PATHS = ("/opt/homebrew/bin/codex", "/usr/local/bin/codex", "~/.codex/bin/codex")
GROK_PATHS = ("/opt/homebrew/bin/grok", "/usr/local/bin/grok", "~/.grok/bin/grok")
AGY_PATH = "/Applications/Gemini.app/Contents/Helpers/agy"


def limited_env(*, grok_home=False):
    keys = ENV_KEYS + (("GROK_HOME",) if grok_home else ())
    env = {key: os.environ[key] for key in keys if key in os.environ}
    extra = os.pathsep + os.environ["PATH"] if os.environ.get("PATH") else ""
    env["PATH"] = PATH_PREFIX + extra
    return env


def find_cli(name, search_path, candidates, *, candidates_first=False, which=None):
    which = which or shutil.which
    def candidate():
        for item in candidates:
            path = os.path.expanduser(item)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return None
    if candidates_first:
        return candidate() or which(name, path=search_path)
    return which(name, path=search_path) or candidate()


def start(popen, argv, **kwargs):
    return popen(argv, start_new_session=True, **kwargs)


#: 子プロセスを回収する wait の上限 (秒)。超えたら warning を出して戻る。
KILL_WAIT_TIMEOUT = 5.0


def kill_group(proc, *, wait_timeout=KILL_WAIT_TIMEOUT) -> bool:
    """killpg で子プロセスのグループを終了し、上限付きで回収する。

    終了済み (ESRCH) は何もしない。権限エラーなどそれ以外の失敗は理由を
    warning に残したうえで、待ち合わせは続ける (子プロセス自体は終わるかも
    しれないため)。wait が wait_timeout を超えたら warning を出して戻る。

    戻り値は「終了を確認できたか」。wait がタイムアウトした・エラーになった
    ときは False を返すので、呼び出し側は子プロセスの追跡 (atexit や次回の
    停止対象) を手放さないこと。既存の呼び出しは戻り値を無視しても動く。

    注意: 別のスレッドが同じ子を wait / poll (回収) しうる場面では使わないこと。
    回収された直後の pid が再利用されると、getpgid / killpg が無関係なプロセスの
    グループに届く。そういう場面 (更新スレッドと off / atexit の停止処理が並ぶ
    など) では、終了を wait_exit / exit_code で見て、stop_group で止める (どれも
    グループに生きた構成員が残っていないと確かめてからしか回収しない)。
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except ProcessLookupError:
        pass  # すでに終了している (ESRCH)
    except OSError as exc:
        log.warning("子プロセスのグループを終了できません (pid=%s): %s", proc.pid, exc)
    try:
        proc.wait(timeout=wait_timeout)
        return True
    except subprocess.TimeoutExpired:
        log.warning("子プロセス (pid=%s) が %.0f 秒待っても終了しません",
                    proc.pid, wait_timeout)
        return False
    except OSError as exc:
        log.warning("子プロセス (pid=%s) の終了を確認できません: %s", proc.pid, exc)
        return False


# ------------------------------------------------ プロセスグループの安全な停止
#
# start_new_session=True で起動した子 (= 代表) の pid はプロセスグループ ID でもある。
# 代表を回収 (wait) するまでは、終了していてもゾンビとして pid が残るので、同じ
# ID のプロセスグループは「この子のグループ」以外にはなりえない (OS は使用中の
# pid / pgid を新しいプロセスに割り当てない)。代表の状態とグループの構成員は
# 1 回の ps のスナップショットでまとめて見る (os.waitid は使わない。Python 3.11 /
# 3.12 の macOS には無い)。そのうえで:
#   - killpg は、代表が未回収 (returncode が None) で、ps に自分の子として見えた
#     ときだけ送る
#   - 代表は、そのスナップショットで代表がゾンビで、生きた構成員がほかに居ない
#     ときだけ回収する (終了コードはこのとき初めて分かる)
#   - 回収したあとのグループ ID へは二度と signal を送らない (後日の裸の pgid kill はしない)
# 確かめられないとき (ps が使えない・止まらない子孫が居る) は代表を回収しない。
# 呼び出し側は追跡を続け、次の機会に stop_group をもう一度呼ぶ。代表の回収
# (poll) は、この節の関数が _REAP_LOCK の中でだけ行う (呼び出し側は poll / wait
# を別に呼ばない)。
# 限界: 同じセッションの別グループへ移った子孫は確認に入らないので止められない
# (回収後に signal を送らないので、他人を巻き込むことはない)。

_REAP_LOCK = threading.Lock()  # スナップショット → killpg / 回収 を他のスレッドと混ぜない
_PS_CANDIDATES = ("/bin/ps", "/usr/bin/ps")
_PS_TIMEOUT = 3.0
_STOP_INTERVAL = 0.05     # stop_group の確かめ直しの間隔 (秒)
_EXIT_INTERVAL_MAX = 1.0  # wait_exit の確かめ直しの間隔の上限 (毎回 ps を起動するので延ばす)


def _group_members(pgid: int) -> Optional[List[Tuple[int, bool]]]:
    """ps で見たプロセスグループ pgid の構成員 [(pid, ゾンビか)]。確認できなければ None。

    pid が pgid と同じ行 (代表) は、親がこのプロセスのときだけ入れる (回収後に
    pid が他人に再利用されていても、それを代表と取り違えない)。
    """
    ps = next((path for path in _PS_CANDIDATES if os.access(path, os.X_OK)), None)
    if ps is None:
        return None
    try:
        result = subprocess.run(
            [ps, "-A", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "stat="],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=_PS_TIMEOUT,
            env={"PATH": PATH_PREFIX, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    me = os.getpid()
    members: List[Tuple[int, bool]] = []
    seen = 0
    for line in result.stdout.decode("ascii", "replace").splitlines():
        fields = line.split()
        if len(fields) < 4 or not all(field.isdigit() for field in fields[:3]):
            continue
        seen += 1
        pid, ppid, group = (int(field) for field in fields[:3])
        if group != pgid or (pid == pgid and ppid != me):
            continue
        members.append((pid, "Z" in fields[3]))
    return members if seen else None


def _reap_step(proc, *, kill_running: bool, kill_rest: bool) -> Tuple[bool, str]:
    """1 回のスナップショットで代表とグループを見て、回収できるなら回収する。

    戻り値は (代表を回収済みか, まだのときの理由)。_REAP_LOCK を持って呼ぶこと。
    グループへ SIGKILL を送るのは、代表が未回収で ps に自分の子として見えたうえで、
    代表が動いているなら kill_running、代表は終わったが子孫が生きているなら
    kill_rest のときだけ。
    """
    pgid = proc.pid
    members = _group_members(pgid)
    if getattr(proc, "returncode", None) is not None:
        # 代表はもう回収済みで pgid は守られていない: signal は送らず、残りが
        # 居ないことだけ確かめる (居れば自分の子孫か分からないので触らない)
        if members is None:
            return False, "ps で確認できない"
        if any(not zombie for _pid, zombie in members):
            return False, "回収済みの代表のグループに生きたプロセスが居る (signal は送らない)"
        return True, ""
    if members is None:
        return False, "ps で確認できない"
    leader = next((zombie for pid, zombie in members if pid == pgid), None)
    if leader is None:
        return False, "ps に代表が見えない"
    if all(zombie for _pid, zombie in members):
        # 代表はゾンビで、生きた構成員はほかに居ない: ここで初めて回収する
        if proc.poll() is None:
            return False, "代表を回収できない"
        return True, ""
    reason = "子孫がまだ残っている" if leader else "代表がまだ終了していない"
    if kill_rest if leader else kill_running:
        try:
            os.killpg(pgid, signal.SIGKILL)  # 代表が未回収なのでこの pgid は自分の子のもの
        except (ProcessLookupError, PermissionError):
            pass  # 消えかけ・ゾンビだけ (macOS は EPERM)。次のスナップショットで確かめる
        except OSError as exc:
            return False, str(exc)
    return False, reason


def exit_code(proc) -> Optional[int]:
    """代表の終了コード。まだ分からなければ None。signal は送らない。

    代表が終わっていて、生きた構成員がグループにほかに居ないと 1 回の ps で確かめ
    られたときだけ、ここで代表を回収して終了コードを返す。生きた子孫が残っている
    あいだは回収せずに None (wait_exit か stop_group が止めてから回収する)。
    シグナルで終わったときは Popen.returncode と同じく負の番号。
    """
    with _REAP_LOCK:
        if getattr(proc, "returncode", None) is None:
            _reap_step(proc, kill_running=False, kill_rest=False)
        return getattr(proc, "returncode", None)


def wait_exit(proc, timeout: float) -> Optional[int]:
    """代表の終了を timeout 秒まで待ち、終了コードを返す。時間切れなら None。

    代表がまだ動いているあいだは signal を送らない。代表が終わったあとグループに
    子孫が残っていれば、代表を回収できるようにそれを SIGKILL する (代表が未回収の
    あいだだけ。どの呼び出し側も代表が終われば残りをグループごと止めるので、止める
    時期が早まるだけ)。timeout が 0 なら 1 回だけ確かめる。
    """
    deadline = time.monotonic() + max(0.0, timeout)
    interval = _STOP_INTERVAL
    while True:
        with _REAP_LOCK:
            if getattr(proc, "returncode", None) is None:
                _reap_step(proc, kill_running=False, kill_rest=True)
            code = getattr(proc, "returncode", None)
        rest = deadline - time.monotonic()
        if code is not None or rest <= 0:
            return code
        time.sleep(min(interval, rest))
        interval = min(interval * 2, _EXIT_INTERVAL_MAX)


def stop_group(proc, *, wait_timeout: Optional[float] = None) -> bool:
    """子のプロセスグループを SIGKILL し、残った子孫が居ないことを確認して回収する。

    子は start_new_session=True で起動している前提 (pgid は pid と同じ)。代表
    (proc) を回収するのは、ps でグループに代表のゾンビしか残っていないと確かめた
    ときだけで、そうなれば True (proc.returncode に終了コードが入る)。
    wait_timeout (既定 KILL_WAIT_TIMEOUT) 秒で確かめられなければ warning を出して
    False を返し、代表は回収しない (pgid を守ったまま次回に止め直せる)。呼び出し側は
    False のとき追跡を手放さないこと。
    """
    timeout = KILL_WAIT_TIMEOUT if wait_timeout is None else wait_timeout
    deadline = time.monotonic() + timeout
    while True:
        with _REAP_LOCK:
            done, reason = _reap_step(proc, kill_running=True, kill_rest=True)
        if done:
            return True
        if time.monotonic() >= deadline:
            log.warning("子プロセスのグループ (pgid=%s) の停止を確認できません: %s",
                        proc.pid, reason)
            return False
        time.sleep(_STOP_INTERVAL)


def read_bounded(proc, *, timeout, limit, chunk=65536):
    """子の stdout を最大 limit バイトまで、timeout 秒を上限に読む。

    戻り値は (data, timed_out, overflow)。limit を超えた時点で読み取りをやめて
    (それ以上メモリに貯めずに) overflow=True を返すので、呼び出し側は子の
    プロセスグループを終了すること。timeout を過ぎたら timed_out=True。

    proc.stdout が無い (テストの代役など) ときは communicate に任せる。
    """
    stream = getattr(proc, "stdout", None)
    if stream is None:
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            return b"", True, False
        data = out or b""
        if len(data) > limit:
            return data[:limit], False, True
        return data, False, False
    fd = stream.fileno()
    deadline = time.monotonic() + timeout
    data = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return bytes(data), True, False
        try:
            ready, _, _ = select.select([fd], [], [], remaining)
        except (OSError, ValueError):
            return bytes(data), True, False
        if not ready:
            return bytes(data), True, False
        try:
            block = os.read(fd, min(chunk, limit + 1 - len(data)))
        except OSError:
            return bytes(data), True, False
        if not block:
            return bytes(data), False, False  # EOF
        data += block
        if len(data) > limit:
            return bytes(data[:limit]), False, True


class _BlockDir(str):
    """browser_block_dir が yield するスタブのパス。

    preserve=True にすると、抜けるときもディレクトリを消さない (止められない子孫が
    まだ生きていて、スタブを消すと本物の `open` に到達してしまう場合のため)。
    """

    preserve = False


@contextlib.contextmanager
def browser_block_dir(commands=("open", "xdg-open")):
    """一時ディレクトリに `commands` の失敗スタブを置いて yield する。

    CLI が認証切れのときにブラウザを開こうとするのを、PATH 経由で止めるための
    もの。スタブは owner だけが実行できる (0o700) 中身 `exit 1` のスクリプトで、
    ディレクトリは 0o700。抜けるときに (例外でも) ディレクトリごと消す。
    呼び出し側は yield されたパスを PATH の先頭と BROWSER に入れる。
    yield されるパスは str で、`.preserve = True` にすると消さずに残す。
    """
    base = _BlockDir(
        tempfile.mkdtemp(prefix="quota-canvas-browser-", dir=tempfile.gettempdir()))
    try:
        os.chmod(base, 0o700)
        for command in commands:
            path = os.path.join(base, command)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
            try:
                os.write(fd, b"#!/bin/sh\nexit 1\n")
            finally:
                os.close(fd)
            os.chmod(path, 0o700)
        yield base
    finally:
        if not base.preserve:
            rmtree(base, ignore_errors=True)
        else:
            log.warning("ブラウザ遮断スタブを残します (止められない子孫が居る): %s", base)


def claude_refresh_dir():
    """Create the private empty project used by the Claude refresh command."""
    base = os.path.join(os.path.expanduser("~"), "Library", "Caches", "quota-canvas")
    os.makedirs(base, mode=0o700, exist_ok=True)
    info = os.lstat(base)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("unsafe Claude refresh directory")
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(base, 0o700)
        info = os.lstat(base)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise OSError("unsafe Claude refresh directory")
    with os.scandir(base) as entries:
        for entry in entries:
            if not entry.name.startswith("claude-refresh-"):
                continue
            try:
                old = os.lstat(entry.path)
            except OSError:
                continue
            if stat.S_ISDIR(old.st_mode) and old.st_uid == os.getuid():
                rmtree(entry.path, ignore_errors=True)
    return tempfile.mkdtemp(prefix="claude-refresh-", dir=base)
