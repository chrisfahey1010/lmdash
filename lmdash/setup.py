"""Local onboarding checks. Importing this module never assembles the app."""

import argparse
import errno
import hashlib
from importlib.util import find_spec
import json
import os
import re
import secrets
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Callable, Literal, cast

from .engine import EngineConfirmation, file_identity, parse_capabilities, supports_basic_cpu_launch
from .runs import run_port_claimed
from .settings import (CHECKOUT, ConfigChanged, FileSnapshot, ProfilePaths, ReservationBusy, Settings,
                       locked_config, locked_reservations, merge_config, profile_directory, publish_private,
                       read_config_file, safe_engine_path, validate_port)
from .starter_assets import MANUAL_BINARY, StarterAssets

SCHEMA_VERSION = 1
Status = Literal['not_configured', 'candidate', 'available', 'reachable', 'needs_input',
                 'conflict', 'unsupported']


@dataclass(frozen=True)
class Check:
    status: Status
    reason: str
    action: str | None = None
    details: dict = field(default_factory=dict, repr=False)
    values: dict[str, int | None] | None = None
    confirmation: EngineConfirmation | None = field(default=None, repr=False)

    def public(self, *, details: bool = False) -> dict:
        out = {'status': self.status, 'reason': self.reason, 'action': self.action}
        if details and self.details:
            out['details'] = self.details
        if self.values is not None:
            out['values'] = self.values
        return out


@dataclass(frozen=True)
class Result:
    command: str
    status: str = 'ok'
    checks: dict[str, Check] = field(default_factory=dict)
    plan_id: str | None = None

    @property
    def exit_code(self) -> int:
        return {'ok': 0, 'error': 1, 'blocked': 2}[self.status]

    def public(self, *, details: bool = False) -> dict:
        out = {'schema_version': SCHEMA_VERSION, 'command': self.command, 'status': self.status,
               'checks': {name: check.public(details=details) for name, check in self.checks.items()}}
        if self.plan_id is not None:
            out['plan_id'] = self.plan_id
        return out


def _manager_available() -> bool:
    # Use the host tool, not PATH. Query a property of the manager, not a unit.
    # Limit the bus to an existing Unix socket in the owner's runtime directory.
    if not (raw := os.environ.get('XDG_RUNTIME_DIR')):
        return False
    runtime = Path(raw)
    if not runtime.is_absolute():
        return False
    try:
        info = runtime.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            return False
        bus = (runtime / 'bus').lstat()
        if not stat.S_ISSOCK(bus.st_mode) or bus.st_uid != os.geteuid():
            return False
        output = subprocess.run(['/usr/bin/systemctl', '--user', 'show', '--property=Version', '--value'],
                                env={'XDG_RUNTIME_DIR': str(runtime), 'LC_ALL': 'C'},
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, timeout=2, check=False)
        return output.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _check_port(port: int, *, dashboard: bool = False, conflicts: tuple[int | None, ...] = ()) -> Check:
    validate_port(port)
    if port in conflicts:
        return Check('conflict', 'port_conflicts_with_config', 'choose_port')
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', port))
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            # Occupancy is expected for a service the user plans to observe.
            return Check('conflict' if dashboard else 'candidate', 'port_in_use',
                         'choose_dashboard_port' if dashboard else 'check_selected_endpoint')
        return Check('conflict', 'port_check_failed', 'choose_port')
    return Check('available', 'port_free')


def _check_root(root: Path) -> Check:
    details = {'path': str(root)}
    if not root.is_dir() or not os.access(root, os.R_OK | os.X_OK):
        return Check('needs_input', 'model_root_unavailable', 'choose_model_root', details)
    return Check('available', 'model_root_readable', details=details)


def _check_profile(settings: Settings, *, exists: bool) -> dict[str, Check]:
    catalog = settings.data / 'library.sqlite3'
    catalog_exists = catalog.is_file()
    return {
        'config': Check('available' if exists else 'not_configured',
                        'legacy_config' if exists and settings.legacy else 'config_valid' if exists
                        else 'legacy_profile' if settings.legacy else 'config_missing',
                        details={'path': str(settings.config_path)}),
        'catalog': Check('available' if catalog_exists else 'not_configured',
                         'catalog_present' if catalog_exists else 'catalog_missing',
                         details={'path': str(catalog)}),
    }


def _check_platform() -> dict[str, Check]:
    linux = sys.platform == 'linux'
    python = (3, 11) <= sys.version_info[:2] < (3, 15)
    return {'linux': Check('available' if linux else 'unsupported', 'linux' if linux else 'requires_linux'),
            'python': Check('available' if python else 'unsupported',
                            'python_supported' if python else 'python_unsupported')}


