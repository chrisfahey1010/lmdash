"""Read-only detection of the optional systemd user supervisor."""

from dataclasses import dataclass
from typing import Literal
import subprocess

Reason = Literal['user_manager_unavailable', 'literal_argv_unsupported']


def _output(argv: list[str]) -> str | None:
    try:
        result = subprocess.run(argv, check=False, capture_output=True, text=True,
                                errors='replace', stdin=subprocess.DEVNULL, timeout=2)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def user_manager_available() -> bool:
    # Read a manager property, not the status of any particular service or socket.
    return bool(_output(['systemctl', '--user', 'show', '--property=Version', '--value']))


@dataclass(frozen=True)
class Supervisor:
    reason: Reason | None = None

    @property
    def available(self) -> bool:
        return self.reason is None

    def describe(self) -> dict:
        return {'available': self.available, 'reason': self.reason}

    def require(self) -> None:
        if self.reason == 'user_manager_unavailable':
            raise RuntimeError('Managed Start/Stop requires a working systemd user manager.')
        if self.reason == 'literal_argv_unsupported':
            raise RuntimeError('Managed Start/Stop requires systemd-run with literal argument support.')

    @classmethod
    def detect(cls):
        if not user_manager_available():
            return cls('user_manager_unavailable')
        if '--expand-environment=' not in (_output(['systemd-run', '--help']) or ''):
            return cls('literal_argv_unsupported')
        return cls()
