"""Read-only detection of the optional systemd user supervisor."""

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal
import subprocess

from . import _listener_metadata

Reason = Literal['user_manager_unavailable', 'literal_argv_unsupported']
DASHBOARD_UNIT = 'lmdash.service'


def _query(argv: list[str]) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(argv, check=False, capture_output=True, text=True,
                              errors='replace', stdin=subprocess.DEVNULL, timeout=2,
                              env={'PATH': os.defpath, 'LC_ALL': 'C'} if argv[0] == 'systemd-run' else None)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _output(argv: list[str]) -> str | None:
    result = _query(argv)
    return result.stdout.strip() if result is not None and result.returncode == 0 else None


def user_manager_available() -> bool:
    # Read a manager property, not the status of any particular service or socket.
    return bool(_output(['systemctl', '--user', 'show', '--property=Version', '--value']))


def dashboard_fragment(checkout: Path) -> Path | None:
    """Read the resolved user unit. Only an explicit not-found permits installation."""
    keys = ('Id', 'LoadState', 'FragmentPath', 'WorkingDirectory', 'DropInPaths',
            'NeedDaemonReload', 'RootDirectory', 'RootImage')
    properties = ','.join((*keys, 'ExecStart'))
    result = _query(['systemctl', '--user', 'show', '--all', f'--property={properties}', DASHBOARD_UNIT])
    unit = dict(line.split('=', 1) for line in result.stdout.split('\n') if '=' in line) if result else {}
    if result is None or result.returncode != 0 or not set(keys).issubset(unit) or unit['Id'] != DASHBOARD_UNIT:
        raise RuntimeError(f'Cannot verify the effective {DASHBOARD_UNIT} in the systemd user manager.')
    if unit['NeedDaemonReload'] != 'no':
        raise RuntimeError(f'Refusing to use {DASHBOARD_UNIT}: effective unit has pending changes.')
    # Refuse drop-ins rather than assuming that only WorkingDirectory/ExecStart
    # could redirect a launch (e.g. ExecStartPre or a mount override).
    if unit['DropInPaths']:
        raise RuntimeError(f'Refusing to use {DASHBOARD_UNIT}: effective unit has drop-in overrides.')
    fragment = unit['FragmentPath']
    # systemctl omits an empty ExecStart array even with --all.
    command = unit.get('ExecStart', '')
    if unit['LoadState'] == 'not-found' and not any(unit[key] for key in (
        'FragmentPath', 'WorkingDirectory', 'RootDirectory', 'RootImage',
    )) and not command:
        return None
    if (unit['LoadState'] != 'loaded' or not Path(fragment).is_absolute()
            or unit['WorkingDirectory'] != str(checkout) or unit['RootDirectory'] or unit['RootImage']):
        raise RuntimeError(f'Refusing to use {DASHBOARD_UNIT}: effective WorkingDirectory or fragment does not match this checkout.')
    python = checkout / '.venv/bin/python'
    # `show` prints one brace-delimited record per command; the trailing
    # execution metadata changes on each start. Only accept the generated argv.
    prefix = f'{{ path={python} ; argv[]={python} -m lmdash serve ; ignore_errors=no ; '
    metadata = command.removeprefix(prefix)
    if not command.startswith(prefix) or metadata.partition(' }')[2] or not metadata.endswith(' }'):
        raise RuntimeError(f'Refusing to use {DASHBOARD_UNIT}: effective ExecStart does not match this checkout.')
    return Path(fragment)


@dataclass(frozen=True)
class Supervisor:
    reason: Reason | None = None

    @property
    def available(self) -> bool:
        return self.reason != 'user_manager_unavailable'

    @property
    def launch_available(self) -> bool:
        return self.reason is None

    def describe(self) -> dict:
        return {'available': self.available, 'reason': self.reason}

    def require(self, *, launch: bool = False) -> None:
        if self.reason == 'user_manager_unavailable':
            raise RuntimeError('Managed Start/Stop requires a working systemd user manager.')
        if launch and self.reason == 'literal_argv_unsupported':
            raise RuntimeError('Managed model launch requires systemd-run with literal argument support.')

    @classmethod
    def detect(cls):
        try:
            manager = _listener_metadata.user_systemctl(['show', '--property=Version', '--value'], timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            return cls('user_manager_unavailable')
        if manager.returncode != 0 or not manager.stdout.strip():
            return cls('user_manager_unavailable')
        if '--expand-environment=' not in (_output(['systemd-run', '--help']) or ''):
            return cls('literal_argv_unsupported')
        return cls()
