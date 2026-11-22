import os
import socket
import sys
from subprocess import CompletedProcess

import pytest


def test_higgs_on_demand_without_activating_worker(monkeypatch):
    from lmdash import services as speech

    active = {
        "higgs-tts3.service": ("inactive", "dead"),
        "higgs-tts3.socket": ("active", "listening"),
    }

    def inspect(unit):
        state, sub = active[unit]
        return {
            "Id": unit,
            "LoadState": "loaded",
            "ActiveState": state,
            "SubState": sub,
        }

    monkeypatch.setattr(speech, "_show", inspect)
    changes = []

    def systemctl(argv, timeout=5):
        assert argv == [
            "systemctl",
            "--user",
            "stop",
            "higgs-tts3.socket",
            "higgs-tts3.service",
        ] or argv == ["systemctl", "--user", "start", "higgs-tts3.socket"]
        changes.append(argv[2])
        for unit in argv[3:]:
            active[unit] = (
                ("inactive", "dead") if argv[2] == "stop" else ("active", "listening")
            )
        return CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(speech, "_command", systemctl)
    assert speech._higgs()["label"] == "Ready on demand"
    assert not changes
    assert speech.control("higgs", "stop")["state"] == "stopped"
    assert speech.control("higgs", "start")["label"] == "Ready on demand"
    assert changes == ["stop", "start"]
    active["higgs-tts3.service"] = ("active", "running")
    assert speech._higgs()["label"] == "Worker active"


def test_comfyui_controls_only_its_user_unit_and_links_when_serving(monkeypatch):
    from lmdash import services as integrations

    unit = "comfyui.service"
    props = {"LoadState": "not-found", "ActiveState": "inactive", "MainPID": "0"}
    listeners = set()
    commands = []

    def show(name):
        assert name == unit
        return props

    def systemctl(argv, timeout):
        verb = argv[2]
        assert argv == ["systemctl", "--user", verb, unit]
        commands.append(verb)
        props.update(ActiveState="active" if verb == "start" else "inactive",
                     MainPID="123" if verb == "start" else "0")
        if verb == "stop":
            listeners.clear()
        return CompletedProcess(argv, 0, "", "")

    def health(port, path):
        assert (port, path) == (8188, "/system_stats")
        return {"system": {}, "devices": []}

    monkeypatch.setattr(integrations, "_show", show)
    monkeypatch.setattr(integrations, "_command", systemctl)
    monkeypatch.setattr(integrations, "_listeners", lambda port: listeners.copy())
    monkeypatch.setattr(integrations, "_bindable", lambda port: not listeners)
    monkeypatch.setattr(integrations, "_owns_listeners", lambda pid, sockets: pid == 123 and sockets == {"ours"})
    monkeypatch.setattr(integrations, "_json_get", health)
    monkeypatch.setattr(integrations, "_higgs", lambda: {"id": "higgs"})
    monkeypatch.setattr(integrations, "_speech", lambda spec: {"id": spec.id})

    def row():
        rows = integrations.services()
        assert [r["id"] for r in rows] == ["higgs", "parakeet", "kokoro", "comfyui"]
        return rows[-1]

    assert row()["actions"] == []
    props.update(LoadState="loaded")
    listeners.add("other")
    assert row()["state"] == "conflict"
    with pytest.raises(RuntimeError, match="8188"):
        integrations.control("comfyui", "start")
    assert not commands
    listeners.clear()
    assert row()["actions"] == ["start"]
    starting = integrations.control("comfyui", "start")
    assert starting["state"] == "loading" and "url" not in starting
    listeners.add("other")
    assert "url" not in row()
    listeners.clear()
    listeners.add("ours")
    running = row()
    assert running["state"] == "running"
    assert running["url"] == "http://127.0.0.1:8188/"
    assert running["actions"] == ["stop"]
    assert integrations.control("comfyui", "stop")["state"] == "stopped"
    assert "url" not in row()
    assert commands == ["start", "stop"]


