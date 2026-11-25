"""Read-only probes by default. Controls are fixed operations, never input argv."""

from __future__ import annotations

import fcntl
import os
import re
import select
import shutil
import signal
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from time import monotonic

from . import _listener_metadata as metadata
from .endpoints import ListenerKind, LoopbackEndpoint, ProbeReason, ProbeState, classify_listener, probe_metadata
from .locks import private_lock_file
from .runs import _bindable, _command, _json_get, _listeners, _owns_listeners, _show
from .settings import (PrivateSocket, PublicService, legacy_integration_port, profile_directory,
                       require_outside_checkout, xdg)

_NAMES = {
    "higgs": ("Higgs TTS 3", "TTS"),
    "parakeet": ("Parakeet", "STT"),
    "kokoro": ("Kokoro", "TTS"),
    "comfyui": ("ComfyUI", "Image"),
}
_SOCKET = "higgs-tts3.socket"
_WORKER = "higgs-tts3.service"
PRIVATE_SOCKET_ID = 'private_socket'
_COMFY_UNIT = "comfyui.service"
_COMFY_PORT = legacy_integration_port('comfyui')


def _row(service_id, state, label, detail, actions=()):
    name, kind = ('Private on-demand service', 'Service') if service_id == PRIVATE_SOCKET_ID else _NAMES[service_id]
    return {
        "id": service_id,
        "name": name,
        "kind": kind,
        "state": state,
        "label": label,
        "detail": detail,
        "actions": list(actions),
    }


def integration_issue(service: PublicService, port: int, reason: str, *, mode='not_connected') -> dict:
    state, label, detail = {
        'port_conflicts_with_config': ('conflict', 'Port reserved', 'This port is reserved for another local service.'),
        'config_busy': ('conflict', 'Local operation in progress', 'Refresh status and try again after it finishes.'),
        'not_listening': ('stopped', 'Not reachable', 'Nothing is listening on this localhost port.'),
        'unidentified_listener': ('conflict', 'Unverified listener', 'The listener could not be identified as this integration; no request was sent.'),
        'socket_activated': ('conflict', 'Socket activation', 'The endpoint may start a worker on contact; no request was sent.'),
        'wrong_api': ('unknown', 'Metadata unverified', 'The service did not return the expected read-only metadata.'),
        'timeout': ('unknown', 'Check timed out', 'The metadata check timed out.'),
        'response_too_large': ('unknown', 'Metadata unverified', 'The metadata response exceeded the check limit.'),
        'connection_failed': ('unknown', 'Not reachable', 'The localhost connection did not succeed.'),
        'endpoint_configured_not_checked': ('unknown', 'Not checked', 'This port is saved. Use Test connection to check it.'),
        'managed_port_change': ('conflict', 'Managed configuration preserved', 'Manage this integration in the local LMDash config.toml.'),
        'legacy_integration_preserved': ('conflict', 'Existing controls preserved', 'To switch to observe-only, follow the local config.toml instructions in SETUP.md.'),
    }.get(reason, ('unknown', 'Not saved', 'The local configuration could not be verified or saved. Review it and try again.'))
    return dict(_row(service, state, label, detail), port=port, mode=mode, reason=reason)


def _comfy_stats(doc: object) -> bool:
    return isinstance(doc, dict) and isinstance(doc.get('system'), dict) and isinstance(doc.get('devices'), list)


def _python_entrypoint(pid: Path, exe: Path) -> Path | None:
    # Direct script invocation only: no shell, -c, module or arbitrary arg matching.
    if not re.fullmatch(r'python(?:3(?:\.\d+)?)?', exe.name):
        return None
    with (pid / 'cmdline').open('rb') as stream:
        raw = stream.read(8193)
    argv = raw.split(b'\0')
    if len(raw) > 8192 or len(argv) < 3 or argv[-1] or argv[1].startswith(b'-') or not argv[1]:
        return None
    script = Path(os.fsdecode(argv[1]))
    if not script.is_absolute():
        script = (pid / 'cwd').readlink() / script
    return script.resolve(strict=True)


def _comfy_process(pid: Path, exe: Path) -> bool:
    script = _python_entrypoint(pid, exe)
    return bool(script and script.name == 'main.py' and script.parent.name.casefold() == 'comfyui'
                and (script.parent / 'server.py').is_file() and (script.parent / 'comfy').is_dir())


