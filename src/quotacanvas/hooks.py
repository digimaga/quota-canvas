"""External event hooks for status.json transitions.

The hook command is user-configured but executed with a small fixed interface:
no shell, no inherited environment, no card objects on stdin, and no stored output.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import math
import os
import stat
import subprocess
import threading
import time
import weakref
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .atomic import atomic_write
from .config import HOOK_EVENTS
from .notifications import NOTIFICATION_KINDS, plan
from .platform_support import process
from .platform_support.config_lock import config_lock
from .platform_support.paths import data_dir

log = logging.getLogger("quotacanvas")

DEFAULT_LEDGER_PATH = data_dir() / "hooks-ledger.json"
DEFAULT_EXECUTION_LOCK_PATH = data_dir() / "hooks-execution.lock"
HOOK_TIMEOUT = 5.0
HOOK_QUEUE_LIMIT = 32
HOOK_STDIN_MAX = 4096  # pipe を詰まらせず timeout を効かせるための stdin 上限
LEDGER_TTL = timedelta(days=45)  # 月次窓の期間をまたいでも二重実行を防げる長さ


def _timestamp(now: Any) -> float:
    return now.timestamp() if isinstance(now, datetime) else float(now)


def _unexpired_seen_keys(seen: Dict[str, float], now: float) -> Dict[str, float]:
    return {key: added for key, added in seen.items()
            if added + LEDGER_TTL.total_seconds() > now}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_digest(text: str) -> bool:
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def fingerprint(hooks: Any) -> str:
    """primed 状態を紐付ける hooks 設定の指紋。argv に秘密が入っても残さない。"""
    canonical = json.dumps({"events": sorted(set(hooks.events)), "argv": list(hooks.argv)},
                           ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _digest(canonical)


def event_payload(candidate: Dict[str, Any]) -> Dict[str, Any]:
    """hook の stdin に渡す最小限の JSON。card 全体・表示名・エラー文は渡さない。

    通知 planner の生の key には窓 ID やクレジット名が入るので、外部へ渡す
    識別子は SHA-256 digest に置き換える。
    """
    kind = candidate.get("kind")
    key = candidate.get("key")
    payload: Dict[str, Any] = {"version": 1, "kind": kind,
                               "key": _digest(key) if isinstance(key, str) else key}
    card = candidate.get("card")
    if isinstance(card, dict):
        if isinstance(card.get("provider"), str):
            payload["provider"] = card["provider"]
        if isinstance(card.get("id"), str):
            payload["window"] = card["id"]
        if kind == "status" and isinstance(card.get("status"), str):
            payload["status"] = card["status"]
        if kind == "reset" and isinstance(card.get("resets_at"), str):
            payload["resets_at"] = card["resets_at"]
        if kind == "burst" and isinstance(card.get("burst_exhausts_at"), str):
            payload["burst_exhausts_at"] = card["burst_exhausts_at"]
    if isinstance(candidate.get("provider"), str):
        payload["provider"] = candidate["provider"]
    if kind == "credit" and isinstance(candidate.get("expires_at"), str):
        payload["expires_at"] = candidate["expires_at"]
    return payload


def encode_payload(payload: Dict[str, Any]) -> Optional[bytes]:
    """hook の stdin を起動前に作り、4 KiB までに収まるときだけ返す。"""
    try:
        data = (json.dumps(payload, ensure_ascii=True, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
                + "\n").encode("ascii")
    except (TypeError, ValueError, UnicodeError) as exc:
        log.warning("外部フック (%s) の入力を作れないため実行しません: %s",
                    payload.get("kind"), exc)
        return None
    if len(data) > HOOK_STDIN_MAX:
        log.warning("外部フック (%s) の入力が大きすぎるため実行しません",
                    payload.get("kind"))
        return None
    return data


@dataclass(frozen=True)
class PreparedEvent:
    """実行前に台帳キーと stdin を確定したイベント。"""

    key: str
    kind: str
    data: Optional[bytes]


def prepare_event(candidate: Dict[str, Any]) -> Optional[PreparedEvent]:
    """候補を digest キーと stdin bytes に変換する。送れないものは None。"""
    raw_key = candidate.get("key")
    if not isinstance(raw_key, str):
        return None
    payload = event_payload(candidate)
    key = payload.get("key")
    if not isinstance(key, str):
        return None
    # stdin を作れない・大きすぎるイベントも台帳キーだけは残す。起動しない
    # だけで毎周回再評価する状態にしない (記録済みは実行失敗と同じく再送しない)。
    data = encode_payload(payload)
    kind = payload.get("kind") if isinstance(payload.get("kind"), str) else "unknown"
    return PreparedEvent(key=key, kind=kind, data=data)


class LedgerUnavailable(Exception):
    """台帳を安全に読み書きできず、その回の hook 実行を見送るときの例外。"""


class HookLedger:
    """期限付きの実行済み digest キー台帳。鍵の追加をロック付きで原子的に行う。

    記録は実行前に行う。記録後にエンジンや hook が異常終了したイベントは
    欠落しても自動再送しない (二重実行を優先して防ぐ)。台帳は所有者だけが
    読み書きできる 0600 で作る。既存ファイルが通常ファイルでない・読めない・
    壊れている・未知の version / 形式のときは、内容を残したまま上書きも退避も
    せず、その回の実行を見送る (復旧は利用者がファイルを直すか消す)。
    """

    def __init__(self, path: Optional[Path] = None, ttl: timedelta = LEDGER_TTL) -> None:
        self.path = Path(path) if path is not None else DEFAULT_LEDGER_PATH
        self.ttl = ttl

    def _read_regular_bytes(self) -> bytes:
        """通常ファイルだけを開いて読む。FIFO・ソケット・symlink は開かない。"""
        try:
            before = os.lstat(self.path)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise LedgerUnavailable(f"台帳を確認できません: {exc}") from exc
        if not stat.S_ISREG(before.st_mode):
            raise LedgerUnavailable("台帳パスが通常ファイルではありません")

        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise LedgerUnavailable(f"台帳を開けません: {exc}") from exc
        try:
            try:
                info = os.fstat(fd)
            except OSError as exc:
                raise LedgerUnavailable(f"台帳を確認できません: {exc}") from exc
            if not stat.S_ISREG(info.st_mode) \
                    or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino):
                raise LedgerUnavailable("台帳パスが通常ファイルではありません")
            if os.name != "nt" and stat.S_IMODE(info.st_mode) != 0o600:
                try:
                    os.fchmod(fd, 0o600)
                except OSError as exc:
                    raise LedgerUnavailable(f"台帳を所有者限定にできません: {exc}") from exc
            try:
                with os.fdopen(fd, "rb") as handle:
                    fd = -1
                    return handle.read()
            except OSError as exc:
                raise LedgerUnavailable(f"台帳を読めません: {exc}") from exc
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def _read(self) -> Dict[str, Any]:
        try:
            raw = self._read_regular_bytes()
        except FileNotFoundError:
            return {"version": 1, "entries": {}}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            # JSON のエラー詳細には壊れた内容の断片が入ることがあるので、
            # 外部へ出す理由は固定文だけにする。
            raise LedgerUnavailable("台帳 JSON が壊れています") from exc

        if not isinstance(data, dict):
            raise LedgerUnavailable("台帳 JSON の形が壊れています")
        version = data.get("version")
        if type(version) is not int:  # bool / 1.0 / "1" / 欠落は version 1 とは別物
            raise LedgerUnavailable("台帳 version が欠落または不正な型です")
        if version != 1:
            # 将来の版かもしれない台帳は壊れているとは限らない。退避や上書きを
            # せず、そのまま残してこの回の実行を見送る。値自体はログへ出さない。
            raise LedgerUnavailable("未知の台帳 version です")

        corrupt = False
        entries = data.get("entries")
        if not isinstance(entries, dict):
            corrupt = True
        else:
            for key, value in entries.items():
                if not isinstance(key, str) or not _finite_number(value):
                    corrupt = True
                    break
        primed = data.get("primed")
        if primed is not None and not isinstance(primed, str):
            corrupt = True
        if corrupt:
            raise LedgerUnavailable("台帳 JSON の形が壊れています")
        return data

    def _write(self, state: Dict[str, Any]) -> None:
        data = (json.dumps(state, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        atomic_write(self.path, lambda handle: handle.write(data), mode=0o600)

    def prepare(self, fingerprint_value: str, keys: Iterable[str], now: Any,
                *, force_prime: bool = False) -> Tuple[bool, List[str]]:
        """台帳を更新し、(primed 済みか, 実行してよい新しいキー) を返す。

        primed 済みでない (または force_prime) ときは keys を記録するだけで
        実行対象を返さない。これが初回・有効化直後の基準値記録になる。
        このメソッドはファイルロックを取って同期 I/O を行うので、run ループの
        スレッドから直接呼んではいけない (HookDispatcher が行う)。
        """
        now_ts = _timestamp(now)
        expiry = now_ts + self.ttl.total_seconds()
        key_list = []
        for key in keys:
            if isinstance(key, str):
                # 呼び出し側が digest 済みでも、誤って生キーを渡しても台帳には
                # 平文を残さない。生キーの形 (種別|窓|期間...) は 64 桁 hex に
                # ならないので、digest 済みキーを二重に digest することもない。
                key_list.append(key if _is_digest(key) else _digest(key))
        with config_lock(self.path):
            state = self._read()
            raw_entries = state["entries"]
            entries: Dict[str, float] = {}
            changed = False
            for key, value in raw_entries.items():
                # 旧形式は生のイベントキーだった。窓 ID やクレジット名を残さない
                # よう、読み込み時に digest へ移行する (既に digest のものはそのまま)。
                stored_key = key if _is_digest(key) else _digest(key)
                changed = changed or stored_key != key
                if value > now_ts:
                    entries[stored_key] = float(value)
                else:
                    changed = True

            prime = force_prime or state.get("primed") != fingerprint_value
            if prime:
                for key in key_list:
                    if key not in entries:
                        entries[key] = expiry
                state = {"version": 1, "primed": fingerprint_value, "entries": entries}
                self._write(state)
                return False, []

            fresh: List[str] = []
            for key in key_list:
                if key in entries:
                    continue
                entries[key] = expiry
                fresh.append(key)
                changed = True
            if changed:
                state = {"version": 1, "primed": fingerprint_value, "entries": entries}
                self._write(state)
            return True, fresh


def hook_environment() -> Dict[str, str]:
    """hook プロセスの環境。親の環境は継承せず、最低限の PATH だけを構成する。"""
    return {"PATH": process.PATH_PREFIX}


@dataclass
class HookJob:
    """dispatcher の内部ジョブ。generation は設定世代 (直接実行は None)。"""

    argv: List[str]
    events: List[PreparedEvent]
    generation: Optional[int]
    ledger: Optional[HookLedger] = None
    fingerprint_value: str = ""
    now_ts: float = 0.0
    force_prime: bool = False
    prime_complete: threading.Event = field(default_factory=threading.Event)
    prime_failed: threading.Event = field(default_factory=threading.Event)


_DISPATCHERS: weakref.WeakSet = weakref.WeakSet()


def _close_dispatchers() -> None:
    for dispatcher in list(_DISPATCHERS):
        try:
            dispatcher.close()
        except Exception:
            pass


atexit.register(_close_dispatchers)


def _open_lock_file(path: Path) -> int:
    """実行排他ロック用の通常ファイルを所有者限定で開く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        before = None
    if before is not None and not stat.S_ISREG(before.st_mode):
        raise OSError("lock path is not a regular file")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NONBLOCK", 0) \
        | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (before is not None and (
                info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)):
            raise OSError("lock path is not a regular file")
        if os.name != "nt" and stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        if os.name == "nt" and info.st_size == 0:
            os.write(fd, b"\0")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _lock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)