def preflight(*, model_root: Path | None = None, dashboard_port: int | None = None,
              observe_llm_port: int | None = None, comfyui_port: int | None = None) -> Result:
    """Read settings and selected locations/ports without scanning or connecting."""
    checks = _check_platform()
    try:
        settings, exists = _read_profile()
        checks.update(_check_profile(settings, exists=exists))
    except (OSError, ValueError, RuntimeError):
        checks['config'] = Check('unsupported', 'config_invalid', 'review_config')
        return Result('preflight', 'error', checks)
    manager = _manager_available()
    checks['user_manager'] = Check('available' if manager else 'not_configured',
                                   'user_manager_available' if manager else 'user_manager_unavailable',
                                   None if manager else 'use_foreground')
    for name in ('llama-server', 'strata'):
        path = shutil.which(name)
        checks[f'{name.replace("-", "_")}_on_path'] = (
            Check('candidate', 'path_candidate', 'review_candidate', {'path': path}) if path
            else Check('not_configured', 'path_candidate_missing'))
    checks['model_root'] = (_check_root(model_root) if model_root is not None else
                            Check('not_configured', 'model_root_not_selected', 'choose_model_root'))
    dashboard = dashboard_port or settings.port
    observed = observe_llm_port or settings.observe_llm_port
    comfyui = comfyui_port or settings.comfyui_port
    other = settings.integration_ports(excluding='comfyui')
    for key, port, conflicts in (('dashboard_port', dashboard_port, (observed, comfyui, *other)),
                                 ('observe_llm_port', observe_llm_port, (dashboard, comfyui, *other)),
                                 ('comfyui_port', comfyui_port,
                                  settings.integration_conflicts('comfyui', dashboard=dashboard, observed=observed))):
        checks[key] = (_check_port(port, dashboard=key == 'dashboard_port', conflicts=conflicts) if port is not None
                       else Check('not_configured', 'port_not_selected'))
    return Result('preflight', 'blocked' if _blocked(checks) else 'ok', checks)


def _absolute_path(raw: Path | str) -> Path:
    if not isinstance(raw, (str, Path)) or any(ord(c) < 32 or ord(c) == 127 for c in str(raw)):
        raise ValueError('Expected an absolute path.')
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError('Expected an absolute path.')
    return path


@dataclass(frozen=True)
class SetupChoices:
    model_root: Path | None = None
    llama_binary: Path | None = None
    observe_llm_port: int | None = None
    comfyui_port: int | None = None

    def __post_init__(self):
        for name in ('model_root', 'llama_binary'):
            if (value := getattr(self, name)) is not None:
                object.__setattr__(self, name, _absolute_path(value))
        for value in (self.observe_llm_port, self.comfyui_port):
            if value is not None:
                validate_port(value)

    def updates(self) -> dict[str, str | int]:
        return {item.name: str(value) if isinstance(value, Path) else value
                for item in fields(self) if (value := getattr(self, item.name)) is not None}


EngineCandidateId = Literal['configured', 'pinned', 'system', 'system_local', 'starter', 'local']
_PACKAGE_BINARIES = {'system': Path('/usr/bin/llama-server'), 'system_local': Path('/usr/local/bin/llama-server')}
_CANDIDATE_IDS = {'configured', 'pinned', 'starter', *_PACKAGE_BINARIES}


def _inspect_binary(binary: Path) -> tuple[Check, Path | None, tuple[int, ...] | None]:
    details = {'path': str(binary)}
    try:
        path = binary.resolve(strict=True)
        info = path.stat()
    except FileNotFoundError:
        return Check('needs_input', 'engine_candidate_missing', 'choose_engine', details), None, None
    except (OSError, RuntimeError):
        return Check('needs_input', 'engine_candidate_unexecutable', 'choose_engine', details), None, None
    if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_ISUID | stat.S_ISGID) or not os.access(path, os.X_OK):
        return Check('needs_input', 'engine_candidate_unexecutable', 'choose_engine', details), None, None
    return Check('candidate', 'engine_candidate_found', 'validate_engine_on_apply', details), path, file_identity(info)


def _candidate_paths(settings: Settings) -> dict[str, Path]:
    candidates = {'pinned': settings.data / MANUAL_BINARY, **_PACKAGE_BINARIES}
    if not settings.legacy:
        candidates['starter'] = StarterAssets(settings.data).engine_path
    if settings.registered_llama_binary is not None:
        candidates['configured'] = settings.registered_llama_binary
    return candidates