def _speech_process(pid: Path, exe: Path, script_name: str) -> bool:
    script = _python_entrypoint(pid, exe)
    return script is not None and script.name == script_name and script.is_file()


def _metadata_text(value: object, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip()) and value.isprintable()


def _kokoro_health(doc: object) -> bool:
    return isinstance(doc, dict) and doc.get('status') == 'ok' and _metadata_text(doc.get('voice_default'), 256)


def _parakeet_health(doc: object, pids: set[int]) -> bool:
    if not isinstance(doc, dict) or doc.get('ok') is not True or not _metadata_text(doc.get('model_dir'), 4096):
        return False
    pid = doc.get('pid')
    return type(pid) is int and pid > 1 and pids == {pid}


def check_integration(service: PublicService, port: int) -> dict:
    endpoint = LoopbackEndpoint(port)
    pids: set[int] = set()

    def identify(pid: Path, exe: Path) -> bool:
        if service == 'comfyui':
            return _comfy_process(pid, exe)
        script = {'kokoro': 'kokoro_server.py', 'parakeet': 'hermes_parakeet_server.py'}[service]
        if not _speech_process(pid, exe, script):
            return False
        pids.add(int(pid.name))
        return True

    listener = classify_listener(endpoint, identify=identify)
    return _probe_integration(service, endpoint, listener, pids=pids)


def _probe_integration(service: PublicService, endpoint: LoopbackEndpoint, listener: ListenerKind,
                       *, pids: set[int] | None = None) -> dict:
    port = endpoint.port
    path, valid = {
        'comfyui': ('/system_stats', _comfy_stats),
        'kokoro': ('/health', _kokoro_health),
        'parakeet': ('/health', lambda doc: _parakeet_health(doc, pids or set())),
    }[service]
    probe = probe_metadata(endpoint, listener=listener, path=path, valid=valid)
    if probe.state is not ProbeState.REACHABLE:
        return integration_issue(service, port, probe.reason.value)
    row = dict(_row(service, 'running', 'Running', 'Verified read-only metadata on localhost.'),
               mode='observed', port=port, reason=ProbeReason.METADATA_VERIFIED.value)
    if service == 'comfyui':
        row['url'] = f'http://127.0.0.1:{port}/'
    return row


_UNIT_PROPERTIES = ('Id', 'LoadState', 'ActiveState', 'SubState', 'MainPID', 'Job', 'NeedDaemonReload',
                    'TriggeredBy', 'Triggers', 'Sockets', 'KillMode', 'ControlGroup', 'InvocationID',
                    'FragmentPath', 'DropInPaths', 'ActiveEnterTimestampMonotonic',
                    'ActiveExitTimestampMonotonic', 'InactiveEnterTimestampMonotonic',
                    'InactiveExitTimestampMonotonic')


def _local_unit(unit: str) -> dict[str, str]:
    result = metadata.user_systemctl(['--all', '-p', ','.join(_UNIT_PROPERTIES), 'show', unit], timeout=2)
    props = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if (result.returncode or props.get('Id') != unit or props.get('LoadState') != 'loaded'
            or props.get('NeedDaemonReload') != 'no'
            or not {'Job', 'ActiveState', 'SubState', 'TriggeredBy'} <= props.keys()):
        raise RuntimeError('The configured user unit is not available or has pending changes.')
    return props


def _has_invocation(props: dict) -> bool:
    invocation = props.get('InvocationID', '')
    return bool(re.fullmatch(r'[0-9a-f]{32}', invocation) and invocation != '0' * 32)


def _unit_member(pid: Path, group: str) -> bool:
    with (pid / 'cgroup').open(encoding='utf-8') as stream:
        with_limit = stream.read(8193)
    return len(with_limit) <= 8192 and f'0::{group}' in with_limit.splitlines()


