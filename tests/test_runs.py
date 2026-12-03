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


def test_running_engine_health_works_without_curl(server, port, tmp_path, monkeypatch):
    from lmdash.runs import _ids, _json_get
    with subprocess.Popen(server(port), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as worker:
        try:
            until(lambda: port_listens(port))
            monkeypatch.setenv('PATH', str(tmp_path))
            assert _json_get(port, '/health') == {'status': 'ok'}
            assert _ids(port) == ['fixture %h $HOME; spaced']
        finally:
            worker.terminate()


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
    assert supervisor.stop(attempt["run_id"])["state"] == "idle"
    with pytest.raises(RuntimeError):
        supervisor.stop(attempt["run_id"])


@pytest.fixture
def run_manager(tmp_path, port, monkeypatch):
    from types import SimpleNamespace

    from lmdash import runs

    manager = SimpleNamespace(unit=None, props={}, execute=runs._command, unavailable=False)

    def submit(argv):
        manager.unit = next(arg.removeprefix('--unit=') for arg in argv if arg.startswith('--unit='))
        description = next(arg.removeprefix('--description=') for arg in argv if arg.startswith('--description='))
        manager.props = dict(LoadState='loaded', ActiveState='active', Job='', MainPID='0',
                             Transient='yes', Description=description)
        return subprocess.CompletedProcess(argv, 0, '', '')

    manager.submit = submit

    def command(argv, **_):
        if argv == ['systemd-run', '--help']:
            return subprocess.CompletedProcess(argv, 0, '--expand-environment=', '')
        if argv[0] == 'systemd-run':
            return manager.submit(argv)
        if argv[:3] == ['systemctl', '--user', 'show']:
            if manager.unavailable:
                raise RuntimeError('manager unavailable')
            unit = argv[-1]
            props = manager.props if unit == manager.unit and manager.props else dict(
                LoadState='not-found', ActiveState='inactive', Job='')
            return subprocess.CompletedProcess(argv, int(props['LoadState'] == 'not-found'),
                                               '\n'.join(f'{key}={value}' for key, value in dict(Id=unit, **props).items()), '')
        pytest.fail(f'unexpected supervisor control or HTTP request: {argv}')

    monkeypatch.setattr(runs, '_command', command)
    return runs.Runs(tmp_path / 'state', port, legacy_observation=False, reservation_check=lambda _: False), manager


def test_upgrade_keeps_legacy_run_lock_and_tightens_only_on_control(run_manager, port, monkeypatch):
    from lmdash.runs import Runs
    from lmdash.supervisor import Supervisor

    runs, manager = run_manager
    old = runs.launch([sys.executable], 'existing run', port)
    lock = runs.state_dir / 'run.lock'
    lock.chmod(0o644)
    before = lock.stat()
    upgraded = Runs(runs.state_dir, port, legacy_observation=True,
                    supervisor=Supervisor('literal_argv_unsupported'))
    assert upgraded.status()['run_id'] == old['run_id']
    assert lock.stat().st_mode == before.st_mode

    def stop_owned(record):
        assert record['id'] == old['run_id']
        info = lock.stat()
        assert (info.st_dev, info.st_ino) == (before.st_dev, before.st_ino)
        assert info.st_mode & 0o777 == 0o600
        manager.props = {}

    monkeypatch.setattr(upgraded, '_stop_owned', stop_owned)
    assert upgraded.stop(old['run_id'])['state'] == 'idle'


def test_clean_exit_releases_port_claim_without_writing_status(run_manager, port):
    from lmdash.runs import Runs

    runs, manager = run_manager
    runs.launch([sys.executable], 'exits cleanly', port)
    assert runs.port_claimed(port)
    record = runs.state_dir / 'run.json'
    before = record.read_bytes()
    manager.props = {}  # Exact, now-collected transient unit, as reported by the manager.
    restarted = Runs(runs.state_dir, port, legacy_observation=False)
    assert restarted.status()['state'] == 'idle'
    assert not restarted.port_claimed(port)
    assert record.read_bytes() == before


@pytest.mark.parametrize('operation', ['port claim', 'supervisor detection'])
def test_missing_private_manager_never_contacts_ambient_tcp_bus(tmp_path, port, monkeypatch, operation):
    import os
    import shutil
    from select import select
    from threading import Thread

    from lmdash.runs import Runs
    from lmdash.supervisor import Supervisor

    if shutil.which('systemctl', path=os.defpath) is None:
        pytest.skip('needs the real systemctl client')
    monkeypatch.setenv('PATH', os.defpath)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    runner = Runs(tmp_path / 'state', port, legacy_observation=False)
    runner._write({'id': 'a' * 32, 'owner': 'b' * 32, 'name': 'fixture', 'port': port, 'argv': ['fixture']})
    connections = []
    with socket.socket() as bus:
        bus.bind(('127.0.0.1', 0))
        bus.listen()
        bus.settimeout(.5)
        monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', f'tcp:host=127.0.0.1,port={bus.getsockname()[1]}')

        def count_connection():
            try:
                conn, address = bus.accept()
            except TimeoutError:
                return
            with conn:
                connections.append(address)

        worker = Thread(target=count_connection)
        worker.start()
        try:
            if operation == 'port claim':
                assert runner.port_claimed(port)
            else:
                assert Supervisor.detect().reason == 'user_manager_unavailable'
        finally:
            worker.join(timeout=1)
        assert not connections and not select([bus], [], [], 0)[0]


def test_exact_stop_reconciles_collected_unit_without_dispatch(run_manager, port):
    runs, manager = run_manager
    started = runs.launch([sys.executable], 'exited', port)
    manager.props = {}
    with pytest.raises(RuntimeError, match='Run changed'):
        runs.stop('a' * 32)
    result = runs.stop(started['run_id'])
    assert result['state'] == 'idle' and result['run_id'] is None
    with pytest.raises(RuntimeError, match='Run changed'):
        runs.stop(started['run_id'])


@pytest.mark.parametrize('diagnostic', [
    'Access denied',
    'Cannot set property ExecStartEx, or unknown property.\n'
    'Hint: --expand-environment=no is not supported by old systemd',
])
def test_explicit_manager_rejection_releases_claim(run_manager, port, diagnostic):
    from lmdash.runs import Runs

    runs, manager = run_manager

    def denied(argv):
        assert runs.port_claimed(port), 'reserve before invoking systemd-run'
        return subprocess.CompletedProcess(argv, 1, '', f'Failed to start transient service unit: {diagnostic}\n')

    manager.submit = denied
    with pytest.raises(RuntimeError, match='Failed to start transient service unit'):
        runs.launch([sys.executable], 'rejected', port)
    restarted = Runs(runs.state_dir, port, legacy_observation=False)
    failed = restarted.status()
    assert failed['state'] == 'failed' and diagnostic in failed['detail']
    assert not restarted.port_claimed(port)
    assert restarted.stop(failed['run_id'])['state'] == 'idle'


def test_systemd_run_missing_at_submission_is_not_pending(run_manager, port, tmp_path, monkeypatch):
    from lmdash import _listener_metadata

    runs, manager = run_manager
    monkeypatch.setattr(_listener_metadata, 'user_manager_environment', lambda: {'PATH': str(tmp_path / 'empty-bin')})
    manager.submit = manager.execute
    with pytest.raises(RuntimeError, match='systemd-run'):
        runs.launch([sys.executable], 'client disappeared', port)
    assert not runs.port_claimed(port)


def test_real_systemd_run_predispatch_disconnect_waits_for_exact_readback(run_manager, port, monkeypatch):
    import os
    import shutil
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from urllib.parse import quote_from_bytes

    runs, manager = run_manager
    if shutil.which('systemd-run', path=os.defpath) is None:
        pytest.skip('needs the real systemd-run client')

    with TemporaryDirectory(prefix='sd-') as runtime, socket.socket(socket.AF_UNIX) as marker_socket:
        marker = Path(runtime) / 'systemd/private'
        marker.parent.mkdir()
        marker_socket.bind(str(marker))
        monkeypatch.setenv('PATH', os.defpath)
        monkeypatch.setenv('XDG_RUNTIME_DIR', runtime)
        monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', 'tcp:host=127.0.0.1,port=1')

        invoke = subprocess.run

        def disconnect_before_exec(argv, **kwargs):
            assert argv[0] == 'systemd-run' and '--user' in argv
            assert kwargs['env']['XDG_RUNTIME_DIR'] == runtime
            assert kwargs['env']['DBUS_SESSION_BUS_ADDRESS'] == 'unix:path=' + quote_from_bytes(os.fsencode(marker))
            marker.unlink()  # Validated path disappears before systemd-run connects.
            manager.unavailable = True
            return invoke(argv, **kwargs)

        monkeypatch.setattr(subprocess, 'run', disconnect_before_exec)
        manager.submit = manager.execute
        with pytest.raises(RuntimeError, match=r'Failed to connect to .*bus.*: No such file or directory'):
            runs.launch([sys.executable], 'manager went away', port)

    record = runs._read()
    assert not record.get('submission_pending'), 'the request never went to a manager'
    assert runs.port_claimed(port), 'no manager yet, no readback'
    manager.unavailable = False
    manager.unit = runs._unit(record)
    manager.props = dict(LoadState='loaded', ActiveState='inactive', Job='', MainPID='0',
                         Description='different owner', Transient='yes')
    with pytest.raises(RuntimeError, match='ownership mismatch'):
        runs.stop(record['id'])
    assert runs.port_claimed(port)
    manager.props = {}
    with pytest.raises(RuntimeError, match='Run changed'):
        runs.stop('f' * 32)
    assert runs.stop(record['id'])['state'] == 'idle'
    assert not runs.port_claimed(port)


@pytest.mark.parametrize('failure', ['timeout', 'unrecognized rejection'])
def test_ambiguous_submission_retains_claim_without_touching_listener(run_manager, port, failure):
    from select import select

    from lmdash.runs import Runs

    runs, manager = run_manager

    def lose_reply(argv):
        if failure == 'timeout':
            raise RuntimeError('systemd-run timed out') from subprocess.TimeoutExpired(argv, 15)
        return subprocess.CompletedProcess(argv, 1, '', 'Failed to start transient service unit: Connection reset by peer\n')

    manager.submit = lose_reply
    with pytest.raises(RuntimeError):
        runs.launch([sys.executable], 'might have queued', port)
    restarted = Runs(runs.state_dir, port, legacy_observation=False)
    with socket.socket() as foreign:
        foreign.bind(('127.0.0.1', port))
        foreign.listen()
        failed = restarted.status()
        assert failed['state'] == 'failed' and failed['run_id']
        assert restarted.port_claimed(port)
        with pytest.raises(RuntimeError, match='unconfirmed'):
            restarted.stop(failed['run_id'])
        assert restarted.port_claimed(port)
        assert not select([foreign], [], [], 0)[0]


@pytest.mark.parametrize('change', [
    dict(Job='19'), dict(MainPID='42'), dict(Description='wrong owner'),
    dict(LoadState='not-found', ActiveState='active'),
])
def test_unsettled_unit_metadata_keeps_claim(run_manager, port, change):
    runs, manager = run_manager
    submitted = runs.launch([sys.executable], 'settlement unknown', port)
    manager.props['ActiveState'] = 'inactive'
    manager.props.update(change)
    assert runs.port_claimed(port)
    with pytest.raises(RuntimeError):
        runs.stop(submitted['run_id'])
    assert runs.port_claimed(port)


def test_not_found_unit_cannot_authorize_a_probe(run_manager, port, monkeypatch):
    import os

    import lmdash.runs as runtime

    runs, manager = run_manager
    runs.launch([sys.executable], 'does not own the listener', port)
    monkeypatch.setattr(runtime, 'socket_activation_excluded', lambda _: True)
    with socket.socket() as foreign:
        foreign.bind(('127.0.0.1', port))
        foreign.listen()
        manager.props.update(LoadState='not-found', MainPID=str(os.getpid()), Description='wrong owner')
        assert runs.status()['state'] == 'unknown'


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
