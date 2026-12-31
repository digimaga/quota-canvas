"""Atomic writes using a unique temporary file in the destination directory."""

import os
import secrets
import stat
from pathlib import Path
from typing import Callable


def atomic_write(
    path: Path,
    write_body: Callable,
    *,
    mode: int | None = None,
    before_replace: Callable[[], None] | None = None,
) -> None:
    """Write and sync a temporary file, then replace the destination.

    If supplied, before_replace can raise to cancel the replacement.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # O_EXCL ensures another writer cannot share this temporary file.  When the
    # caller fixed the destination mode (for example 0600 for a private ledger),
    # create the temporary file with that mode from the start so there is no
    # permissive window before fchmod.  Otherwise 0666 lets the kernel apply
    # umask without changing the process umask.
    create_mode = 0o666 if mode is None else stat.S_IMODE(mode)
    while True:
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(16)}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, create_mode)
            break
        except FileExistsError:
            continue
    try:
        with os.fdopen(fd, "wb") as handle:
            if mode is None:
                try:
                    file_mode = stat.S_IMODE(path.stat().st_mode)
                except FileNotFoundError:
                    file_mode = stat.S_IMODE(os.fstat(handle.fileno()).st_mode)
            else:
                file_mode = stat.S_IMODE(mode)
            os.fchmod(handle.fileno(), file_mode)
            write_body(handle)
            handle.flush()
            # Writing may clear set-ID bits; restore the complete mode afterward.
            os.fchmod(handle.fileno(), file_mode)
            os.fsync(handle.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def private_mode(path: Path) -> int:
    """Restrict private files without adding permissions to an existing file."""
    try:
        return stat.S_IMODE(path.stat().st_mode) & 0o600
    except FileNotFoundError:
        return 0o600