def _trusted_candidate(candidate_id: str, path: Path) -> tuple[Check, Path | None, tuple[int, ...] | None]:
    check, binary, identity = _inspect_binary(path)
    if binary is None:
        return check, None, None
    if candidate_id == 'local' and binary.name != 'llama-server':
        return Check('unsupported', 'engine_candidate_not_trusted', 'choose_engine'), None, None
    owner = 0 if candidate_id in _PACKAGE_BINARIES else os.geteuid() if candidate_id in ('pinned', 'starter') else None
    local_build = candidate_id in ('local', 'configured') and binary.name == 'llama-server'
    if binary != path or not safe_engine_path(binary, owner=owner, local_build=local_build):
        return Check('unsupported', 'engine_candidate_not_trusted', 'register_engine_in_cli'), None, None
    return check, binary, identity


def engine_candidates(*, paths: ProfilePaths | None = None) -> dict[str, Check]:
    """Read-only candidates for a browser; render with Check.public() to redact paths."""
    paths = paths or ProfilePaths.load()
    paths.validate()
    raw = _raw(_snapshot(paths))
    return {candidate: _trusted_candidate(candidate, path)[0]
            for candidate, path in _candidate_paths(Settings.parse(paths, raw)).items()}


def _engine_output(path: Path, fd: int, option: str) -> str:
    """Read bounded version/help from the explicitly approved exact candidate."""
    timeout = 4
    limit = 512 * 1024
    argv = [str(path), option]
    with subprocess.Popen(argv, executable=f'/proc/self/fd/{fd}', pass_fds=(fd,),
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, cwd=path.parent, start_new_session=True,
                          env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}) as child:
        assert child.stdout is not None
        deadline = time.monotonic() + timeout
        output = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise subprocess.TimeoutExpired(argv, timeout)
                    chunk = os.read(child.stdout.fileno(), min(65536, limit - len(output) + 1))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > limit:
                        raise ValueError('Engine capability response too large.')
            code = child.wait(timeout=max(0, deadline - time.monotonic()))
        finally:
            if child.returncode is None:
                # This subprocess owns a new session; don't signal any existing service.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if code in (126, 127):
            raise OSError('Engine loader failed.')
        if code:
            raise subprocess.CalledProcessError(code, argv)
    return output.decode('utf-8', errors='replace')


def _confirm_binary(path: Path, identity: tuple[int, ...]) -> Check:
    def changed() -> Check:
        return Check('conflict', 'engine_candidate_changed', 'create_new_plan')

    def same_candidate() -> bool:
        _, resolved, current = _inspect_binary(path)
        return (resolved, current) == (path, identity)

    try:
        # Pin the validated inode across subprocess creation, not just the path.
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
        try:
            if file_identity(os.fstat(fd)) != identity or not same_candidate():
                return changed()
            version = _engine_output(path, fd, '--version')
            if not same_candidate():
                return changed()
            help_text = _engine_output(path, fd, '--help')
            if not same_candidate():
                return changed()
        finally:
            os.close(fd)
    except OSError:
        return Check('needs_input', 'engine_candidate_unexecutable', 'choose_engine')
    except subprocess.TimeoutExpired:
        return Check('unsupported', 'engine_probe_timed_out', 'choose_engine')
    except (ValueError, subprocess.SubprocessError):
        return Check('unsupported', 'engine_candidate_unsupported', 'choose_engine')
    caps = parse_capabilities(version, help_text)
    if not supports_basic_cpu_launch(caps):
        return Check('unsupported', 'engine_candidate_unsupported', 'choose_engine')
    return Check('available', 'engine_capabilities_verified', confirmation=EngineConfirmation(path, identity, caps))


def _check_choices(choices: SetupChoices, settings: Settings) -> dict[str, Check]:
    checks = {}
    if choices.model_root is not None:
        checks['model_root'] = _check_root(choices.model_root)
    observed = choices.observe_llm_port or settings.observe_llm_port
    comfyui = choices.comfyui_port or settings.comfyui_port
    if choices.observe_llm_port is not None:
        checks['observe_llm_port'] = _check_port(choices.observe_llm_port, conflicts=(
            settings.port, comfyui, *settings.integration_ports(legacy_defaults=True)))
    if choices.comfyui_port is not None:
        if issue := settings.observe_integration_issue('comfyui'):
            checks['comfyui_port'] = Check('conflict', issue, 'edit_local_lmdash_config_toml')
        else:
            checks['comfyui_port'] = _check_port(
                choices.comfyui_port, conflicts=settings.integration_conflicts('comfyui', observed=observed))
    return checks


