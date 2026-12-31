"""Grok: billing API の応答を使えないときの代替 (`grok usage --json`)。

Grok CLI が自分のログインで利用枠を取りに行く (モデルは呼ばない)。いつ使うかは
grok.fetch が決める。ここは CLI の実行、実行前後でログインが同じかの確認、出力の
解釈を持つ。CLI の出力と auth.json の中身はログに出さない (アカウント情報を含みうる)。
出力の読み方は CodexBar v0.88.3 の docs/grok.md に合わせる。

CLI が利用枠の取得に使う Grok 側の常駐サービスは CLI 自身に任せる。止めるのは
起動した CLI のプロセスグループだけ。
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..models import Window
from ..platform_support import process
from ._base import _parse_iso, _window_identity, finite_number

log = logging.getLogger("quotacanvas.grok")

CLI_TIMEOUT = 15.0
OUTPUT_LIMIT = 128 * 1024
RETRY_AFTER = 5 * 60.0
# 1.0.x は `usage --json` で利用枠を読めない。さらに古い版は引数をモデルへの指示と
# 解釈しうるので、版を確かめてから実行する。
MIN_MAJOR_VERSION = 2
# grok 自身の版の行だけを読む。アップデート通知などに出る別の版は数えない
_VERSION_LINE = re.compile(
    rb"^grok (\d+)\.\d+\.\d+(?:-[0-9A-Za-z.]+)?(?: \([^)\r\n]*\))?(?: \[[^\]\r\n]*\])?\r?$",
    re.MULTILINE)

# grok models (トークン更新) と grok usage はどちらも auth.json を書き換えうるので並走させない
CLI_LOCK = threading.Lock()
_child: Optional[subprocess.Popen] = None
_retry_at: Optional[float] = None


def stop_child() -> bool:
    """残っている子があれば止める。止まったと確認できなければ False。"""
    global _child
    proc = _child
    if proc is None:
        return True
    if not process.stop_group(proc):
        return False
    _child = None
    return True


def _login(auth_path: Path, token: Optional[str] = None) -> Optional[tuple]:
    """auth.json のログインを比べるための値。どのアカウントか断定できなければ None。

    ログインが複数あると CLI がどれを使うか分からないので None。team のログイン
    (principal_type が team、または team_id がある) は CLI の応答が team の枠かを
    確かめられないので None。token を渡したときは、
    billing API に使ったものと違えば None (途中で切り替わっている)。
    """
    try:
        data = json.loads(auth_path.read_text(encoding="utf-8"))
        ((scope, entry),) = [(scope, value) for scope, value in data.items()
                             if isinstance(value, dict) and value.get("key")]
        if token is not None and entry["key"] != token:
            return None
        principal = entry.get("principal_type")
        if str(principal or "").strip().lower() == "team" or entry.get("team_id"):
            return None
        ids = tuple(entry.get(name) for name in ("user_id", "principal_id", "email"))
        # 本人を示す項目が無ければ、トークンが変わらないことを条件にする
        unnamed = None if any(ids) else entry["key"]
        return (scope, ids, principal, unnamed)
    except (OSError, ValueError, AttributeError, RecursionError):
        return None


def _run(argv: List[str], env: Dict[str, str]) -> Optional[bytes]:
    """CLI を 1 回実行して stdout を返す。失敗・時間切れ・出力過多は None。"""
    global _child
    deadline = time.monotonic() + CLI_TIMEOUT
    try:
        proc = process.start(subprocess.Popen, argv,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd=tempfile.gettempdir(),
                             env=env)
    except OSError:
        log.warning("grok CLI を起動できなかった")
        return None
    _child = proc
    code = None
    try:
        data, timed_out, overflow = process.read_bounded(
            proc, timeout=CLI_TIMEOUT, limit=OUTPUT_LIMIT)
        if not timed_out and not overflow:
            code = process.wait_exit(proc, deadline - time.monotonic())
    finally:
        stop_child()
        proc.stdout.close()
    if code != 0:
        reason = "時間切れ" if timed_out else "出力過多" if overflow else "exit %s" % code
        log.warning("grok CLI の実行に失敗した (%s)", reason)
        return None
    return data


def parse_usage(output: bytes) -> Optional[Window]:
    """`grok usage --json` の出力 → 週間の窓。全部そろっていなければ None。

    期間が weekly 以外の応答は窓の長さを決められないので使わない。
    """
    try:
        data = json.loads(output.decode("utf-8"))
        if data["status"] != "ok" or data["partialFailure"] is not None:
            return None
        used = data["usedPercent"]
        if isinstance(used, str) or not 0 <= finite_number(used) <= 100:
            return None
        if data["period"].lower() != "weekly":
            return None
        resets_at = data.get("resetsAt")
        if resets_at is not None:
            resets_at = _parse_iso(resets_at)
            if resets_at is None:
                return None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError,
            RecursionError):
        return None
    key, label, length = _window_identity(7 * 86400)
    return Window("grok", key, label, float(used), resets_at, length)


def _query(cli: str, env: Dict[str, str],
           enabled: Callable[[], bool]) -> Optional[Window]:
    version = _run([cli, "--version"], env)
    if version is None:
        return None
    majors = [int(major) for major in _VERSION_LINE.findall(version)]
    if not majors or min(majors) < MIN_MAJOR_VERSION:
        log.debug("この版の grok CLI では usage --json を使わない")
        return None
    if not enabled():
        return None
    output = _run([cli, "usage", "--json"], env)
    return None if output is None else parse_usage(output)


def read_usage(home: Path, token: str,
               find_cli: Callable[[str], Optional[str]],
               enabled: Callable[[], bool],
               stop_refresh_child: Callable[[], bool]) -> Optional[Window]:
    """同じログインのまま CLI が使える値を返したときだけ、週間の窓を返す。

    別のスレッドが grok CLI を使っている間は待たずに None を返す。
    """
    global _retry_at
    if not enabled() or not CLI_LOCK.acquire(blocking=False):
        return None
    try:
        if _retry_at is not None and time.monotonic() < _retry_at:
            return None
        if not stop_child() or not stop_refresh_child():
            return None  # 前回の CLI が止まらない間は重ねて起動しない
        auth_path = home / "auth.json"
        before = _login(auth_path, token)
        if before is None:
            return None
        # limited_env は API キーの環境変数を引き継がない
        env = process.limited_env(grok_home=True)
        env["GROK_HOME"] = str(home.absolute())  # 子の cwd が違っても同じログインを読ませる
        cli = find_cli(env["PATH"])
        if not cli:
            return None
        env["PATH"] += os.pathsep + os.path.dirname(cli)
        window = _query(cli, env, enabled)
        if window is not None and _login(auth_path) != before:
            log.warning("grok CLI の実行中にログインが変わったため値を使わない")
            window = None
        _retry_at = None if window else time.monotonic() + RETRY_AFTER
        return window if enabled() else None
    finally:
        CLI_LOCK.release()
