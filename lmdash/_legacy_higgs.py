"""Workstation compatibility for source checkouts only; not in release bundles."""

SERVICE_ID = "higgs"
_SOCKET = "higgs-tts3.socket"
_WORKER = "higgs-tts3.service"


def _row(state, label, detail, actions=()):
    return {
        "id": SERVICE_ID,
        "name": "Higgs TTS 3",
        "kind": "TTS",
        "state": state,
        "label": label,
        "detail": detail,
        "actions": list(actions),
    }


def status(show):
    # Never connect to this socket: even a health request activates the worker.
    try:
        sock, worker = show(_SOCKET), show(_WORKER)
    except RuntimeError as exc:
        return _row("unknown", "Unknown", str(exc))
    if sock["LoadState"] != "loaded" or worker["LoadState"] != "loaded":
        return _row("unknown", "Unavailable", "Higgs socket or worker unit is not installed or not loadable.")
    s, w = sock["ActiveState"], worker["ActiveState"]
    if "failed" in (s, w):
        return _row("failed", "Failed", f"Socket: {s}; worker: {w}.", ["stop"] if "active" in (s, w) else ["start"])
    if s == "inactive" and w == "inactive":
        return _row("stopped", "Stopped", "Socket and worker are inactive.", ["start"])
    if s == "active" and sock["SubState"] == "listening" and w == "inactive":
        return _row("ready", "Ready on demand", "Private socket listening; worker idle.", ["stop"])
    if w == "active":
        return _row("running", "Worker active", f"Worker active; socket {s}. No synthesis probe.", ["stop"])
    return _row("unknown", "Transitioning", f"Socket: {s}/{sock['SubState']}; worker: {w}.")


def control(action, *, show, command):
    row = status(show)
    if action not in row["actions"]:
        raise RuntimeError(f"{row['name']}: {row['detail']}")
    units = [_SOCKET, _WORKER] if action == "stop" else [_SOCKET]
    p = command(["systemctl", "--user", action, *units], timeout=15)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or "Higgs control failed")
    row = status(show)
    if row["state"] not in (
        ("ready", "running") if action == "start" else ("stopped",)
    ):
        raise RuntimeError(f"{action} could not be verified: {row['detail']}")
    return row