def _blocked(checks: dict[str, Check]) -> bool:
    return any(c.status in {'needs_input', 'conflict', 'unsupported'} for c in checks.values())


def _issue(command, check, status, reason, action, *, error=False) -> Result:
    return Result(command, 'error' if error else 'blocked', {check: Check(status, reason, action)})


def _snapshot(paths: ProfilePaths) -> FileSnapshot | None:
    try:
        with profile_directory(paths.config_path.parent) as directory:
            return read_config_file(paths.config_path.name, directory=directory)
    except FileNotFoundError:
        return None


def _read_profile() -> tuple[Settings, bool]:
    paths = ProfilePaths.load()
    raw = _raw(_snapshot(paths))
    return Settings.parse(paths, raw), raw is not None


def _raw(snapshot: FileSnapshot | None) -> bytes | None:
    return snapshot.raw if snapshot is not None else None


def _digest(raw: bytes | None) -> str | None:
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def _profile_id(paths: ProfilePaths) -> str:
    return _digest(os.fsencode('\0'.join(map(str, (CHECKOUT, Path.home(), paths.config_path,
                                                   paths.data, paths.state))))) or ''


def _changes(settings: Settings, raw: bytes | None, choices: SetupChoices) -> dict[str, Check]:
    original = tomllib.loads(raw.decode('utf-8')) if raw is not None else {}
    effective = {'model_root': settings.root, 'llama_binary': settings.binary,
                 'observe_llm_port': settings.observe_llm_port, 'comfyui_port': settings.comfyui_port}
    checks = {}
    for key, value in choices.updates().items():
        previous = effective[key]
        reason = ('value_unchanged' if original.get(key) == value else
                  'replace_value' if key in original else 'set_value')
        if isinstance(value, int):
            checks[f'change_{key}'] = Check('available', reason, values={
                'before': previous if isinstance(previous, int) else None, 'after': value})
        else:
            checks[f'change_{key}'] = Check('available', reason, details={
                'before': str(previous) if previous is not None else None, 'after': value})
    return checks


def plan(choices: SetupChoices, *, paths: ProfilePaths | None = None, local_cli: bool = False) -> Result:
    """Preview and record typed changes without running an engine or contacting an endpoint."""
    if choices.llama_binary is not None and not local_cli:
        return _issue('plan', 'llama_binary', 'unsupported', 'engine_candidate_not_trusted', 'choose_engine_candidate')
    return _plan(choices, paths=paths)


def plan_engine_candidate(candidate_id: str, *, paths: ProfilePaths | None = None) -> Result:
    """Preview a browser-selectable candidate by fixed ID, never by a submitted path."""
    if not isinstance(candidate_id, str) or candidate_id not in _CANDIDATE_IDS:
        return _issue('plan', 'llama_binary', 'unsupported', 'engine_candidate_not_trusted', 'choose_engine_candidate')
    return _plan(SetupChoices(), paths=paths, candidate_id=cast(EngineCandidateId, candidate_id))


def _plan(choices: SetupChoices, *, paths: ProfilePaths | None, candidate_id: EngineCandidateId | None = None,
          reviewed: Callable[[bytes | None, Path, tuple[int, ...]], bool] | None = None) -> Result:
    if candidate_id is None and not choices.updates():
        return _issue('plan', 'plan', 'needs_input', 'no_choices_selected', 'choose_setup_options')
    try:
        paths = paths or ProfilePaths.load()
        paths.validate()
        raw = _raw(_snapshot(paths))
        settings = Settings.parse(paths, raw)
        checks = _check_choices(choices, settings)
        identity = None
        binary = None
        if candidate_id is not None:
            selected = choices.llama_binary if candidate_id == 'local' else _candidate_paths(settings).get(candidate_id)
            if selected is None:
                return _issue('plan', 'llama_binary', 'needs_input', 'engine_candidate_missing', 'choose_engine')
            if candidate_id == 'starter' and settings.llama_binary_literal not in (None, str(selected)):
                return _issue('plan', 'llama_binary', 'conflict', 'starter_custom_engine', 'keep_existing_engine')
            checks['llama_binary'], binary, identity = _trusted_candidate(candidate_id, selected)
            if candidate_id == 'local':
                if not (binary and identity and reviewed and reviewed(raw, binary, identity)):
                    return _stale()
                if binary == settings.registered_llama_binary:
                    candidate_id = 'configured'
        elif choices.llama_binary is not None:
            checks['llama_binary'], binary, identity = _inspect_binary(choices.llama_binary)
        if binary is not None:
            choices = replace(choices, llama_binary=binary)
        if _blocked(checks):
            return Result('plan', 'blocked', checks)
        # Checking the configured candidate verifies the resolved executable;
        # it does not rewrite an alias that the user chose for that executable.
        merged = raw if candidate_id == 'configured' and raw is not None else merge_config(settings, raw, choices.updates())
        checks.update(_changes(settings, raw, choices))
        if candidate_id == 'configured' and 'change_llama_binary' in checks:
            checks['change_llama_binary'] = replace(checks['change_llama_binary'], reason='value_unchanged')
        receipt = {'version': SCHEMA_VERSION, 'profile': _profile_id(paths), 'before': _digest(raw),
                   'after': _digest(merged), 'legacy': settings.legacy, 'choices': choices.updates(),
                   'engine_identity': identity, 'candidate_id': candidate_id}
    except ValueError:
        return _issue('plan', 'config', 'unsupported', 'config_not_editable', 'review_config', error=True)
    except (OSError, RuntimeError):
        return _issue('plan', 'config', 'unsupported', 'config_not_accessible', 'review_config', error=True)

    plan_id = secrets.token_hex(16)
    location = paths.state / 'setup-plans' / f'{plan_id}.json'
    try:
        with profile_directory(location.parent, create=True, private=True) as directory:
            publish_private(location, directory, json.dumps(receipt).encode('utf-8'), private_dir=True)
    except (OSError, ValueError, RuntimeError):
        return _issue('plan', 'plan', 'unsupported', 'receipt_not_writable', 'review_state_directory', error=True)
    checks['plan'] = Check('available', 'plan_ready', 'review_then_apply')
    return Result('plan', checks=checks, plan_id=plan_id)