@pytest.mark.parametrize("service_id", ["kokoro", "parakeet"])
def test_explicit_wrapper_start_and_pidfd_stop_never_follow_stale_pid(
    tmp_path, monkeypatch, service_id
):
    from lmdash import services as speech

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    launcher = tmp_path / f"{service_id}-hermes"
    pidfile = launcher.with_suffix(".pid")
    py = tmp_path / ".venv/bin/python"
    py.parent.mkdir(parents=True)
    py.symlink_to(sys.executable)
    script = tmp_path / (
        "hermes_parakeet_server.py" if service_id == "parakeet" else "kokoro_server.py"
    )
    script.write_text("""import json, os, sys, signal
from http.server import BaseHTTPRequestHandler, HTTPServer
signal.alarm(20)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == '/health'
        self.send_response(200); self.end_headers()
        self.wfile.write(json.dumps({'ok':True, 'model_dir':'fixture', 'device':'cpu', 'pid':os.getpid(), 'status':'ok', 'voice_default':'fixture'}).encode())
HTTPServer(('127.0.0.1', int(sys.argv[-1])), Handler).serve_forever()
""")
    server_args = ["server", "--host", "127.0.0.1"] if service_id == "parakeet" else []
    argv = [str(py), str(script), *server_args, "--port", str(port)]
    launcher.write_text(f"""#!{sys.executable}
import sys, subprocess, pathlib, time, socket
if sys.argv[1:] == ['--help']:
    print('usage: fixture {{start,stop,status}}')
elif sys.argv[1] == 'start':
    assert not pathlib.Path({str(pidfile)!r}).exists(), 'stale PID must be retired before invoking start'
    p = subprocess.Popen({argv!r}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    pathlib.Path({str(pidfile)!r}).write_text(str(p.pid))
    for i in range(150):
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1',{port})) == 0: break
        time.sleep(.01)
else:
    sys.exit('unsafe stop wrapper must never run')
""")
    launcher.chmod(0o700)
    spec = speech.Spec(service_id, launcher, port, pidfile)
    monkeypatch.setattr(speech, "_spec", lambda _: spec)
    assert speech._speech(spec)["actions"] == ["start"]
    pidfile.write_text(str(os.getpid()))  # mismatch alone is not proof of PID reuse
    assert speech._speech(spec)["actions"] == []
    with pytest.raises(RuntimeError):
        speech.control(service_id, "stop")
    with pytest.raises(RuntimeError):
        speech.control(service_id, "start")

    # The same PID in a record predating this process represents a recycled PID.
    os.utime(pidfile, (0, 0))
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        s.listen()
        assert speech._speech(spec)["actions"] == []
        with pytest.raises(RuntimeError):
            speech.control(service_id, "start")
    assert speech._speech(spec)["actions"] == ["start"]
    assert pidfile.read_text() == str(os.getpid())  # polling does not clean up
    with pytest.raises(RuntimeError):
        speech.control(service_id, "stop")

    # An external launcher claiming the path during recovery must win.
    rename = type(pidfile).rename

    def replace_on_capture(path, target):
        result = rename(path, target)
        if path == pidfile:
            pidfile.write_text(f"{os.getpid()}\n")
        return result

    with monkeypatch.context() as race:
        race.setattr(type(pidfile), "rename", replace_on_capture)
        with pytest.raises(RuntimeError, match="refusing start"):
            speech.control(service_id, "start")
    assert pidfile.read_text() == f"{os.getpid()}\n"
    os.utime(pidfile, (0, 0))

    row = speech.control(service_id, "start")
    assert row["actions"] == ["stop"] and row["state"] == "ready"
    assert int(pidfile.read_text()) != os.getpid()
    assert speech.control(service_id, "stop")["state"] == "stopped"
    assert not pidfile.exists()  # The real wrapper must not later act on a stale PID.
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        s.listen()
        assert speech._speech(spec)["actions"] == []
        with pytest.raises(RuntimeError):
            speech.control(service_id, "start")
    launcher.unlink()
    assert speech._speech(spec)["state"] == "unknown"


def test_missing_integrations_do_not_advertise_start_or_stop(tmp_path, monkeypatch):
    from lmdash import services as speech

    monkeypatch.setattr(speech, "_show", lambda u: {"LoadState": "not-found"})
    monkeypatch.setattr(
        speech,
        "_spec",
        lambda i: speech.Spec(i, tmp_path / i, 12345, tmp_path / "missing"),
    )
    rows = speech.services()
    assert [r["id"] for r in rows] == ["higgs", "parakeet", "kokoro", "comfyui"]
    assert [r["kind"] for r in rows] == ["TTS", "STT", "TTS", "Image"]
    assert all(r["state"] == "unknown" and not r["actions"] for r in rows)
    for service_id, verb in [
        ("bogus", "start"),
        ("higgs", "synthesize"),
        ("kokoro", "restart"),
    ]:
        with pytest.raises(ValueError):
            speech.control(service_id, verb)