class HookDispatcher:
    """バックグラウンド 1 本ずつの hook 実行。待ち行列は HOOK_QUEUE_LIMIT 件まで。

    台帳のロックと同期 I/O はこの dispatcher のスレッドだけが行い、status.json を
    保存した run ループのスレッドは台帳を開かない。実行ごとに hooks-execution.lock
    を非ブロッキングで取り、協調する別の run プロセスが既に実行中ならそのイベントは
    待たずに捨てる (best-effort。ロックを無視するプロセスやクラッシュ後の重なりは
    保証しない)。プロセス内では dispatcher スレッド 1 本が直列に実行する。
    設定世代が変わった未開始ジョブは捨てる。既に起動した hook は設定変更では
    中断せず、いつもの timeout / close だけで止める。
    """

    def __init__(self, *, timeout: float = HOOK_TIMEOUT,
                 queue_limit: int = HOOK_QUEUE_LIMIT, popen: Any = subprocess.Popen,
                 lock_path: Optional[Path] = None) -> None:
        self.timeout = timeout
        self.queue_limit = queue_limit
        self.lock_path = Path(lock_path) if lock_path is not None else DEFAULT_EXECUTION_LOCK_PATH
        self._popen = popen
        self._condition = threading.Condition()
        self._queue = deque()
        self._closed = False
        self._active = False
        self._generation: Optional[int] = None
        self._prime_failed_generations = set()
        self._current: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        _DISPATCHERS.add(self)

    def _start_thread(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="quota-canvas-hook",
                                        daemon=True)
        self._thread.start()

    def _matches_locked(self, job: HookJob) -> bool:
        return job.generation is None or job.generation == self._generation

    def _generation_current(self, job: HookJob) -> bool:
        with self._condition:
            return not self._closed and self._matches_locked(job)

    def set_generation(self, generation: Optional[int]) -> None:
        """現在の設定世代を差し替え、旧世代の未開始ジョブを捨てる。"""
        with self._condition:
            if generation == self._generation:
                return
            self._generation = generation
            if self._queue:
                self._queue = deque(job for job in self._queue
                                    if self._matches_locked(job))
            self._condition.notify_all()

    def _enqueue_job(self, job: HookJob) -> bool:
        with self._condition:
            if self._closed or len(self._queue) >= self.queue_limit:
                return False
            self._queue.append(job)
            if self._thread is None:
                self._start_thread()
            self._condition.notify()
            return True

    def enqueue(self, argv: List[str], payload: Dict[str, Any]) -> bool:
        """直接実行の待ち行列に入れる。stdin を先に作り、超過・生成失敗は False。"""
        data = encode_payload(payload)
        if data is None:
            return False
        kind = payload.get("kind") if isinstance(payload.get("kind"), str) else "unknown"
        key = payload.get("key") if isinstance(payload.get("key"), str) else ""
        event = PreparedEvent(key=key, kind=kind, data=data)
        return self._enqueue_job(HookJob(list(argv), [event], None))

    def enqueue_batch(self, *, ledger: HookLedger, generation: int,
                      fingerprint_value: str, argv: List[str],
                      events: List[PreparedEvent], now: Any,
                      force_prime: bool) -> Optional[HookJob]:
        """台帳処理つきのイベント群を入れる。台帳 I/O は dispatcher 側で行う。"""
        job = HookJob(list(argv), list(events), generation, ledger=ledger,
                      fingerprint_value=fingerprint_value, now_ts=_timestamp(now),
                      force_prime=force_prime)
        return job if self._enqueue_job(job) else None

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """テストと終了処理用: 待ち行列と実行中の hook が無くなるまで待つ。"""
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._queue or self._active:
                rest = deadline - time.monotonic()
                if rest <= 0:
                    return False
                self._condition.wait(rest)
            return True

    def close(self) -> None:
        """未開始の起動を止め、起動済みの hook だけを上限付きで止める。

        process.start と同じ条件ロックを使うので、close が先なら未開始の
        コマンドは起動しない。起動が先なら close はそのプロセスを見て停止を
        試みる。停止やスレッド終了の確認に失敗しても close を無期限に待たず、
        警告にとどめる。
        """
        with self._condition:
            self._closed = True
            self._queue.clear()  # 終了時の未実行分は再送しない
            self._condition.notify_all()
            # process.start も同じロックの内側なので、この時点の _current が
            # 停止対象の全て。ワーカーが先に終了処理へ進んで参照を外しても、
            # ここで保持したプロセスオブジェクトへの停止は試みる。
            current = self._current
            thread = self._thread

        if current is not None:
            try:
                if not process.stop_group(current, wait_timeout=2.0):
                    log.warning("外部フックのプロセス停止を確認できませんでした")
            except Exception as exc:  # noqa: BLE001 - close を失敗で中断しない
                log.warning("外部フックのプロセスを停止できませんでした: %s", exc)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=4.0)
            if thread.is_alive():
                log.warning("外部フックの dispatcher スレッドの終了を確認できませんでした")

    def _loop(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                job = self._queue.popleft()
                if not self._matches_locked(job):
                    continue
                self._active = True
            try:
                self._process_job(job)
            except Exception:  # noqa: BLE001 - hook の失敗で常駐スレッドを止めない
                if job.force_prime:
                    job.prime_failed.set()
                    self._prime_failed_generations.add(job.generation)
                log.exception("外部フックの実行に失敗しました")
            finally:
                with self._condition:
                    self._active = False
                    self._condition.notify_all()

    def _process_job(self, job: HookJob) -> None:
        events = job.events
        if job.ledger is not None:
            if not job.force_prime and job.generation in self._prime_failed_generations:
                return  # 基準値の保存に失敗した世代は、次の force_prime まで実行しない
            keys = [event.key for event in job.events]
            try:
                primed, fresh_keys = job.ledger.prepare(
                    job.fingerprint_value, keys, job.now_ts, force_prime=job.force_prime)
            except LedgerUnavailable as exc:
                if job.force_prime:
                    job.prime_failed.set()
                    self._prime_failed_generations.add(job.generation)
                log.warning("外部フック台帳を使えないため実行を見送ります: %s", exc)
                return
            except OSError as exc:
                if job.force_prime:
                    job.prime_failed.set()
                    self._prime_failed_generations.add(job.generation)
                log.warning("外部フック台帳を書けないため実行を見送ります: %s", exc)
                return
            if job.force_prime:
                self._prime_failed_generations.discard(job.generation)
                job.prime_complete.set()
            if not primed:
                return
            fresh = set(fresh_keys)
            events = [event for event in job.events if event.key in fresh]
        for event in events:
            if not self._generation_current(job):
                break
            if event.data is None:
                continue
            self._execute(job.argv, event, job)

    def _acquire_execution_lock(self, job: HookJob) -> Optional[int]:
        """best-effort のプロセス間ロック。取れなければ待たずにそのイベントを捨てる。"""
        try:
            fd = _open_lock_file(self.lock_path)
        except OSError as exc:
            log.warning("外部フックの実行ロックを開けないため実行しません: %s", exc)
            return None
        with self._condition:
            unavailable = self._closed or not self._matches_locked(job)
        if unavailable:
            os.close(fd)
            return None
        try:
            _lock_fd(fd)
            return fd
        except BlockingIOError:
            # 協調する別 run が実行中。イベントは台帳に記録済みなので、ここで
            # 待って後から実行すると close/設定変更をまたいだ重なりが増える。
            # best-effort なのでこの回は送らない。
            log.warning("外部フックの実行ロックを取れないため今回は実行しません")
        except OSError as exc:
            log.warning("外部フックの実行ロックを取れないため実行しません: %s", exc)
        os.close(fd)
        return None

    @staticmethod
    def _release_execution_lock(fd: int) -> None:
        try:
            _unlock_fd(fd)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def _execute(self, argv: List[str], event: PreparedEvent, job: HookJob) -> None:
        if event.data is None or not self._generation_current(job):
            return
        lock_fd = self._acquire_execution_lock(job)
        if lock_fd is None:
            return
        try:
            # close / 世代変更と process.start を同じ排他区間で順序付ける。
            # close や set_generation はこのロックを取れない間は完了せず、
            # 先に完了していた場合はここで closed / 世代不一致を見て起動しない。
            # 逆に起動が先なら、ロックを解放する前に self._current へ入れるので、
            # close はそのプロセスを確実に見て停止を試みられる。
            proc = None
            start_error = None
            with self._condition:
                if self._closed or not self._matches_locked(job):
                    return
                try:
                    proc = process.start(
                        self._popen, list(argv),
                        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, env=hook_environment())
                except (OSError, ValueError) as exc:
                    start_error = exc
                if proc is not None:
                    self._current = proc
            if start_error is not None:
                log.warning("外部フックを起動できません: %s", start_error)
                return
            if proc is None:
                return

            data = event.data
            try:
                try:
                    if proc.stdin is not None:
                        proc.stdin.write(data)
                        proc.stdin.close()
                except (BrokenPipeError, OSError) as exc:
                    log.warning("外部フック (%s) に入力を渡せません: %s", event.kind, exc)
                    try:
                        if proc.stdin is not None:
                            proc.stdin.close()
                    except OSError:
                        pass

                code = process.wait_exit(proc, self.timeout)
                timed_out = code is None
                if timed_out:
                    with self._condition:
                        closing = self._closed
                    if not closing:
                        log.warning("外部フック (%s) が %.1f 秒で終了しなかったため停止します",
                                    event.kind, self.timeout)
                    stopped = True if closing else process.stop_group(proc)
                    while not stopped:
                        with self._condition:
                            closing = self._closed
                        if closing:
                            break
                        stopped = process.stop_group(proc, wait_timeout=1.0)
                    code = getattr(proc, "returncode", None)
                if not timed_out and code not in (None, 0):
                    # 台帳には実行前に記録済みなので、ここでは再送しない。
                    log.warning("外部フック (%s) が異常終了しました (code=%s)",
                                event.kind, code)
            finally:
                with self._condition:
                    if self._current is proc:
                        self._current = None
        finally:
            self._release_execution_lock(lock_fd)


class HookRunner:
    """status 保存成功後のイベント評価。評価だけを行い、台帳 I/O は dispatcher へ送る。

    プロセス起動後・無効化後・設定再読込後の最初の有効なスナップショットは
    常に基準値として記録し、その時点に既にあったイベントは実行しない。
    基準値として観測したキーと通常評価に載ったキーは、このプロセス内では
    台帳の保持期間内は一度だけ dispatcher へ渡す (best-effort。行列溢れ・
    台帳失敗・実行失敗後も保持期間内は再評価しない)。
    """

    def __init__(self, ledger: Optional[HookLedger] = None,
                 dispatcher: Optional[HookDispatcher] = None) -> None:
        self.ledger = ledger if ledger is not None else HookLedger()
        self.dispatcher = dispatcher if dispatcher is not None else HookDispatcher()
        self._active_fingerprint: Optional[str] = None
        self._generation = 0
        self._prime_needed = True
        self._prime_job: Optional[HookJob] = None
        self._seen_keys: Dict[str, float] = {}  # digest キーと初回観測時刻

    def invalidate(self) -> None:
        """設定再読込を検知した時点で、未開始の旧世代を即座に無効にする。

        次の status.json 保存成功を待つと、その間に旧設定の待機イベントが
        起動しうる。ここで世代を進めて dispatcher の待機分を捨て、次回の
        有効なスナップショットを新しい基準値にする。実行中の hook は止めない
        (timeout / close の通常の境界に任せる)。
        """
        self._generation += 1
        self._active_fingerprint = None
        self._prime_needed = True
        self._prime_job = None
        self.dispatcher.set_generation(self._generation)

    def _disable(self) -> None:
        if self._active_fingerprint is not None:
            self._generation += 1
        self._active_fingerprint = None
        self._prime_needed = True
        self._prime_job = None
        self.dispatcher.set_generation(None)

    def handle_status(self, cfg: Any, previous: Optional[dict], current: dict,
                      now: Any) -> None:
        """status 保存後のスレッドで候補を評価し、バックグラウンド処理へ渡す。

        ここではファイルロック・台帳 I/O・プロセス起動を行わない。
        """
        hooks = cfg.hooks
        if not hooks.enabled or not hooks.events or not hooks.argv:
            self._disable()
            return

        fingerprint_value = fingerprint(hooks)
        if fingerprint_value != self._active_fingerprint:
            self._active_fingerprint = fingerprint_value
            self._generation += 1
            self._prime_needed = True
            self._prime_job = None
            self.dispatcher.set_generation(self._generation)

        if self._prime_job is not None:
            if self._prime_job.prime_failed.is_set():
                self._prime_needed = True
                self._prime_job = None
            elif self._prime_job.prime_complete.is_set():
                self._prime_job = None

        force_prime = self._prime_needed
        now_ts = _timestamp(now)
        self._seen_keys = _unexpired_seen_keys(self._seen_keys, now_ts)
        selected = set(hooks.events).intersection(HOOK_EVENTS)
        settings = {kind: kind in selected for kind in NOTIFICATION_KINDS}
        by_key: Dict[str, PreparedEvent] = {}
        for candidate in plan(previous, current, now, set(), settings):
            if candidate.get("kind") not in selected:
                continue
            prepared = prepare_event(candidate)
            if prepared is None or prepared.key in by_key:
                continue
            # 基準値記録では、現在あるイベントを台帳へ正確に残すため seen を
            # 適用しない。通常評価では台帳の保持期間内に dispatcher に渡した
            # キーを再度評価しない (queued / dropped / failed を問わず best-effort)。
            if force_prime or prepared.key not in self._seen_keys:
                by_key[prepared.key] = prepared
        prepared_events = list(by_key.values())
        if not prepared_events and not force_prime:
            return  # 空の通常評価では台帳を読まない (dispatcher の I/O を毎描画回さない)
        # 基準値として観測したキーも、台帳へ保存できるかどうかに関わらず
        # 台帳の保持期間は既知にする。保存失敗後に消えて再出現した同じイベントを
        # 新規扱いしないためである。force_prime の再試行では台帳へ残す必要が
        # あるので、上の候補集計では seen を適用しないままにしている。
        for key in by_key:
            self._seen_keys.setdefault(key, now_ts)
        job = self.dispatcher.enqueue_batch(
            ledger=self.ledger, generation=self._generation,
            fingerprint_value=fingerprint_value, argv=list(hooks.argv),
            events=prepared_events, now=now, force_prime=force_prime)
        if job is not None:
            if force_prime:
                self._prime_job = job
                # 同じ dispatcher の FIFO で後続がこの基準値記録のあとに処理される。
                # 失敗したときだけ prime_failed を次回評価で見て再び force_prime にする。
                self._prime_needed = False
        else:
            if force_prime:
                self._prime_job = None
            log.warning("外部フックの待ち行列がいっぱいのためイベントを捨てました")

    def close(self) -> None:
        self.dispatcher.close()