def _read_receipt(paths: ProfilePaths, plan_id: str) -> tuple[dict, SetupChoices]:
    location = paths.state / 'setup-plans' / f'{plan_id}.json'
    with profile_directory(location.parent, private=True) as directory:
        snapshot = read_config_file(location.name, directory=directory, private=True)
    if snapshot is None:
        raise FileNotFoundError()
    receipt = json.loads(snapshot.raw)
    if (not isinstance(receipt, dict)
            or receipt.keys() != {'version', 'profile', 'before', 'after', 'legacy', 'choices',
                                  'engine_identity', 'candidate_id'}
            or type(receipt['version']) is not int or receipt['version'] != SCHEMA_VERSION
            or type(receipt['legacy']) is not bool
            or any(not isinstance(receipt[key], str) or not re.fullmatch(r'[0-9a-f]{64}', receipt[key])
                   for key in ('profile', 'before', 'after') if key != 'before' or receipt[key] is not None)):
        raise ValueError('Unsupported receipt.')
    choices = SetupChoices(**receipt['choices'])
    if not choices.updates() or choices.updates() != receipt['choices']:
        raise ValueError('Unsupported receipt choices.')
    identity = receipt['engine_identity']
    if (identity is not None if choices.llama_binary is None else
            not isinstance(identity, list) or len(identity) != 4 or any(type(i) is not int for i in identity)):
        raise ValueError('Unsupported engine identity.')
    candidate_id = receipt['candidate_id']
    if candidate_id is not None and (choices.llama_binary is None or candidate_id not in _CANDIDATE_IDS | {'local'}):
        raise ValueError('Unsupported candidate.')
    return receipt, choices


def _stale() -> Result:
    return _issue('apply', 'plan', 'conflict', 'plan_stale', 'create_new_plan')


def _confirm_candidate(paths: ProfilePaths, binary: Path, identity: tuple[int, ...]) -> Check:
    starter = StarterAssets(paths.data)
    if binary != starter.engine_path:
        return _confirm_binary(binary, identity)
    try:
        before = starter.verify_engine()
        result = _confirm_binary(binary, identity)
        if starter.engine_signature() == before:
            return result
    except TimeoutError:
        return Check('needs_input', 'starter_verification_timed_out', 'retry_verification')
    except (OSError, RuntimeError):
        pass
    return Check('conflict', 'starter_asset_changed', 'verify_download')


