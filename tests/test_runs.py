import json
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest


@pytest.fixture
def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    file = tmp_path / "fixture server.py"
    file.write_text("""import json, signal, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
signal.alarm(35)
port = int(sys.argv[sys.argv.index('--port') + 1])
alias = sys.argv[sys.argv.index('--alias') + 1]
print('fixture argv: ' + json.dumps(sys.argv[1:]), flush=True)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        response = {'status':'ok'} if self.path == '/health' else {'data':[{'id':alias}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())
HTTPServer(('127.0.0.1', port), Handler).serve_forever()
""")
    return lambda port: [
        sys.executable,
        str(file),
        "--port",
        str(port),
        "--alias",
        "fixture %h $HOME; spaced",
        "",
    ]


@pytest.fixture
def supervisor(tmp_path, port, monkeypatch):
    from lmdash.runs import Runs

    if subprocess.run(
        ["systemctl", "--user", "show", "-p", "Version"],
        capture_output=True,
        check=False,
    ).returncode:
        pytest.skip("needs live systemd --user")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return Runs(tmp_path / "xdg-state" / "test-runs", port)


def until(fn, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {fn}")


def test_transient_exact_argv_reconcile_and_stop(supervisor, server, port):
    from lmdash.runs import Runs

    assert supervisor.status()["state"] == "idle"
    argv = server(port)
    run = supervisor.launch(argv, "fixture", port)
    try:
        recovered = Runs(supervisor.state_dir, port)
        until(lambda: recovered.status()["state"] == "ready")
        assert recovered.status()["run_id"] == run["run_id"]
        assert recovered.status()["managed"] is True
        assert until(
            lambda: any(json.dumps(argv[2:]) in line for line in recovered.logs())
        )
    finally:
        assert supervisor.stop(run["run_id"])["state"] == "idle"


def test_foreign_server_is_observe_only_even_during_port_race(supervisor, server, port):
    run = supervisor.launch(
        [sys.executable, "-c", "import time; time.sleep(20)"], "loading", port
    )
    with subprocess.Popen(
        server(port), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as foreign:
        try:
            until(lambda: port_listens(port))
            assert supervisor.status()["state"] == "conflict"
            status = supervisor.stop(run["run_id"])
            assert (status["state"], status["managed"]) == ("external", False)
            with pytest.raises(RuntimeError):
                supervisor.launch(server(port), "should not start", port)
            with pytest.raises(RuntimeError):
                supervisor.stop(run["run_id"])
            assert foreign.poll() is None
        finally:
            foreign.terminate()
            if supervisor.status()["managed"]:
                supervisor.stop(run["run_id"])


def port_listens(port):
    with socket.socket() as s:
        s.settimeout(0.1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def test_switch_preflight_then_failure_preserves_previous_preset_and_logs(
    supervisor, server, port
):
    argv = server(port)
    first = supervisor.launch(argv, "working preset", port)
    try:
        until(lambda: supervisor.status()["state"] == "ready")
        with pytest.raises(ValueError):
            supervisor.launch(["/nonexistent/binary"], "bad", port, first["run_id"])
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            target = occupied.getsockname()[1]
            with pytest.raises(RuntimeError, match="occupied"):
                supervisor.launch(server(target), "blocked", target, first["run_id"])
        with pytest.raises(RuntimeError):
            supervisor.launch(argv, "unconfirmed", port)
        with pytest.raises(RuntimeError):
            supervisor.launch(argv, "stale", port, "invalid")
        assert supervisor.status()["run_id"] == first["run_id"]
        failed = supervisor.launch(
            [sys.executable, "-c", 'print("fixture failure details"); exit(12)'],
            "bad runtime",
            port,
            first["run_id"],
        )
        until(lambda: supervisor.status()["state"] == "failed")
        assert "12" in supervisor.status()["detail"]
        until(
            lambda: any("fixture failure details" in line for line in supervisor.logs())
        )
        previous = supervisor.status()["previous"]
        assert previous == {"name": "working preset", "argv": argv, "port": port}
        with pytest.raises(RuntimeError):
            supervisor.stop(first["run_id"])
        retried = supervisor.launch(**previous, expected_run_id=failed["run_id"])
        until(lambda: supervisor.status()["state"] == "ready")
        supervisor.stop(retried["run_id"])
        with pytest.raises(RuntimeError):
            supervisor.launch(argv, "stale", port, retried["run_id"])
    finally:
        view = supervisor.status()
        if view["managed"]:
            supervisor.stop(view["run_id"])


def test_concurrent_confirmations_are_single_use(supervisor, server, port):
    from lmdash.runs import Runs

    argv = server(port)
    old = supervisor.launch(argv, "old", port)["run_id"]
    barrier = Barrier(2)

    def switch(name):
        independent = Runs(supervisor.state_dir, port)
        barrier.wait(timeout=3)
        try:
            return independent.launch(argv, name, port, old)["run_id"]
        except RuntimeError:
            return None

    try:
        with ThreadPoolExecutor(2) as pool:
            winners = [v for v in pool.map(switch, ["a", "b"]) if v]
        assert winners == [supervisor.status()["run_id"]]
    finally:
        view = supervisor.status()
        if view["managed"]:
            supervisor.stop(view["run_id"])


def test_damaged_or_forged_ownership_never_adopts_unit(supervisor, server, port):
    run = supervisor.launch(server(port), "fixture", port)
    file = supervisor.state_dir / "run.json"
    original = json.loads(file.read_text())
    try:
        for damaged in (
            {"id": run["run_id"]},
            {**original, "owner": "a" * 32},
            {**original, "port": None},
        ):
            file.write_text(json.dumps(damaged))
            assert supervisor.status()["state"] == "unknown"
            with pytest.raises(RuntimeError):
                supervisor.stop(run["run_id"])
            with pytest.raises(RuntimeError):
                supervisor.launch(server(port), "replacement", port, run["run_id"])
    finally:
        file.write_text(json.dumps(original))
        supervisor.stop(run["run_id"])


def test_clean_exit_reconciles_without_phantom_run(supervisor, port):
    from lmdash.runs import Runs

    attempt = supervisor.launch(
        [sys.executable, "-c", "import time; time.sleep(.2)"], "exits cleanly", port
    )
    until(lambda: Runs(supervisor.state_dir, port).status()["state"] == "idle")
    with pytest.raises(RuntimeError):
        supervisor.stop(attempt["run_id"])


def test_stopping_alternate_port_rediscovers_default_external(supervisor, server, port):
    with subprocess.Popen(
        server(port), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as external:
        try:
            until(lambda: supervisor.status()["state"] == "external")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                other = sock.getsockname()[1]
            run = supervisor.launch(server(other), "alternate", other)
            final = supervisor.stop(run["run_id"])
            assert (final["state"], final["managed"], final["port"]) == (
                "external",
                False,
                port,
            )
            assert external.poll() is None
        finally:
            external.terminate()


def test_no_literal_argv_support_blocks_before_stopping(
    supervisor, server, port, monkeypatch
):
    from lmdash import runs

    run = supervisor.launch(server(port), "preserved", port)
    command = runs._command

    def older_systemd(argv, **kw):
        if argv == ["systemd-run", "--help"]:
            return subprocess.CompletedProcess(argv, 0, "usage: systemd-run ...", "")
        return command(argv, **kw)

    monkeypatch.setattr(runs, "_command", older_systemd)
    try:
        with pytest.raises(RuntimeError, match="literal argv"):
            supervisor.launch(server(port), "replacement", port, run["run_id"])
        assert supervisor.status()["run_id"] == run["run_id"]
    finally:
        supervisor.stop(run["run_id"])
