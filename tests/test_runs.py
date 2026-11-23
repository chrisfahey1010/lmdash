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


def test_switch_preflight_and_failed_replacement_logs(supervisor, server, port):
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
        with pytest.raises(RuntimeError):
            supervisor.stop(first["run_id"])
        assert supervisor.stop(failed["run_id"])["state"] == "idle"
        with pytest.raises(RuntimeError):
            supervisor.launch(argv, "stale", port, failed["run_id"])
    finally:
        view = supervisor.status()
        if view["managed"]:
            supervisor.stop(view["run_id"])


def test_restore_requires_current_failed_run_and_revalidates_saved_options(
    supervisor, server, port, tmp_path
):
    from pathlib import Path
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from test_engine import BASELINE, FLAGS, fake_build

    from lmdash.adapters import EngineCatalog, LlamaCpp
    from lmdash.api import create_app
    from lmdash.runs import Runs

    binary = fake_build(tmp_path / "llama-server")
    probe = binary.read_text().removesuffix("else: sys.exit(1)\n")
    serving = Path(server(port)[1]).read_text()
    program = (
        probe + "if sys.argv[1:] in (['--version'], ['--help']): sys.exit(0)\n"
        "if 'broken-replacement' in sys.argv: sys.exit(12)\n" + serving
    )
    binary.write_text(program)
    model_path = tmp_path / "working model.gguf"
    model_path.touch()
    model = dict(id="working", path=str(model_path), available=True, mtp="absent", projectors=[])
    library = SimpleNamespace(models=lambda: [model])
    backend = SimpleNamespace(
        library=library,
        engines=EngineCatalog(LlamaCpp(library, binary)),
        runs=supervisor,
        services=lambda: [],
        gpu=lambda: None,
    )
    options = dict(BASELINE, alias="working preset", context=12345, port=port)
    with TestClient(
        create_app(backend=backend, port=7878),
        base_url="http://localhost:7878",
        headers={"X-LMDash-Request": "1"},
    ) as client:
        def status():
            return client.get("/api/status").json()["run"]

        def launch(**body):
            return client.post("/api/launch", json={"model_id": "working", **body})

        def restore(run_id, **extra):
            return client.post("/api/restore", json={"expected_run_id": run_id, **extra})

        try:
            first = launch(options=options, preset_id="working-preset")
            assert first.is_success, first.text
            first_id = first.json()["run_id"]
            until(lambda: status()["state"] == "ready")
            configuration = {"model_id": "working", "options": options, "preset_id": "working-preset"}
            assert status()["configuration"] == configuration
            failed = launch(
                options={**options, "alias": "broken-replacement"},
                expected_run_id=first_id,
            )
            assert failed.is_success, failed.text
            failed_id = failed.json()["run_id"]
            # Reopen the supervisor before recovering: only persisted launch state counts.
            backend.runs = Runs(supervisor.state_dir, port)
            until(lambda: status()["state"] == "failed")
            assert not port_listens(port)
            assert status()["previous"] == {"name": "working preset", "port": port, "engine": "llama.cpp"}

            assert restore(first_id).status_code == 409
            assert restore(failed_id, argv=["not accepted"]).status_code == 422

            fake_build(binary, [flag for flag in FLAGS if flag != "--reasoning"])
            missing_flag = restore(failed_id)
            assert missing_flag.status_code == 422 and "--reasoning" in missing_flag.text
            binary.write_text(program)
            model_path.unlink()
            missing_model = restore(failed_id)
            assert missing_model.status_code == 422 and "Model unavailable" in missing_model.text
            model_path.touch()
            with socket.socket() as occupied:
                occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                occupied.bind(("127.0.0.1", port))
                occupied.listen()
                blocked = restore(failed_id)
                assert blocked.status_code == 409 and "occupied" in blocked.text
            assert status()["run_id"] == failed_id

            restored = restore(failed_id)
            assert restored.is_success, restored.text
            restored_id = restored.json()["run_id"]
            assert restored_id not in (first_id, failed_id)
            until(lambda: status()["state"] == "ready")
            assert status()["name"] == "working preset"
            assert status()["configuration"] == configuration
            assert not status().get("previous")
            assert any('"-c", "12345"' in line for line in backend.runs.logs())
            assert restore(failed_id).status_code == 409
            assert restore(restored_id).status_code == 409
            assert status()["run_id"] == restored_id
        finally:
            view = backend.runs.status()
            if view["managed"]:
                backend.runs.stop(view["run_id"])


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