def _verify_unchanged_engine(paths: ProfilePaths, directory: int, snapshot: FileSnapshot,
                             plan_id: str, receipt: dict, binary: Path, identity: tuple[int, ...]) -> Result:
    # With no config-byte change there is no config revision to record verification.
    stamp = paths.state / 'setup-plans' / f'{plan_id}.verified'
    digest = hashlib.sha256(json.dumps(receipt, sort_keys=True).encode()).hexdigest().encode('ascii')
    unchanged = Check('available', 'already_applied')
    with profile_directory(stamp.parent, private=True) as state:
        stamped = read_config_file(stamp.name, directory=state, private=True)
        if stamped is not None:
            if stamped.raw != digest:
                return _issue('apply', 'plan', 'unsupported', 'receipt_invalid', 'create_new_plan', error=True)
            return Result('apply', checks={'plan': unchanged})
        checked = _confirm_candidate(paths, binary, identity)
        if _blocked({'llama_binary': checked}):
            return Result('apply', 'blocked', {'llama_binary': checked})
        if read_config_file(paths.config_path.name, directory=directory) != snapshot:
            return _stale()
        publish_private(stamp, state, digest, private_dir=True)
    return Result('apply', checks={'llama_binary': checked, 'plan': unchanged})


def _apply_locked(paths: ProfilePaths, directory: int, plan_id: str, receipt: dict, choices: SetupChoices) -> Result:
    snapshot = read_config_file(paths.config_path.name, directory=directory)
    raw = _raw(snapshot)
    current = _digest(raw)
    settings = Settings.parse(paths, raw)
    if choices.comfyui_port is not None and (issue := settings.observe_integration_issue('comfyui')):
        return _issue('apply', 'comfyui_port', 'conflict', issue, 'edit_local_lmdash_config_toml')
    for key in ('comfyui_port', 'observe_llm_port'):
        candidate = getattr(choices, key)
        if candidate is None:
            continue
        try:
            claimed = run_port_claimed(paths.state, candidate)
        except RuntimeError:
            claimed = True
        if claimed:
            return _issue('apply', key, 'conflict', 'port_conflicts_with_config', 'select_different_port')
    if current == receipt['after'] and choices.llama_binary is None:
        os.fsync(directory)
        return Result('apply', checks={'plan': Check('available', 'already_applied')})
    if current not in (receipt['before'], receipt['after']):
        return _stale()
    if settings.legacy != receipt['legacy']:
        return _stale()
    checks = _check_choices(choices, settings)
    if _blocked(checks):
        return Result('apply', 'blocked', checks)
    candidate_id = receipt['candidate_id']
    merged = raw if candidate_id == 'configured' and raw is not None else merge_config(settings, raw, choices.updates())
    if _digest(merged) != receipt['after']:
        return _stale()
    result: dict[str, Check] = {}
    if choices.llama_binary is not None:
        if candidate_id == 'starter' and settings.llama_binary_literal not in (None, str(choices.llama_binary)):
            return _stale()
        if candidate_id is not None:
            selected = choices.llama_binary if candidate_id == 'local' else _candidate_paths(settings).get(candidate_id)
            if selected is None or selected != choices.llama_binary:
                return _stale()
            check, binary, identity = _trusted_candidate(candidate_id, selected)
        else:
            check, binary, identity = _inspect_binary(choices.llama_binary)
        if identity is None or binary is None:
            return Result('apply', 'blocked', {'llama_binary': check})
        if binary != choices.llama_binary or list(identity) != receipt['engine_identity']:
            return _issue('apply', 'llama_binary', 'conflict', 'engine_candidate_changed', 'create_new_plan')
        if current == receipt['after']:
            os.fsync(directory)
            if current != receipt['before']:
                return Result('apply', checks={'plan': Check('available', 'already_applied')})
            assert snapshot is not None
            return _verify_unchanged_engine(paths, directory, snapshot, plan_id, receipt, binary, identity)
        result['llama_binary'] = _confirm_candidate(paths, binary, identity)
        if _blocked(result):
            return Result('apply', 'blocked', result)
    publish_private(paths.config_path, directory, merged, expected=snapshot)
    result['plan'] = Check('available', 'config_applied', 'run_doctor')
    return Result('apply', checks=result)


def apply(plan_id: str, *, paths: ProfilePaths | None = None, local_cli: bool = False) -> Result:
    """Apply a previously approved plan. Never probe an endpoint during apply."""
    if not isinstance(plan_id, str) or not re.fullmatch(r'[0-9a-f]{32}', plan_id):
        return _issue('apply', 'plan', 'needs_input', 'invalid_plan_id', 'create_new_plan')
    try:
        paths = paths or ProfilePaths.load()
        paths.validate()
        receipt, choices = _read_receipt(paths, plan_id)
    except FileNotFoundError:
        return _issue('apply', 'plan', 'needs_input', 'plan_not_found', 'create_new_plan')
    except (TypeError, OSError, ValueError, RuntimeError):
        return _issue('apply', 'plan', 'unsupported', 'receipt_invalid', 'create_new_plan', error=True)
    if receipt['profile'] != _profile_id(paths):
        return _stale()
    if choices.llama_binary is not None and receipt['candidate_id'] is None and not local_cli:
        return _issue('apply', 'llama_binary', 'unsupported', 'engine_candidate_not_trusted', 'choose_engine_candidate')
    try:
        with locked_reservations(paths.state), locked_config(paths, create=receipt['before'] is None) as directory:
            return _apply_locked(paths, directory, plan_id, receipt, choices)
    except (ConfigChanged, FileNotFoundError):
        return _stale()
    except (ReservationBusy, BlockingIOError):
        return _issue('apply', 'config', 'conflict', 'config_busy', 'retry_apply')
    except (OSError, ValueError, RuntimeError):
        return _issue('apply', 'config', 'unsupported', 'config_not_writable', 'review_config', error=True)


