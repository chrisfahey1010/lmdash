"""Supervise one local server in a transient systemd user service."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from . import _listener_metadata
from ._listener_metadata import socket_activation_excluded
from .adapters import LLAMA_CPP
from .endpoints import LoopbackEndpoint, read_running_server_json, read_starter_completion
from .locks import private_lock_file, privatize_legacy_lock
from .maya import MAYA, MODEL_NAME as MAYA_MODEL, STANDALONE_PORT as MAYA_PORT, STANDALONE_UNITS
from .settings import locked_reservations, profile_directory, read_config_file
from .strata import STRATA
from .supervisor import Supervisor

# Match the packaged desktop unit: env -i runs only after the loader has
# processed the service environment. The unit must filter it before exec.
_STARTER_UNSET = (
    'LD_ASSUME_KERNEL LD_AUDIT LD_BIND_NOT LD_BIND_NOW LD_DEBUG LD_DEBUG_OUTPUT LD_DYNAMIC_WEAK LD_HWCAP_MASK '
    'LD_LIBRARY_PATH LD_ORIGIN_PATH LD_POINTER_GUARD LD_PREFER_MAP_32BIT_EXEC LD_PRELOAD LD_PROFILE LD_PROFILE_OUTPUT '
    'LD_SHOW_AUXV LD_TRACE_LOADED_OBJECTS LD_TRACE_PRELINKING LD_USE_LOAD_BIAS LD_VERBOSE LD_WARN GLIBC_TUNABLES '
    'GCONV_PATH LOCPATH NLSPATH MALLOC_TRACE'
)


@dataclass(frozen=True)
class RuntimePolicy:
    stop_seconds: int
    properties: tuple[str, ...] = ()
    health_service: str | None = None

    def ready(self, health):
        if self.health_service == MAYA:
            return _maya_health(health)
        return health.get("status") == "ok" and (
            self.health_service is None or (
                health.get("service") == self.health_service and health.get("loaded") is True
            )
        )


_POLICIES = {
    LLAMA_CPP: RuntimePolicy(8),
    STRATA: RuntimePolicy(45, ("MemoryMax=80%", "MemorySwapMax=0", "KillMode=mixed", "UMask=0077"), "strata"),
    MAYA: RuntimePolicy(20, ("MemoryMax=12G", "MemorySwapMax=0", "OOMPolicy=stop",
                             "NoNewPrivileges=yes", "UMask=0077"), MAYA),
}


def _maya_health(health):
    # Maya has no `service` field in /health. Its HTTP frontend can stay up with the model idle-unloaded.
    return (health.get("status") == "ok" and health.get("model") == MAYA_MODEL
            and "version" in health and (health["version"] is None or isinstance(health["version"], str))
            and type(health.get("max_context")) is int
            and health["max_context"] > 0 and type(health.get("images")) is bool
            and type(health.get("unloaded")) is bool)


def _identity(record):
    if "identity" in record:
        return record["identity"]
    argv = record["argv"]
    return argv[argv.index("--alias") + 1] if "--alias" in argv else None


class _SubmissionRejected(RuntimeError):
    """The start request was definitively not queued."""


def _command(argv, timeout: float = 5):
    submitting = argv[0] == 'systemd-run'
    env = None
    if submitting:
        if argv == ['systemd-run', '--help']:
            env = {'PATH': os.defpath, 'LC_ALL': 'C'}
        else:
            try:
                env = _listener_metadata.user_manager_environment()
            except OSError as exc:
                raise _SubmissionRejected('systemd-run: local user manager is unavailable') from exc
    try:
        if argv[:2] == ['systemctl', '--user']:
            return _listener_metadata.user_systemctl(argv[2:], timeout=timeout)
        return subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = (_SubmissionRejected if submitting and isinstance(exc, OSError)
                 and exc.errno in {errno.ENOENT, errno.ENOTDIR, errno.ENOEXEC, errno.EACCES} else RuntimeError)
        raise error(f"{argv[0]}: {exc}") from exc


def _show(unit):
    keys = "Id,Description,LoadState,ActiveState,SubState,Result,ExecMainStatus,MainPID,Transient,Job,InvocationID"
    p = _command(["systemctl", "--user", "show", "--all", "-p", keys, unit], timeout=2)
    props = dict(x.split("=", 1) for x in p.stdout.splitlines() if "=" in x)
    if props.get("Id") != unit or not {'Job', 'LoadState', 'ActiveState'} <= props.keys() or (
        p.returncode and props.get("LoadState") != "not-found"
    ):
        raise RuntimeError(p.stderr.strip() or f"Cannot inspect {unit}")
    return props


def _json_get(port, path):
    return read_running_server_json(LoopbackEndpoint(port), path=path)


def _ids(port):
    data = _json_get(port, "/v1/models").get("data")
    return (
        [
            x["id"]
            for x in data
            if isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"]
        ]
        if isinstance(data, list)
        else []
    )


def _listeners(port):
    """Inodes of listeners that may receive our IPv4 localhost connection."""
    inodes = set()
    for table in ("tcp", "tcp6"):
        try:
            rows = Path("/proc/net", table).read_text().splitlines()[1:]
        except FileNotFoundError:
            if table == "tcp6":
                continue
            raise RuntimeError("Cannot inspect local TCP listeners")
        except OSError as exc:
            raise RuntimeError(f"Cannot inspect local TCP listeners: {exc}") from exc
        for row in rows:
            fields = row.split()
            address, hex_port = fields[1].split(":")
            if (
                fields[3] == "0A"
                and int(hex_port, 16) == port
                and address
                in {
                    "00000000",
                    "0100007F",
                    "0" * 32,
                    "0000000000000000FFFF00000100007F",
                }
            ):
                inodes.add(fields[9])
    return inodes


def _owns_listeners(pid, inodes):
    if not inodes or pid <= 0:
        return False
    try:
        remaining = {f"socket:[{i}]" for i in inodes}
        for fd in Path(f"/proc/{pid}/fd").iterdir():
            try:
                remaining.discard(os.readlink(fd))
            except FileNotFoundError:
                continue
        return not remaining
    except OSError:
        return False


def _bindable(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _unmanaged(port, *, legacy_probe):
    view = {
        "state": "idle",
        "name": None,
        "managed": False,
        "run_id": None,
        "port": port,
        "detail": "No managed run.",
    }
    if not _listeners(port) and _bindable(port):
        return view
    conflict = {**view, "state": "conflict", "detail": f"Local port {port} is occupied; identity unverified."}
    if not legacy_probe or not socket_activation_excluded(port):
        return conflict
    health = _json_get(port, "/health")
    if health.get("status") == "ok" and health.get("service") == STRATA:
        name = health.get("model")
        return {**view, "state": "external", "engine": STRATA,
                "name": name if isinstance(name, str) else None,
                "detail": "External Strata endpoint; observe only."}
    names = _ids(port) if health.get("status") == "ok" and socket_activation_excluded(port) else []
    if _maya_health(health) and MAYA_MODEL in names:
        return {**view, "state": "external", "engine": MAYA, "name": MAYA_MODEL,
                "detail": "External Maya endpoint; observe only."}
    if names:
        view.update(
            state="external",
            name=names[0],
            detail="External model endpoint; observe only.",
        )
    else:
        return conflict
    return view


def _validate(argv, name, port, engine):
    if (
        type(port) is not int
        or not 1 <= port <= 65535
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise ValueError("Expected a model name and a valid TCP port")
    if (
        not isinstance(argv, list)
        or not argv
        or any(not isinstance(a, str) or "\x00" in a for a in argv)
    ):
        raise ValueError("Invalid server arguments")
    exe = Path(argv[0])
    if not exe.is_absolute() or not exe.is_file() or not os.access(exe, os.X_OK):
        raise ValueError(f"Server executable not found or not executable: {exe}")
    model_flags = ("-m", "--model", "--mmproj", "-md") if engine == LLAMA_CPP else ()
    for index, flag in enumerate(argv[1:], 2):
        if flag not in (*model_flags, "--port", "--host", "--alias"):
            continue
        if index >= len(argv):
            raise ValueError(f"Missing argument for {flag}")
        value = argv[index]
        if flag in model_flags and (
            not Path(value).is_absolute()
            or not Path(value).is_file()
            or not os.access(value, os.R_OK)
        ):
            raise ValueError(f"{flag}: file missing or unreadable: {value}")
        if (flag == "--port" and value != str(port)) or (
            flag == "--host" and value != "127.0.0.1"
        ):
            raise ValueError(f"{flag} does not match the local endpoint")


def _previous(record):
    """Legacy records with only argv are not recoverable."""
    previous = record.get("previous")
    if (
        isinstance(previous, dict)
        and isinstance(previous.get("configuration"), dict)
        and isinstance(previous.get("name"), str)
        and type(previous.get("port")) is int
    ):
        return previous
    return None


def _run_unit(state: Path, record):
    # Isolate independent dashboards and temporary test profiles.
    profile = hashlib.sha256(os.fsencode(state)).hexdigest()[:12]
    return f'lmdash-{profile}-{record["id"]}.service'


def _describe_owned_unit(unit, record):
    props = _show(unit)
    if props['LoadState'] == 'not-found':
        if props['ActiveState'] != 'inactive' or props.get('MainPID', '0') != '0':
            raise RuntimeError('Inconsistent unit metadata; cannot verify ownership')
    elif (
        props['LoadState'] != 'loaded' or props.get('Transient') != 'yes'
        or props.get('Description') != 'LMDash ' + record['owner']
    ):
        raise RuntimeError('Unit ownership mismatch; refusing control')
    return props


def _inactive_without_job(props):
    # A nonexistent unit may omit its service-specific MainPID property.
    missing = props.get('LoadState') == 'not-found'
    return (props.get('ActiveState') == 'inactive' and props.get('Job') == ''
            and (missing or props.get('LoadState') == 'loaded')
            and props.get('MainPID', '0' if missing else None) == '0')


def _submission_rejected(result):
    # A generic nonzero result can mean the request was sent but its reply or
    # start-job result was lost. Recognize pre-dispatch local connect failures
    # and explicit StartTransientUnit errors, never a lost reply or timeout.
    prefix = 'Failed to start transient service unit: '
    diagnostic = result.stderr.strip()
    if result.returncode != 1:
        return False
    if _listener_metadata.local_manager_connect_failed(diagnostic):
        return True
    if not diagnostic.startswith(prefix):
        return False
    detail = diagnostic.removeprefix(prefix)
    return detail in {'Access denied', 'Interactive authentication required.'} or re.fullmatch(
        r'Cannot set property [A-Za-z0-9]+, or unknown property\.'
        r'(?:\nHint: --expand-environment=no is not supported by old systemd)?', detail,
    ) is not None


def run_port_claimed(state: Path, port: int) -> bool:
    record = Runs._read_record(state / 'run.json')
    if record is None or record['port'] != port:
        return False
    if record.get('submission_pending'):
        return True
    if record.get('port_released') is True:
        return False
    if record.get('failure'):
        return True
    # Status remains read-only. Recheck the exact unit under the caller's
    # reservation lock instead of depending on a poll to retire the claim.
    try:
        return not _inactive_without_job(_describe_owned_unit(_run_unit(state.resolve(), record), record))
    except (OSError, RuntimeError):
        return True


class Runs:
    def __init__(
        self, state_dir: Path, default_port: int = 8080, *, observed_ports=(),
        legacy_observation=True, supervisor=Supervisor(), reservation_check=None, legacy_probe_allowed=None,
        shutdown_guard=None,
    ):
        self.state_dir = Path(state_dir).resolve()
        if type(default_port) is not int or not 1 <= default_port <= 65535:
            raise ValueError("Invalid default port")
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._state_identity = self.state_dir.stat()
        self.default_port = default_port
        self.legacy_observation = legacy_observation
        self.supervisor = supervisor
        self._reserved = reservation_check
        self._legacy_probe_allowed = legacy_probe_allowed
        self._shutdown_guard = shutdown_guard
        self._shutting_down = False
        self.observed_ports = tuple(dict.fromkeys((default_port, *observed_ports)))
        self._file = self.state_dir / "run.json"

    @contextmanager
    def _lock(self, *, mutate: bool = False):
        with private_lock_file(self.state_dir / "run.lock", allow_legacy=self.legacy_observation) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if mutate and self.legacy_observation:
                privatize_legacy_lock(lock)
            yield

    def _reservation(self):
        return locked_reservations(self.state_dir) if self._reserved is not None else nullcontext()

    def _require_unreserved(self, port: int):
        if self._reserved is not None and self._reserved(port):
            raise ValueError('Inference port is reserved for an optional integration or observation.')

    def _read(self):
        return self._read_record(self._file)

    @staticmethod
    def _read_record(path: Path, *, directory: int | None = None):
        try:
            if directory is None:
                raw = path.read_text()
            else:
                snapshot = read_config_file(path.name, directory=directory, private=True)
                if snapshot is None:
                    return None
                raw = snapshot.raw
            record = json.loads(raw)
            if not isinstance(record, dict) or not all(
                re.fullmatch("[a-f0-9]{32}", record.get(k, "")) for k in ("id", "owner")
            ):
                raise ValueError("invalid run ownership identifiers")
            # Do not re-check executable or model availability here: an already
            # running process remains ours even if files were moved afterwards.
            if (
                type(record.get("port")) is not int
                or not 1 <= record["port"] <= 65535
                or not isinstance(record.get("name"), str)
                or not isinstance(record.get("argv"), list)
                or not record["argv"]
                or not all(isinstance(a, str) for a in record["argv"])
                or record["argv"][-1] == "--alias"
                or record.get("engine", LLAMA_CPP) not in _POLICIES
                or (record.get("identity") is not None and not isinstance(record["identity"], str))
            ):
                raise ValueError("invalid run metadata")
            return record
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError) as exc:
            raise RuntimeError(f"Cannot read run ownership: {exc}") from exc

    def _write(self, record):
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.state_dir, delete=False
        ) as f:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self._file)
        fd = os.open(self.state_dir, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def port_claimed(self, port: int) -> bool:
        """Leave an unsettled recorded run's port to Runs, including during submission."""
        return run_port_claimed(self.state_dir, port)

    def _unit(self, r):
        return _run_unit(self.state_dir, r)

    def _describe(self, r):
        return _describe_owned_unit(self._unit(r), r)

    def _observe(self, last_port=None):
        ports = dict.fromkeys((last_port, *self.observed_ports)) if last_port else self.observed_ports
        idle = None
        for port in ports:
            view = self._observe_port(port)
            if view["state"] != "idle":
                return view
            if port == self.default_port:
                idle = view
        assert idle is not None  # observed_ports always contains default_port
        return idle

    def _observe_port(self, port: int):
        probe = False
        if self.legacy_observation:
            probe = (self._legacy_probe_allowed(port) if self._legacy_probe_allowed is not None
                     else self._reserved is None or not self._reserved(port))
        return _unmanaged(port, legacy_probe=probe)

    def _status(self, r):
        if not r:
            return self._observe()
        props = self._describe(r)
        if _inactive_without_job(props) and not r.get('failure') and not r.get('submission_pending'):
            return self._observe(r["port"])
        engine = r.get("engine", LLAMA_CPP)
        view: dict = {
            "name": r["name"],
            "managed": True,
            "run_id": r["id"],
            "port": r["port"],
            "engine": engine,
        }
        if isinstance(configuration := r.get("configuration"), dict):
            view["configuration"] = configuration
            if configuration.get('starter') is True and engine == LLAMA_CPP:
                view['starter'] = True
                invocation = props.get('InvocationID', '')
                if invocation != '0' * 32 and re.fullmatch(r'[0-9a-f]{32}', invocation):
                    view['starter_invocation'] = invocation
        if props["ActiveState"] == "failed":
            detail = f"{props['Result']} (status {props['ExecMainStatus']})"
            if self.legacy_observation and not r.get("failure"):
                r["failure"] = detail
                self._write(r)
            view.update(state="failed", detail=r.get("failure") or detail)
        elif props["ActiveState"] == "inactive":
            if failure := r.get('failure'):
                view.update(state="failed", detail=failure)
            else:
                view.update(state="loading", detail="Waiting for the user manager to confirm submission.")
        else:
            view.update(
                state="loading", detail="Waiting for model health and identity."
            )
            inodes = _listeners(r["port"])
            pid = int(props.get("MainPID", "0"))
            if inodes and self._reserved is not None and self._reserved(r['port']):
                view.update(state="conflict", detail="Listener port is reserved; no health check sent.")
            elif inodes and not socket_activation_excluded(r["port"]):
                view.update(state="conflict", detail="Listener may be socket-activated; no health check sent.")
            elif inodes and not _owns_listeners(pid, inodes):
                view.update(
                    state="conflict",
                    detail="Listener is not owned by the managed server.",
                )
            elif inodes and _POLICIES[engine].ready(health := _json_get(r["port"], "/health")):
                names = (_ids(r["port"]) if socket_activation_excluded(r["port"])
                         and inodes == _listeners(r["port"]) and _owns_listeners(pid, inodes) else [])
                identity = _identity(r)
                if names and (identity is None or identity in names):
                    if inodes == _listeners(r["port"]) and _owns_listeners(pid, inodes):
                        detail = ("API ready; Maya reloads the idle model on request."
                                  if engine == MAYA and health["unloaded"] else "Model ready.")
                        view.update(state="ready", detail=detail)
                elif names:
                    view.update(
                        state="conflict",
                        detail="Server reports a different model ID.",
                    )
        if view["state"] == "failed" and (previous := _previous(r)):
            view["previous"] = {"name": previous["name"], "port": previous["port"],
                                "engine": previous.get("engine", LLAMA_CPP)}
        return view

    def status(self) -> dict:
        try:
            with self._reservation():
                if not self.supervisor.available:
                    return self._observe()
                # The ownership file is atomically replaced. Fresh profiles
                # read a complete snapshot without creating lock files.
                with self._lock() if self.legacy_observation else nullcontext():
                    return self._status(self._read())
        except (OSError, RuntimeError) as exc:
            return {
                "state": "unknown",
                "managed": False,
                "name": None,
                "run_id": None,
                "port": self.default_port,
                "detail": str(exc),
            }

    def require_stopped_for_asset_recovery(self) -> None:
        # Advanced launches can use the same assets, too. Fail closed on any
        # managed run or unsettled claim; no HTTP or service control here.
        try:
            with locked_reservations(self.state_dir) as directory:
                if not os.path.samestat(self._state_identity, os.fstat(directory)):
                    raise RuntimeError('The running dashboard state directory changed.')
                record = self._read_record(self._file, directory=directory)
                if record is not None and (record.get('submission_pending')
                        or (record.get('failure') and record.get('port_released') is not True)
                        or not _inactive_without_job(self._describe(record))):
                    raise RuntimeError('An owned model or unsettled claim remains.')
        except (OSError, RuntimeError) as exc:
            raise RuntimeError('Stop any managed model in LMDash and check again before moving starter files.') from exc

    def begin_shutdown(self) -> None:
        if self._shutdown_guard is not None:
            self._shutdown_guard(self._close_launch_gate)
        else:
            self._close_launch_gate()

    def _close_launch_gate(self) -> None:
        """Close the launch gate only if no recorded managed claim remains."""
        # Keep this check and the gate publication under the same ordered
        # locks used for Start, Switch, and Restore. In-flight and ambiguous
        # submissions must be settled with the original run controls.
        try:
            with locked_reservations(self.state_dir) as directory, self._lock():
                if not os.path.samestat(self._state_identity, os.fstat(directory)):
                    raise RuntimeError('The running dashboard state directory changed.')
                record = self._read_record(self._file, directory=directory)
                if record is not None:
                    if record.get('submission_pending') or not _inactive_without_job(self._describe(record)):
                        raise RuntimeError('An owned model or unsettled claim remains.')
                    if record.get('failure') and record.get('port_released') is not True:
                        raise RuntimeError('An unsettled model claim remains.')
                if not os.path.samestat(self._state_identity, self.state_dir.stat()):
                    raise RuntimeError('The running dashboard state directory changed.')
                self._shutting_down = True
        except (OSError, RuntimeError) as exc:
            raise RuntimeError('Cannot quit while a managed model or unverified model claim remains. Stop the owned model in the dashboard and retry.') from exc

    def _require_launch_gate(self):
        if self._shutting_down:
            raise RuntimeError('LMDash is quitting; reopen it before starting a managed model.')

    def launch(
        self,
        argv: list[str],
        name: str,
        port: int,
        expected_run_id: str | None = None,
        *,
        configuration: dict | None = None,
        engine: str = LLAMA_CPP,
        identity: str | None = None,
        cwd: Path | None = None,
        before_claim=None,
    ) -> dict:
        self.supervisor.require(launch=True)
        with self._reservation(), self._lock(mutate=True):
            self._require_launch_gate()
            self._require_unreserved(port)
            old = self._read()
            current = self._status(old)
            if expected_run_id is not None and current["run_id"] != expected_run_id:
                raise RuntimeError("Confirmed run changed; refresh before switching.")
            if (
                current["managed"]
                and current["state"] != "failed"
                and not expected_run_id
            ):
                raise RuntimeError(
                    f"Confirm switching away from {current['name']} first."
                )
            return self._launch_locked(argv, name, port, old, current, configuration, engine, identity, cwd,
                                       **({'before_claim': before_claim} if before_claim else {}))

    def restore(self, expected_run_id: str, build) -> dict:
        """Rebuild validated argv from the saved model and options, under the run lock."""
        self.supervisor.require(launch=True)
        with self._reservation(), self._lock(mutate=True):
            self._require_launch_gate()
            old = self._read()
            current = self._status(old)
            if (
                not old
                or not current["managed"]
                or current["state"] != "failed"
                or current["run_id"] != expected_run_id
            ):
                raise RuntimeError(
                    "The failed run changed; review the runtime before restoring."
                )
            previous = _previous(old)
            if not previous:
                raise RuntimeError("No previous launch configuration is available.")
            configuration = previous["configuration"]
            spec = build(configuration, previous["port"])
            if (spec.model_name, spec.port, spec.engine) != (previous["name"], previous["port"], previous.get("engine", LLAMA_CPP)):
                raise RuntimeError("Previous launch metadata does not match its configuration.")
            before_claim = getattr(spec, 'before_claim', None)
            return self._launch_locked(spec.argv, spec.model_name, spec.port, old, current,
                                       configuration, spec.engine, spec.model_name, spec.cwd,
                                       **({'before_claim': before_claim} if before_claim else {}))

    def _launch_locked(self, argv, name, port, old, current, configuration, engine, identity, cwd, *, before_claim=None):
        self._require_unreserved(port)
        _validate(argv, name, port, engine)
        if engine not in _POLICIES or (engine != LLAMA_CPP and not identity):
            raise ValueError("Invalid inference engine or missing expected model ID.")
        if (engine == MAYA and cwd is None) or (cwd is not None and (not cwd.is_absolute() or not cwd.is_dir())):
            raise ValueError("Missing valid engine working directory.")
        policy = _POLICIES[engine]
        starter = engine == LLAMA_CPP and configuration is not None and configuration.get('starter') is True
        r: dict = {
            "id": uuid.uuid4().hex,
            "owner": uuid.uuid4().hex,
            "name": name,
            "port": port,
            "argv": argv,
            "engine": engine,
        }
        if identity is not None:
            r["identity"] = identity
        if configuration is not None:
            r["configuration"] = configuration
        if self._describe(r)["LoadState"] != "not-found":
            raise RuntimeError("Generated unit already exists; refusing launch")
        if "--expand-environment=" not in _command(["systemd-run", "--help"]).stdout:
            raise RuntimeError(
                "systemd-run cannot guarantee literal argv (--expand-environment=no required)"
            )
        inodes = _listeners(port)
        if (inodes or not _bindable(port)) and not (
            old
            and current["managed"]
            and old["port"] == port
            and _owns_listeners(int(self._describe(old)["MainPID"]), inodes)
        ):
            raise RuntimeError(f"Local port {port} is occupied; refusing launch.")
        if engine == MAYA:
            standalone = (not current["managed"] and current.get("engine") == MAYA) or any(
                _show(unit)["ActiveState"] not in {"inactive", "failed"} for unit in STANDALONE_UNITS
            )
            if standalone:
                raise RuntimeError("Standalone Maya is running; stop it outside LMDash before launching managed Maya.")
            # An unverified listener may already be using the Maya GPU runtime.
            # Do not use the passive status probe to decide whether launching is safe.
            standalone_inodes = _listeners(MAYA_PORT)
            if (standalone_inodes or not _bindable(MAYA_PORT)) and not (
                standalone_inodes and old and current["managed"] and old["port"] == MAYA_PORT
                and _owns_listeners(int(self._describe(old)["MainPID"]), standalone_inodes)
            ):
                raise RuntimeError("The standalone Maya port is occupied; refusing launch without a verified identity.")
        if before_claim:
            before_claim()
        if old and current["managed"]:
            if current["state"] == "failed":
                if previous := _previous(old):
                    r["previous"] = previous
            elif isinstance(old.get("configuration"), dict):
                r["previous"] = {**{key: old[key] for key in ("configuration", "name", "port")},
                                 "engine": old.get("engine", LLAMA_CPP)}
            self._stop_owned(old)
            if before_claim:
                before_claim()
        r['submission_pending'] = True
        self._write(r)  # Write ownership before submission, not after process startup.
        if _listeners(port) or not _bindable(port):
            r["failure"] = f"Local port {port} became occupied; refusing launch."
            r.pop('submission_pending', None)
            r['port_released'] = True  # No submission was attempted.
            self._write(r)
            raise RuntimeError(r["failure"])
        cmd = [
            "systemd-run",
            "--user",
            "--no-ask-password",
            "--quiet",
            "--unit=" + self._unit(r),
            "--description=LMDash " + r["owner"],
            "--service-type=exec",
            "--expand-environment=no",
            f"--property=TimeoutStopSec={policy.stop_seconds}s",
            *(f"--property={prop}" for prop in policy.properties),
            *([f'--property=UnsetEnvironment={_STARTER_UNSET}'] if starter else []),
            *([f"--working-directory={cwd}"] if cwd is not None else []),
            "--",
            # exec the exact reviewed engine argv, without inherited LLAMA_ARG_*
            # or GGML backend settings from the user's service manager.
            *(['/usr/bin/env', '-i', 'LC_ALL=C', 'PATH=/usr/bin:/bin'] if starter else []),
            *argv,
        ]
        try:
            p = _command(cmd, timeout=15)
            if p.returncode:
                error = _SubmissionRejected if _submission_rejected(p) else RuntimeError
                raise error(p.stderr.strip() or "Transient unit submission failed")
        except RuntimeError as exc:
            if isinstance(exc, _SubmissionRejected):
                r.pop('submission_pending', None)
                try:
                    props = self._describe(r)
                    if props.get('LoadState') == 'not-found' and _inactive_without_job(props):
                        r['port_released'] = True
                except (OSError, RuntimeError):
                    pass  # Keep the claim until an exact Stop can verify settlement.
            r["failure"] = str(exc)[:2000]
            self._write(r)
            raise
        r.pop('submission_pending', None)
        self._write(r)
        return self._status(r)

    def _stop_owned(self, r):
        props = self._describe(r)
        load = props.get('LoadState')
        if (props.get('Job') != '' or load not in {'loaded', 'not-found'}
                or (load == 'not-found' and (r.get('submission_pending') or not _inactive_without_job(props)))):
            raise RuntimeError('Run submission or another job is unconfirmed; refusing to release its port.')
        if props["ActiveState"] != "inactive":
            verb = "reset-failed" if props["ActiveState"] == "failed" else "stop"
            policy = _POLICIES[r.get("engine", LLAMA_CPP)]
            p = _command(["systemctl", "--user", verb, self._unit(r)], timeout=policy.stop_seconds + 7)
            if p.returncode:
                raise RuntimeError(p.stderr.strip() or "Stop failed")
            props = self._describe(r)
        if not _inactive_without_job(props):
            raise RuntimeError("Unit has not stopped; refusing to replace it")
        r.pop("failure", None)
        r.pop('submission_pending', None)
        r['port_released'] = True
        self._write(r)

    def test_starter(self, expected_run_id: str, expected_invocation_id: str, authorize) -> str:
        self.supervisor.require()
        with self._reservation(), self._lock():
            with profile_directory(self.state_dir) as directory:
                record = self._read_record(self._file, directory=directory)
            if (not record or record['id'] != expected_run_id or record.get('engine') != LLAMA_CPP
                    or record.get('failure') or record.get('submission_pending') or record.get('port_released')
                    or not isinstance(record.get('configuration'), dict)
                    or record['configuration'].get('starter') is not True):
                raise RuntimeError('The selected CPU starter run changed or is not owned by LMDash.')
            port = record['port']
            self._require_unreserved(port)
            props = self._describe(record)
            if (props['LoadState'] != 'loaded' or props['ActiveState'] != 'active' or props.get('Job') != ''
                    or not re.fullmatch(r'[0-9a-f]{32}', props.get('InvocationID', ''))
                    or props['InvocationID'] == '0' * 32):
                raise RuntimeError('The starter run is not active or its ownership is unconfirmed.')
            if props['InvocationID'] != expected_invocation_id:
                raise RuntimeError('The selected CPU starter invocation changed. Test the current run again.')
            alias = authorize(record)  # Exact recipe, catalog entry and verified on-disk assets.
            pid = int(props.get('MainPID', '0'))
            expected = b'\x00'.join(map(os.fsencode, record['argv'])) + b'\x00'

            def owned_sockets():
                try:
                    if pid <= 0 or not os.path.samefile(f'/proc/{pid}/exe', record['argv'][0]):
                        return frozenset()
                    with Path(f'/proc/{pid}/cmdline').open('rb') as proc:
                        if proc.read(len(expected) + 1) != expected:
                            return frozenset()
                    sockets = _listener_metadata.listener_inodes(port, monotonic() + 0.5, exact_loopback=True)
                    return sockets if _owns_listeners(pid, sockets) else frozenset()
                except (OSError, ValueError):
                    return frozenset()

            if not socket_activation_excluded(port) or not (sockets := owned_sockets()):
                raise RuntimeError('The starter does not own this loopback listener. No test was sent.')

            def same_owner() -> bool:
                current = self._describe(record)
                return (all(current.get(key) == props.get(key) for key in ('InvocationID', 'MainPID', 'LoadState', 'ActiveState', 'Job'))
                        and owned_sockets() == sockets)

            def before_send() -> None:
                # A concurrent handoff may accept TCP, but recheck before writing HTTP.
                if not socket_activation_excluded(port) or not same_owner():
                    raise RuntimeError('The starter listener changed. No test was sent.')

            response = read_starter_completion(LoopbackEndpoint(port), alias, before_send=before_send)
            if not same_owner():
                raise RuntimeError('The starter restarted or stopped during the test. Test the current run again.')
            return response

    def stop(self, expected_run_id: str) -> dict:
        self.supervisor.require()
        with self._reservation(), self._lock(mutate=True):
            r = self._read()
            if (not r or expected_run_id != r['id'] or (r.get('port_released') is True
                    and not r.get('failure') and not r.get('submission_pending'))):
                raise RuntimeError("Run changed or is not owned")
            self._stop_owned(r)
            return self._status(r)

    def logs(self) -> list[str]:
        if not self.supervisor.available:
            return []
        with self._lock() if self.legacy_observation else nullcontext():
            r = self._read()
            if not r:
                return []
            p = _command(
                [
                    "journalctl",
                    "--user",
                    "--no-pager",
                    "-n",
                    "100",
                    "-u",
                    self._unit(r),
                    "-o",
                    "json",
                    "--output-fields=MESSAGE",
                ]
            )
            lines = []
            for line in p.stdout.splitlines():
                try:
                    msg = json.loads(line)["MESSAGE"]
                    lines.append(
                        msg[:4096]
                        if isinstance(msg, str)
                        else "[binary or oversized log entry]"
                    )
                except (ValueError, KeyError):
                    continue
            if r.get("failure"):
                lines.append(r["failure"])
            return lines[-100:]
