"""Inter-process locks for cooperating file writers.

Config, last-good and rate-limit writers each lock a fixed sibling of their
destination. History, pending and closed-period writers share one fixed lock
per directory. History acquires the history and periods directories together
in canonical path order when a custom periods path spans directories. Code
inside that group calls only already-locked write helpers. Never nest lock
groups, remove lock files, or perform network requests while holding a lock.
"""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path


@contextmanager
def file_lock(target: Path):
    target = Path(target).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    # Lock a stable sibling, not the data inode replaced by os.replace.
    with target.with_name('.' + target.name + '.lock').open('a+b') as handle:
        if os.name == 'nt':
            import ctypes
            import msvcrt
            from ctypes import wintypes

            class OVERLAPPED(ctypes.Structure):
                _fields_ = [('Internal', ctypes.c_size_t), ('InternalHigh', ctypes.c_size_t),
                            ('Offset', wintypes.DWORD), ('OffsetHigh', wintypes.DWORD),
                            ('hEvent', wintypes.HANDLE)]

            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                          wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(OVERLAPPED)]
            kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                            wintypes.DWORD, ctypes.POINTER(OVERLAPPED)]
            native = msvcrt.get_osfhandle(handle.fileno())
            overlap = OVERLAPPED()
            if not kernel.LockFileEx(native, 2, 0, 1, 0, ctypes.byref(overlap)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                yield
            finally:
                if not kernel.UnlockFileEx(native, 0, 1, 0, ctypes.byref(overlap)):
                    raise ctypes.WinError(ctypes.get_last_error())
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


config_lock = file_lock


@contextmanager
def history_lock(*paths: Path):
    directories = {path.expanduser().parent.resolve() for path in paths}
    with ExitStack() as locks:
        for directory in sorted(directories, key=os.path.normcase):
            locks.enter_context(file_lock(directory / "history-storage"))
        yield