class _UsageError(ValueError):
    pass


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault('allow_abbrev', False)
        super().__init__(*args, **kwargs)

    def error(self, message):
        # argparse's default diagnostics can echo untrusted inputs verbatim.
        raise _UsageError()


def _port_arg(raw: str) -> int:
    if not re.fullmatch(r'[0-9]{1,5}', raw):
        raise argparse.ArgumentTypeError('expected a numeric loopback port')
    return validate_port(int(raw))


def _path_arg(raw: str) -> Path:
    return _absolute_path(raw)


Endpoint = Literal['observe-llm', 'comfyui']


def _check_observed_llm(port: int, binary: Path | None) -> Check:
    from .endpoints import LoopbackEndpoint, ProbeReason, ProbeState, classify_listener, probe_models

    endpoint = LoopbackEndpoint(port)
    result = probe_models(endpoint, listener=classify_listener(endpoint, registered_binary=binary))
    reason = result.reason.value
    if result.state is ProbeState.REACHABLE:
        return Check('reachable', reason, None if result.connection_verified else 'load_model_in_original_server')
    if result.reason is ProbeReason.SOCKET_ACTIVATED:
        return Check('unsupported', reason, 'use_running_server_without_socket_activation')
    if result.reason is ProbeReason.UNIDENTIFIED_LISTENER:
        return Check('conflict', reason, 'choose_known_inference_port')
    return Check('needs_input', reason, 'review_selected_endpoint')


def _check_observed_comfyui(port: int) -> Check:
    from .services import check_integration

    row = check_integration('comfyui', port)
    reason = row['reason']
    if row['state'] == 'running':
        return Check('reachable', reason)
    if reason == 'socket_activated':
        return Check('unsupported', reason, 'use_running_server_without_socket_activation')
    if reason == 'unidentified_listener':
        return Check('conflict', reason, 'choose_known_integration_port')
    return Check('needs_input', reason, 'review_selected_endpoint')


def doctor(*, check_endpoint: Endpoint | None = None,
           probe: Callable[[Endpoint, int], Check] | None = None) -> Result:
    """Check local app prerequisites without starting it or probing by default.

    The optional trusted adapter receives only the chosen endpoint ID and its
    validated configured port. Return stable reason and action codes, not raw
    HTTP data; doctor discards any extra details from the adapter.
    """
    checks = _check_platform()
    try:
        settings, exists = _read_profile()
        checks.update(_check_profile(settings, exists=exists))
    except (OSError, ValueError, RuntimeError):
        checks['config'] = Check('unsupported', 'config_invalid', 'review_config')
        return Result('doctor', 'error', checks)

    deps = all(find_spec(name) is not None for name in ('fastapi', 'uvicorn'))
    checks['app_runtime'] = (Check('available', 'app_dependencies_present') if deps
                             else Check('needs_input', 'app_dependencies_missing', 'install_app_dependencies'))
    index = CHECKOUT / 'web/dist/index.html'
    checks['app_assets'] = (Check('available', 'app_assets_present') if index.is_file()
                            else Check('needs_input', 'app_assets_missing', 'build_or_install_app_assets'))
    endpoint_ports: dict[Endpoint, tuple[str, int | None]] = {
        'observe-llm': ('observe_llm_port', settings.observe_llm_port),
        'comfyui': ('comfyui_port', settings.comfyui_port),
    }
    conflicts = {'observe-llm': (settings.port, *settings.integration_ports()),
                 'comfyui': settings.integration_conflicts('comfyui')}
    for endpoint, (key, port) in endpoint_ports.items():
        if port is None:
            checks[key] = (Check('needs_input', 'endpoint_not_configured', 'choose_endpoint_port')
                           if endpoint == check_endpoint else Check('not_configured', 'endpoint_not_configured'))
        elif port in conflicts[endpoint]:
            checks[key] = Check('conflict', 'port_conflicts_with_config', 'choose_port')
        elif endpoint != check_endpoint:
            checks[key] = Check('candidate', 'endpoint_configured_not_checked', 'check_selected_endpoint')
        else:
            try:
                if probe is not None:
                    checked = probe(endpoint, port)
                elif endpoint == 'comfyui':
                    checked = _check_observed_comfyui(port)
                else:
                    checked = _check_observed_llm(port, settings.registered_llama_binary)
                # Details from network adapters are never part of doctor, even with --details.
                checks[key] = Check(checked.status, checked.reason, checked.action)
            except (OSError, ValueError, RuntimeError):
                checks[key] = Check('conflict', 'endpoint_check_failed', 'review_selected_endpoint')
    return Result('doctor', 'blocked' if _blocked(checks) else 'ok', checks)