def _managed_check(port: int, unit: str, *, probe: bool) -> tuple[dict, dict[str, str]]:
    def row(state, label, detail, actions=(), **extra):
        return dict(_row('comfyui', state, label, detail, actions), port=port, mode='managed', **extra)

    try:
        props = _local_unit(unit)
        if props['TriggeredBy'].strip() or props.get('Sockets', '').strip() or metadata.socket_activated(port):
            return integration_issue('comfyui', port, 'socket_activated', mode='managed'), props
        state = props['ActiveState']
        if props['Job'] or state in ('activating', 'deactivating', 'reloading'):
            return row('loading', 'Transitioning', 'The configured unit has not settled.'), props
        inodes = metadata.listener_inodes(port, monotonic() + 0.5)
        pid = int(props.get('MainPID', '0'))
        if not inodes and not _bindable(port):
            return row('conflict', 'Port unavailable', 'This localhost port cannot be bound.'), props
        if not inodes and state == 'inactive' and props['SubState'] == 'dead' and pid == 0:
            actions = ['start'] if props.get('KillMode') in ('control-group', 'mixed') else []
            return row('stopped', 'Stopped', 'The configured user unit is stopped and the port is free.', actions), props
        if not inodes and state == 'active':
            return row('loading', 'Waiting for listener', 'The configured unit is active but has no verified listener.'), props
        if not inodes and state == 'failed':
            return row('failed', 'Unit failed', 'Review the configured unit locally before restarting.'), props
        group = props.get('ControlGroup', '')
        if not inodes or state != 'active' or pid <= 1 or not group.startswith('/') or not _has_invocation(props):
            return integration_issue('comfyui', port, 'unidentified_listener', mode='managed'), props
        process = Path('/proc') / str(pid)
        identity = metadata._process_identity(process)
        if (not metadata.identified_holders(port, inodes, None, monotonic() + 0.5,
                    identify=lambda candidate, _: candidate.name == str(pid) and _unit_member(candidate, group))
                or metadata._process_identity(process) != identity
                or _local_unit(unit) != props):
            return integration_issue('comfyui', port, 'unidentified_listener', mode='managed'), props
        evidence = {**props, 'listener_inodes': ','.join(sorted(inodes)), 'listener_process': repr(identity)}
        if not probe:
            return row('running', 'Listener verified', 'The configured user unit owns the listener.', ['stop']), evidence
        checked = _probe_integration('comfyui', LoopbackEndpoint(port), ListenerKind.RUNNING_SERVER)
        return dict(checked, actions=['stop'], mode='managed'), evidence
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return row('unknown', 'Unit unverified', 'The configured user unit and port could not be verified.'), {}


def managed_comfyui(port: int, unit: str, *, available: bool) -> tuple[dict, dict]:
    if not available:
        return dict(_row('comfyui', 'unknown', 'Controls unavailable', 'Start/Stop requires a working user manager.'),
                    mode='managed', port=port), {}
    return _managed_check(port, unit, probe=True)


