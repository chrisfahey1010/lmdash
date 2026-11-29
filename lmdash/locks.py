"""Open private state lock files without following the final path component."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path


def _legacy_mode(info: os.stat_result) -> bool:
    # The old foreground path created an empty file with the default umask.
    return info.st_size == 0 and stat.S_IMODE(info.st_mode) in (0o640, 0o644)


def _validate(info: os.stat_result, error: str, *, allow_legacy: bool) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or (stat.S_IMODE(info.st_mode) != 0o600 and not (allow_legacy and _legacy_mode(info)))):
        raise RuntimeError(error)


def privatize_legacy_lock(fd: int) -> None:
    """After acquiring the exclusive lock, tighten that inode in place."""
    info = os.fstat(fd)
    _validate(info, 'Expected a private regular lock owned by the current user.', allow_legacy=True)
    if _legacy_mode(info):
        os.fchmod(fd, 0o600)


@contextmanager
def private_lock_file(path: Path, *, allow_legacy: bool = False):
    error = f'Expected a private regular lock owned by the current user: {path}'
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, 0o600)
    except OSError as exc:
        raise RuntimeError(error) from exc
    try:
        _validate(os.fstat(fd), error, allow_legacy=allow_legacy)
        yield fd
    finally:
        os.close(fd)