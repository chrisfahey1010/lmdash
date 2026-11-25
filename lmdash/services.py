"""Read-only probes by default. Controls are fixed operations, never input argv."""

from __future__ import annotations

import fcntl
import os
import re
import select
import shutil
import signal
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

from .locks import private_lock_file
from .runs import _bindable, _command, _json_get, _listeners, _owns_listeners, _show
from .settings import require_outside_checkout, xdg

_NAMES = {
    "higgs": ("Higgs TTS 3", "TTS"),
    "parakeet": ("Parakeet", "STT"),
    "kokoro": ("Kokoro", "TTS"),
    "comfyui": ("ComfyUI", "Image"),
}
_SOCKET = "higgs-tts3.socket"
_WORKER = "higgs-tts3.service"
_COMFY_UNIT = "comfyui.service"
_COMFY_PORT = 8188


def _row(service_id, state, label, detail, actions=()):
    name, kind = _NAMES[service_id]
    return {
        "id": service_id,
        "name": name,
        "kind": kind,
        "state": state,
        "label": label,
        "detail": detail,
        "actions": list(actions),
    }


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
        return Spec(service_id, launcher, 8766, launcher.with_suffix(".pid"))
    launcher = Path(
        shutil.which("parakeet-hermes") or home / ".local/bin/parakeet-hermes"
    )
    port = int(os.environ.get("PARAKEET_PORT", "8765"))
    if (
        not 1 <= port <= 65535
        or os.environ.get("PARAKEET_HOST", "127.0.0.1") != "127.0.0.1"
    ):
        raise ValueError("Parakeet adapter requires an IPv4 localhost endpoint.")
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
    if _worker_matches(spec, pid):
        return "worker"
    # The wrappers write the file after spawning. A mismatched task born later
    # than that record is a recycled PID, not a worker with unverified argv.
    # btime is rounded down to seconds, so compare against the earliest start.
    with Path("/proc/stat").open() as proc:
        for line in proc:
            if line.startswith("btime "):
                boot_seconds = int(line.split()[1])
                start_ticks = int(fields[19])  # /proc/PID/stat field 22
                start_ns = boot_seconds * 10**9 + start_ticks * 10**9 // os.sysconf("SC_CLK_TCK")
                if written_ns < start_ns:
                    return "reused"
                break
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
                    return row("conflict", "Unverified listener", f"Port {_COMFY_PORT} is not owned by the ComfyUI service.", ["stop"])
                stats = _json_get(_COMFY_PORT, "/system_stats")
                if isinstance(stats.get("system"), dict) and isinstance(stats.get("devices"), list):
                    return dict(row("running", "Running", "ComfyUI is serving on localhost.", ["stop"]),
                                url=f"http://127.0.0.1:{_COMFY_PORT}/")
            return row("loading", "Starting", f"Waiting for ComfyUI on port {_COMFY_PORT}.", ["stop"])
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


def services() -> list[dict]:
    return [_inspect(i) for i in _NAMES]


def control(service_id: str, action: str, *, state_dir: Path | None = None) -> dict:
    if service_id not in _NAMES or action not in ("start", "stop"):
        raise ValueError("Unknown service or action")
    if service_id == "higgs":
        return _higgs_control(action)
    if service_id == "comfyui":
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