def _local_action(action: str, *units: str) -> None:
    try:
        result = metadata.user_systemctl(['--job-mode=fail', action, *units], timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError('The user manager did not confirm the action. Recheck status locally.') from exc
    if result.returncode:
        raise RuntimeError('The user manager did not confirm the action. Recheck status locally.')


@contextmanager
def integration_control_lock(state: Path, service: str):
    path = state / f'{service}.lock'
    try:
        require_outside_checkout(state, path)
        with profile_directory(state, create=True), private_lock_file(path) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
    except BlockingIOError as exc:
        raise RuntimeError('An integration operation is already in progress.') from exc
    except (ValueError, OSError) as exc:
        raise RuntimeError('The private integration control state is unavailable.') from exc


def control_managed_comfyui(port: int, unit: str, action: str, authorize) -> dict:
    row, props = _managed_check(port, unit, probe=False)
    if action not in row['actions']:
        raise RuntimeError(row['detail'])
    current, current_props = _managed_check(port, unit, probe=False)
    if action not in current['actions'] or current_props != props:
        raise RuntimeError('The configured user unit or listener changed. No action was taken.')
    authorize(current_props)
    _local_action(action, unit)
    row, props = _managed_check(port, unit, probe=action == 'start')
    if (action == 'start' and (props.get('ActiveState') not in ('active', 'activating') or row['state'] == 'conflict')
            or action == 'stop' and row['state'] != 'stopped'):
        raise RuntimeError('The requested result could not be verified. Recheck status locally.')
    return row


def _private_socket_status(mapping: PrivateSocket, available: bool) -> tuple[dict, tuple[dict, dict] | None]:
    def row(*args):
        return dict(_row(PRIVATE_SOCKET_ID, *args), mode='managed')

    if not available:
        return row('unknown', 'Controls unavailable', 'Start/Stop requires a working user manager.'), None
    try:
        socket, worker = _local_unit(mapping.socket), _local_unit(mapping.worker)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return row('unknown', 'Unavailable', 'The private socket and worker are not available.'), None
    pair = socket, worker
    s, w = socket['ActiveState'], worker['ActiveState']
    reverse = worker['TriggeredBy'].split()
    # systemd may omit the reverse edge once both units are inactive. Require
    # exact forward metadata in all states and an affirmative reverse edge for Stop.
    if (socket.get('Triggers', '').split() != [mapping.worker]
            or (reverse != [mapping.socket] and not (s == w == 'inactive' and not reverse))):
        return row('conflict', 'Mapping unverified', 'The local socket and worker are not paired exclusively.'), pair
    if (socket['Job'] or worker['Job'] or s not in ('active', 'inactive', 'failed')
            or w not in ('active', 'inactive', 'failed')):
        return row('loading', 'Transitioning', 'The private socket or worker has not settled.'), pair
    if any(props['ActiveState'] == 'active' and not _has_invocation(props) for props in pair):
        return row('unknown', 'Unit unverified', 'The current socket or worker invocation is unavailable.'), pair
    if 'failed' in (s, w):
        return row('failed', 'Unit failed', 'Review the local socket and worker before starting.',
                   ['stop'] if 'active' in (s, w) else []), pair
    if s == 'inactive' and w == 'inactive':
        return row('stopped', 'Stopped', 'Socket and worker are inactive.', ['start']), pair
    if s == 'active' and socket['SubState'] == 'listening' and w == 'inactive':
        return row('ready', 'Ready on demand', 'Private socket listening; worker idle.', ['stop']), pair
    if w == 'active':
        return row('running', 'Worker active', 'The private worker is active. No network check was sent.', ['stop']), pair
    return row('unknown', 'Not ready', 'The private socket is not listening.'), pair


def private_socket_row(mapping: PrivateSocket, *, available: bool) -> tuple[dict, tuple[dict, dict] | None]:
    return _private_socket_status(mapping, available)


def control_private_socket(mapping: PrivateSocket, action: str, authorize) -> dict:
    row, pair = _private_socket_status(mapping, True)
    if action not in row['actions'] or pair is None:
        raise RuntimeError(row['detail'])
    current, current_pair = _private_socket_status(mapping, True)
    if action not in current['actions'] or current_pair != pair:
        raise RuntimeError('The local socket or worker changed. No action was taken.')
    units = (mapping.socket,) if action == 'start' else (mapping.socket, mapping.worker)
    authorize(current_pair)
    _local_action(action, *units)
    row, _ = _private_socket_status(mapping, True)
    if row['state'] not in (('ready', 'running') if action == 'start' else ('stopped',)):
        raise RuntimeError('The requested result could not be verified. Recheck status locally.')
    return row


def _higgs():
    # Never connect to this socket: even a health request activates the worker.
    try:
        sock, worker = _show(_SOCKET), _show(_WORKER)
    except RuntimeError as exc:
        return _row("higgs", "unknown", "Unknown", str(exc))
    if sock["LoadState"] != "loaded" or worker["LoadState"] != "loaded":
        return _row(
            "higgs",
            "unknown",
            "Unavailable",
            "Higgs socket or worker unit is not installed or not loadable.",
        )
    s, w = sock["ActiveState"], worker["ActiveState"]
    if "failed" in (s, w):
        return _row(
            "higgs",
            "failed",
            "Failed",
            f"Socket: {s}; worker: {w}.",
            ["stop"] if "active" in (s, w) else ["start"],
        )
    if s == "inactive" and w == "inactive":
        return _row(
            "higgs", "stopped", "Stopped", "Socket and worker are inactive.", ["start"]
        )
    if s == "active" and sock["SubState"] == "listening" and w == "inactive":
        return _row(
            "higgs",
            "ready",
            "Ready on demand",
            "Private socket listening; worker idle.",
            ["stop"],
        )
    if w == "active":
        return _row(
            "higgs",
            "running",
            "Worker active",
            f"Worker active; socket {s}. No synthesis probe.",
            ["stop"],
        )
    return _row(
        "higgs",
        "unknown",
        "Transitioning",
        f"Socket: {s}/{sock['SubState']}; worker: {w}.",
    )


@dataclass(frozen=True)
class Spec:
    id: str
    launcher: Path
    port: int
    pidfile: Path

    def worker_argv(self):
        base = self.launcher.resolve().parent
        if self.id == "parakeet":
            args = ["hermes_parakeet_server.py", "server", "--host", "127.0.0.1"]
        else:
            args = ["kokoro_server.py"]
        return [
            str(base / ".venv/bin/python"),
            str(base / args[0]),
            *args[1:],
            "--port",
            str(self.port),
        ]


def _spec(service_id):
    home = Path.home()
    if service_id == "kokoro":
        launcher = home / "Applications/kokoro-tts/kokoro-hermes"
        return Spec(service_id, launcher, legacy_integration_port('kokoro'), launcher.with_suffix(".pid"))
    launcher = Path(
        shutil.which("parakeet-hermes") or home / ".local/bin/parakeet-hermes"
    )
    port = legacy_integration_port('parakeet')
    pidfile = Path(
        os.environ.get("PARAKEET_PID_FILE", launcher.resolve().with_suffix(".pid"))
    )
    if not pidfile.is_absolute():
        raise ValueError("Parakeet PID file path must be absolute.")
    return Spec(service_id, launcher, port, pidfile)


@lru_cache(maxsize=16)
def _verbs(launcher, stamp, implementation_stamp):
    p = _command([str(launcher), "--help"], timeout=2)
    groups = re.findall(r"\{([a-z,]+)\}", p.stdout) if not p.returncode else []
    return set().union(*(set(g.split(",")) for g in groups))


def _pid_record(spec):
    try:
        fd = os.open(spec.pidfile, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or st.st_size > 32
            ):
                raise ValueError("Untrusted launcher PID file; no controls available.")
            value = f.read(33).strip()
    except FileNotFoundError:
        return None
    if len(value) > 16 or not value.isdigit() or int(value) <= 1:
        raise ValueError("Invalid launcher PID file; no controls available.")
    return int(value), st.st_mtime_ns


def _process_stat(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    except FileNotFoundError:
        return None
    if len(fields) < 20:
        raise ValueError("Cannot verify launcher process state.")
    # Zombies no longer serve requests or own sockets.
    return None if fields[0] == b"Z" else fields


def _worker_matches(spec, pid):
    proc = Path(f"/proc/{pid}")
    argv = spec.worker_argv()
    try:
        return (
            proc.stat().st_uid == os.getuid()
            and (proc / "exe").samefile(argv[0])
            and (proc / "cmdline").read_bytes().split(b"\0")
            == [*(os.fsencode(a) for a in argv), b""]
        )
    except OSError:
        return False


def _pid_state(spec, record):
    pid, written_ns = record
    fields = _process_stat(pid)
    if fields is None:
        return "dead"
    # The wrappers write the file after spawning. A task born later than that
    # record is not the recorded worker, even if its argv is identical.
    # btime is rounded down to seconds, so compare against the earliest start.
    with Path("/proc/stat").open() as proc:
        for line in proc:
            if line.startswith("btime "):
                boot_seconds = int(line.split()[1])
                start_ticks = int(fields[19])  # /proc/PID/stat field 22
                start_ns = boot_seconds * 10**9 + start_ticks * 10**9 // os.sysconf("SC_CLK_TCK")
                if written_ns < start_ns:
                    return "reused"
                return "worker" if _worker_matches(spec, pid) else "unverified"
    return "unverified"


def _speech(spec):
    def row(*args):
        return _row(spec.id, *args)

    try:
        argv = spec.worker_argv()
        if not spec.launcher.is_file() or not os.access(spec.launcher, os.X_OK):
            return row(
                "unknown", "Unavailable", "Launcher not installed or not executable."
            )
        verbs = _verbs(
            spec.launcher,
            spec.launcher.stat().st_mtime_ns,
            Path(argv[1]).stat().st_mtime_ns,
        )
        if "status" not in verbs:
            return row(
                "unknown", "Unknown", "Launcher status support could not be verified."
            )
        record = _pid_record(spec)
        pid_state = _pid_state(spec, record) if record else None
        pid = record[0] if record and pid_state == "worker" else None
        inodes = _listeners(spec.port)
        if pid_state == "unverified":
            return row(
                "conflict",
                "PID mismatch",
                "Launcher PID belongs to another or unverified process.",
            )
        if not inodes:
            if pid:
                return row(
                    "loading", "Starting", "Launcher worker exists; no listener yet."
                )
            if not _bindable(spec.port):
                return row(
                    "conflict", "Port unavailable", "Local endpoint cannot be bound."
                )
            return row(
                "stopped",
                "Stopped",
                "Stale launcher PID; Start will replace it."
                if pid_state == "reused"
                else "No launcher worker or listener.",
                ["start"] if "start" in verbs else [],
            )
        if not pid or not _owns_listeners(pid, inodes):
            return row(
                "conflict",
                "Unverified listener",
                f"Port {spec.port} is occupied; observe only.",
            )
        if not metadata.socket_activation_excluded(spec.port):
            return row("conflict", "Socket activation unverified", "No health check sent.")
        data = _json_get(spec.port, "/health")
        if spec.id == "parakeet":
            ok = (
                data.get("ok") is True
                and data.get("pid") == pid
                and isinstance(data.get("model_dir"), str)
            )
        else:
            ok = data.get("status") == "ok" and isinstance(
                data.get("voice_default"), str
            )
        if not ok:
            return row(
                "unknown",
                "Health unverified",
                "Worker owns the listener but did not report expected health.",
            )
        actions = (
            ["stop"]
            if "stop" in verbs
            and hasattr(os, "pidfd_open")
            and hasattr(signal, "pidfd_send_signal")
            else []
        )
        return row(
            "ready",
            "Ready",
            f"Verified launcher worker; healthy on 127.0.0.1:{spec.port}.",
            actions,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        return row("unknown", "Unknown", str(exc))


def _comfyui():
    def row(*args):
        return _row("comfyui", *args)

    try:
        unit = _show(_COMFY_UNIT)
        if unit["LoadState"] != "loaded":
            return row("unknown", "Unavailable", "ComfyUI user service is not installed or not loadable.")
        state = unit["ActiveState"]
        if state in ("inactive", "failed"):
            if _listeners(_COMFY_PORT) or not _bindable(_COMFY_PORT):
                return row("conflict", "Port unavailable", f"Local port {_COMFY_PORT} is occupied.")
            if state == "failed":
                return row("failed", "Failed", "Check the comfyui.service journal for details.", ["start"])
            return row("stopped", "Stopped", "ComfyUI user service is inactive.", ["start"])
        if state in ("active", "activating"):
            listeners = _listeners(_COMFY_PORT)
            pid = int(unit.get("MainPID", "0"))
            if listeners:
                if not _owns_listeners(pid, listeners):
                    return row("conflict", "Unverified listener", f"Port {_COMFY_PORT} is not owned by the ComfyUI service.")
                if not metadata.socket_activation_excluded(_COMFY_PORT):
                    return row("conflict", "Socket activation unverified", "No health check sent.")
                stats = _json_get(_COMFY_PORT, "/system_stats")
                if isinstance(stats.get("system"), dict) and isinstance(stats.get("devices"), list):
                    return dict(row("running", "Running", "ComfyUI is serving on localhost.", ["stop"]),
                                url=f"http://127.0.0.1:{_COMFY_PORT}/")
                return row("loading", "Starting", f"Waiting for ComfyUI on port {_COMFY_PORT}.", ["stop"])
            return row("loading", "Starting", f"Waiting for ComfyUI on port {_COMFY_PORT}.")
        return row("unknown", "Transitioning", f"ComfyUI user service: {state}.")
    except (RuntimeError, OSError, ValueError) as exc:
        return row("unknown", "Unknown", str(exc))


def _inspect(service_id):
    if service_id == "higgs":
        return _higgs()
    if service_id == "comfyui":
        return _comfyui()
    try:
        return _speech(_spec(service_id))
    except (ValueError, OSError) as exc:
        return _row(service_id, "unknown", "Unknown", str(exc))


def services(*, exclude=()) -> list[dict]:
    return [_inspect(i) for i in _NAMES if i not in exclude]


def control(service_id: str, action: str, *, state_dir: Path | None = None, port_reserved=None) -> dict:
    if service_id not in _NAMES or action not in ("start", "stop"):
        raise ValueError("Unknown service or action")

    def require_unreserved(port):
        if action == 'start' and port_reserved is not None and port_reserved(port):
            raise RuntimeError('This port is reserved for another local service.')

    if service_id == "higgs":
        return _higgs_control(action)
    if service_id == "comfyui":
        require_unreserved(_COMFY_PORT)
        row = _comfyui()
        if action not in row["actions"]:
            raise RuntimeError(row["detail"])
        p = _command(["systemctl", "--user", action, _COMFY_UNIT], timeout=100)
        if p.returncode:
            raise RuntimeError(p.stderr.strip() or "ComfyUI control failed")
        row = _comfyui()
        if row["state"] not in (("loading", "running") if action == "start" else ("stopped",)):
            raise RuntimeError(f"{action} could not be verified: {row['detail']}")
        return row
    # A wrapper may take minutes to load weights: serialize dashboard mutations,
    # not status probes. Never start a second worker while the first is loading.
    lockdir = state_dir if state_dir is not None else xdg("XDG_STATE_HOME", ".local/state")
    if not lockdir.is_absolute():
        raise ValueError("LMDash state directory must be absolute.")
    lockpath = lockdir / f"{service_id}.lock"
    require_outside_checkout(lockdir, lockpath)
    lockdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with private_lock_file(lockpath) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                "A speech control operation is already in progress."
            ) from exc
        spec = _spec(service_id)
        require_unreserved(spec.port)
        row = _speech(spec)
        if action not in row["actions"]:
            raise RuntimeError(row["detail"])
        if action == "start":
            _discard_stale_pidfile(spec)
            cmd = [str(spec.launcher), "start"]
            if service_id == "parakeet":
                cmd += [
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(spec.port),
                    "--wait",
                    "120",
                ]
            p = _command(cmd, timeout=150)
            if p.returncode:
                raise RuntimeError(
                    (p.stderr or p.stdout).strip()[-1500:] or "Launcher start failed"
                )
        else:
            _safe_stop(spec)
        row = _speech(spec)
        if row["state"] != ("ready" if action == "start" else "stopped"):
            raise RuntimeError(f"{action} could not be verified: {row['detail']}")
        return row


@contextmanager
def _take_pidfile(spec):
    # Inspect the exact file removed from circulation. On failure restore it
    # only if no external launcher has since claimed the name.
    with tempfile.TemporaryDirectory(
        dir=spec.pidfile.parent, prefix=".lmdash-pid-"
    ) as temp:
        captured = replace(spec, pidfile=Path(temp) / "pid")
        spec.pidfile.rename(captured.pidfile)
        try:
            yield captured
        except BaseException:
            try:
                os.link(captured.pidfile, spec.pidfile, follow_symlinks=False)
            except FileExistsError:
                pass
            raise


def _discard_stale_pidfile(spec):
    if _pid_record(spec) is None:
        return
    with _take_pidfile(spec) as captured:
        record = _pid_record(captured)
        if (
            record is None
            or _pid_state(captured, record) not in ("dead", "reused")
            or _pid_record(spec) is not None
            or _listeners(spec.port)
            or not _bindable(spec.port)
        ):
            raise RuntimeError("Launcher PID file or port changed; refusing start.")


def _safe_stop(spec):
    # Both installed stop verbs signal the unchecked integer in a PID file;
    # Parakeet can even send SIGKILL after a delay. Never call either verb.
    record = _pid_record(spec)
    if record is None:
        raise RuntimeError("Launcher PID changed.")
    pid = record[0]
    try:
        fd = os.pidfd_open(pid)
        try:
            # Pin the worker before capturing and verifying the PID record.
            with _take_pidfile(spec) as captured:
                if (
                    _pid_record(captured) != record
                    or "stop" not in _speech(captured)["actions"]
                ):
                    raise RuntimeError("Worker identity changed; refusing stop.")
                signal.pidfd_send_signal(fd, signal.SIGTERM)
                if not select.select([fd], [], [], 10)[0]:
                    raise RuntimeError("Worker did not exit after SIGTERM; not escalating.")
        finally:
            os.close(fd)
    except OSError as exc:
        raise RuntimeError(f"Could not safely stop worker: {exc}") from exc


def _higgs_control(action):
    row = _higgs()
    if action not in row["actions"]:
        raise RuntimeError(f"{row['name']}: {row['detail']}")
    units = [_SOCKET, _WORKER] if action == "stop" else [_SOCKET]
    p = _command(["systemctl", "--user", action, *units], timeout=15)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or "Higgs control failed")
    row = _higgs()
    if row["state"] not in (
        ("ready", "running") if action == "start" else ("stopped",)
    ):
        raise RuntimeError(f"{action} could not be verified: {row['detail']}")
    return row