def _print_result(result: Result, *, as_json: bool, details: bool) -> int:
    out = result.public(details=details)
    if as_json:
        print(json.dumps(out, ensure_ascii=True, sort_keys=True))
    else:
        print(f'LMDash {result.command}: {result.status}')
        for key, check in out['checks'].items():
            print(f"  {key.replace('_', ' ')}: {check['reason'].replace('_', ' ')}")
            if check['action']:
                print(f"    Next: {check['action'].replace('_', ' ')}")
            if 'values' in check:
                print(f"    {json.dumps(check['values'], sort_keys=True)}")
            if 'details' in check:
                print(f"    {json.dumps(check['details'], ensure_ascii=True, sort_keys=True)}")
        if result.plan_id is not None:
            if not details and any(c.details for key, c in result.checks.items() if key.startswith('change_')):
                print('  Local paths are hidden. Use --details to review them locally.')
            print(f'  After approval: lmdash setup apply {result.plan_id}')
    if result.exit_code:
        print('LMDash: review the result for the next action.', file=sys.stderr)
    return result.exit_code


def cli(argv: list[str]) -> int:
    parser = _Parser(prog='lmdash')
    commands = parser.add_subparsers(dest='command', required=True)
    health = commands.add_parser('doctor', help='Check configuration and local app prerequisites')
    health.add_argument('--json', action='store_true')
    health.add_argument('--details', action='store_true', help='Include local paths')
    health.add_argument('--check-endpoint', choices=('observe-llm', 'comfyui'),
                        help='Request a check of one explicitly configured endpoint (where supported)')
    setup = commands.add_parser('setup', help='Review local onboarding checks')
    operations = setup.add_subparsers(dest='operation', required=True)
    discover = operations.add_parser('preflight', help='Inspect selected local prerequisites without writes')
    discover.add_argument('--json', action='store_true')
    discover.add_argument('--details', action='store_true', help='Include local paths')
    discover.add_argument('--model-root', type=_path_arg)
    discover.add_argument('--dashboard-port', type=_port_arg)
    discover.add_argument('--observe-llm-port', type=_port_arg)
    discover.add_argument('--comfyui-port', type=_port_arg)
    preview = operations.add_parser('plan', help='Save a private preview; does not apply it')
    preview.add_argument('--json', action='store_true')
    preview.add_argument('--details', action='store_true', help='Include local paths and old/new values')
    preview.add_argument('--model-root', type=_path_arg)
    preview.add_argument('--llama-binary', type=_path_arg)
    preview.add_argument('--observe-llm-port', type=_port_arg)
    preview.add_argument('--comfyui-port', type=_port_arg)
    commit = operations.add_parser('apply', help='Approve and apply exactly one saved plan')
    commit.add_argument('--json', action='store_true')
    commit.add_argument('plan_id')
    try:
        args = parser.parse_args(argv)
    except (_UsageError, OSError, ValueError, RuntimeError):
        command = argv[0] if argv and argv[0] in {'setup', 'doctor'} else 'setup'
        return _print_result(Result(command, 'blocked', {'arguments': Check(
            'needs_input', 'invalid_arguments', 'review_help')}), as_json='--json' in argv, details=False)
    if args.command == 'doctor':
        result = doctor(check_endpoint=args.check_endpoint)
    elif args.operation == 'plan':
        result = plan(SetupChoices(args.model_root, args.llama_binary, args.observe_llm_port, args.comfyui_port),
                      local_cli=True)
    elif args.operation == 'apply':
        result = apply(args.plan_id, local_cli=True)
    else:
        result = preflight(model_root=args.model_root, dashboard_port=args.dashboard_port,
                           observe_llm_port=args.observe_llm_port, comfyui_port=args.comfyui_port)
    return _print_result(result, as_json=args.json, details=getattr(args, 'details', False))
