"""Open private state lock files without following the final path component."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def private_lock_file(path: Path):
    error = f'Expected a private regular lock owned by the current user: {path}'
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY, 0o600)
    except OSError as exc:
        raise RuntimeError(error) from exc
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise RuntimeError(error)
        yield fd
    finally:
        os.close(fd)