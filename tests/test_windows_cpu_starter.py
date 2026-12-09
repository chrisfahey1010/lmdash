"""Platform-neutral API/ownership regressions for the Windows CPU controller.

The next layer runs the real Win32 primitives and pinned model on Windows.
"""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
import json
import socket
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from lmdash.adapters import EngineCatalog
from lmdash.api import create_app
from lmdash.engine import STARTER_VERSION
from lmdash.library import Library
from test_windows_runtime import _gguf, _portable_local_file

PORT = 18788
ORIGIN = f'http://127.0.0.1:{PORT}'
HEADERS = {'X-LMDash-Request': '1', 'Origin': ORIGIN}
FLAGS = ('-m', '--alias', '--host', '--port', '-c', '-ngl', '--device', '--no-kv-offload',
         '--no-op-offload', '--no-mmproj', '-np', '-t', '-tb', '--threads-http', '--offline', '--no-webui')
LOG_FLAGS = ('--verbosity', '--no-log-prefix', '--no-log-timestamps', '--log-colors')


class Pair:
    def __init__(self, root):
        self.engine_path = root / 'engine & tools' / 'llama-server.exe'
        self.engine_path.parent.mkdir()
        self.engine_path.write_bytes(b'engine')
        self.model_path = _gguf(root / 'qwen2.5-0.5b-instruct-q4_k_m.gguf')
        self.held = 0
        self.guarded = False
        self.job = lambda: None

    def engine_signature(self):
        return self.engine_path.read_bytes()

    def model_signature(self):
        return self.model_path.read_bytes()

    def verify_engine(self):
        if (sig := self.engine_signature()) != b'engine':
            raise RuntimeError('Engine was changed.')
        return sig

    def verify_model(self):
        if not (sig := self.model_signature()).startswith(b'GGUF') or sig.endswith(b'changed'):
            raise RuntimeError('Model was changed.')
        return sig

    @contextmanager
    def hold_engine(self):
        self.held += 1
        try:
            yield self.verify_engine()
        finally:
            self.held -= 1

    @contextmanager
    def hold_model(self):
        yield self.verify_model()

    @contextmanager
    def hold_pair(self):
        with self.hold_engine() as engine, self.hold_model() as model:
            yield engine, model

    def guard_shutdown(self, guard):
        self.guarded = True
        guard()


class Worker:
    def __init__(self, port):
        self.requests = []
        self.peer_owned = True
        self.listener_owned = True
        self.after_post = None
        self.accepts = 0

        class Server(ThreadingHTTPServer):
            allow_reuse_address = False

            def get_request(server):
                result = super().get_request()
                self.accepts += 1
                return result

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def reply(self, payload):
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(handler):
                self.requests.append(handler.path)
                handler.reply({'status': 'ok'})

            def do_POST(handler):
                self.requests.append((handler.path, json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))))
                if self.after_post:
                    self.after_post()
                handler.reply({'choices': [{'message': {'content': 'Hello'}}]})

        self.server = Server(('127.0.0.1', port), Handler)
        self.port = self.server.server_port
        self.thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
        self.thread.start()

    def alive(self):
        return self.thread.is_alive()

    def owns_listener(self, port):
        return self.alive() and self.listener_owned and self.port == port

    def owns_connection(self, peer):
        return self.alive() and self.peer_owned and peer.getpeername() == ('127.0.0.1', self.port)

    def stop(self):
        if self.alive():
            self.server.shutdown()
            self.thread.join(2)
            self.server.server_close()

    close = stop


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def port_available(port):
    with socket.socket() as s:
        try:
            s.bind(('127.0.0.1', port))
        except OSError:
            return False
        return True


def probe(argv, cwd, *, timeout):
    assert Path(argv[0]).parent == cwd
    return STARTER_VERSION if argv[-1] == '--version' else '\n'.join((*FLAGS, *LOG_FLAGS))


@pytest.fixture
def setup(tmp_path):
    from lmdash.windows_runtime import CAPABILITIES, WindowsRuns, WindowsSetup

    root = tmp_path / 'Profil λ & 空'
    root.mkdir()
    assets = Pair(root)
    port = free_port()
    library = Library(root / 'library.sqlite3', None, basic=True, default_port=port,
                      open_local_file=_portable_local_file)
    launches = []

    def launch(argv, cwd):
        selected = assets if argv[0] == str(assets.engine_path) else config.gpu
        assert selected.held >= 1  # Guard the selected engine before the child can run.
        worker = Worker(int(argv[argv.index('--port') + 1]))
        launches.append((list(argv), cwd, worker))
        return worker

    @contextmanager
    def hold_model(path):
        from lmdash.engine import file_signature

        with _portable_local_file(path) as file:
            yield file, tuple(file_signature(file))

    config = WindowsSetup(library, assets, port, probe=probe, hold_model=hold_model)
    runs = WindowsRuns(assets, launch=launch, port_available=port_available)
    backend = SimpleNamespace(setup=config, runs=runs, library=library, capabilities=CAPABILITIES,
                              root=None, engines=EngineCatalog(config))
    with TestClient(create_app(backend=backend, port=PORT, setup=config), base_url=ORIGIN,
                    headers=HEADERS) as client:
        try:
            yield SimpleNamespace(client=client, assets=assets, config=config, runs=runs,
                                  port=port, library=library, launches=launches)
        finally:
            runs.close()
    assert assets.held == 0


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def prepare(s):
    c = s.client
    assert ok(c.get('/api/setup/status'))['starter']['launch'] is None
    assert ok(c.post('/api/setup/starter/engine', json={}))['starter']['engine_verified']
    status = ok(c.post('/api/setup/starter/model', json={}))
    request = {**status['starter']['launch'], 'starter_port': s.port}
    preview = ok(c.post('/api/preview', json=request))
    return request, preview


def test_windows_cpu_starter_runs_the_reviewed_argv_and_stops_only_its_worker(setup):
    s = setup
    foreign = Worker(0)
    try:
        request, preview = prepare(s)
        assert preview['command_format'] == 'argv' and 'command' not in preview
        assert preview['working_directory'] == str(s.assets.engine_path.parent)
        assert preview['argv'][:3] == [str(s.assets.engine_path), '-m', str(s.assets.model_path)]
        assert not s.launches
        started = ok(s.client.post('/api/launch', json=request))
        assert started['state'] == 'loading' and started['managed']
        argv, cwd, worker = s.launches[0]
        assert argv == preview['argv'] and str(cwd) == preview['working_directory']
        assert not set(LOG_FLAGS).intersection(argv)
        run = ok(s.client.get('/api/status'))['run']
        assert run['state'] == 'ready' and run['run_id'] == started['run_id']
        test = {'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation']}
        assert s.client.post('/api/setup/starter/test', json={**test, 'expected_run_id': 'a' * 32}).status_code == 409
        assert s.client.post('/api/setup/starter/test', json={**test, 'expected_invocation_id': 'b' * 32}).status_code == 409
        assert worker.requests == ['/health']
        assert ok(s.client.post('/api/setup/starter/test', json=test)) == {'response': 'Hello'}
        assert worker.requests[-1][0] == '/v1/chat/completions'
        assert s.client.post('/api/stop', json={'expected_run_id': 'a' * 32}).status_code == 409
        assert worker.alive()
        assert ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))['state'] == 'idle'
        assert not worker.alive() and s.assets.held == 0
        assert foreign.alive() and foreign.accepts == 0
    finally:
        foreign.stop()


def test_port_occupied_after_preview_refuses_without_contact(setup):
    request, _ = prepare(setup)
    foreign = Worker(setup.port)
    try:
        result = setup.client.post('/api/launch', json=request)
        assert result.status_code == 409 and 'port' in result.json()['detail'].lower()
        assert not setup.launches and foreign.accepts == 0
    finally:
        foreign.stop()


@pytest.mark.parametrize('part', ['engine', 'model'])
@pytest.mark.parametrize('change', ['removed', 'changed'])
def test_missing_or_changed_pinned_bytes_do_not_launch(setup, part, change):
    request, _ = prepare(setup)
    path = getattr(setup.assets, f'{part}_path')
    if change == 'removed':
        path.unlink()
    else:
        path.write_bytes(path.read_bytes() + b'changed')
    assert setup.client.post('/api/launch', json=request).status_code == 409
    assert setup.launches == [] and setup.assets.held == 0


def test_readiness_skips_unowned_listener_and_test_checks_connected_peer(setup):
    request, _ = prepare(setup)
    client = setup.client
    ok(client.post('/api/launch', json=request))
    worker = setup.launches[0][2]
    worker.listener_owned = False
    assert ok(client.get('/api/status'))['run']['state'] == 'loading'
    assert worker.accepts == 0
    worker.listener_owned = True
    worker.peer_owned = False
    assert ok(client.get('/api/status'))['run']['state'] == 'loading'
    assert worker.requests == []
    worker.peer_owned = True
    run = ok(client.get('/api/status'))['run']
    assert run['state'] == 'ready'
    test = {'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation']}
    # The pre-connect listener view still matches; the accepted socket does not.
    worker.peer_owned = False
    assert client.post('/api/setup/starter/test', json=test).status_code == 409
    assert worker.requests == ['/health']
    worker.peer_owned = True
    worker.after_post = lambda: setattr(worker, 'listener_owned', False)
    rejected = client.post('/api/setup/starter/test', json=test)
    assert rejected.status_code == 409 and 'Hello' not in rejected.text
    assert worker.requests[-1][0] == '/v1/chat/completions'


def test_live_probe_flags_are_required_before_engine_is_verified(setup):
    setup.config.probe = lambda argv, cwd, timeout: STARTER_VERSION if argv[-1] == '--version' else '--host\n--port'
    rejected = setup.client.post('/api/setup/starter/engine', json={})
    assert rejected.status_code == 409 and not setup.launches
    assert not ok(setup.client.get('/api/setup/status'))['starter']['engine_verified']


def test_imported_gguf_cannot_use_starter_authority(setup):
    s = setup
    prepare(s)
    model = s.library.add(str(_gguf(s.assets.model_path.parent / 'Imported λ.gguf')))
    for route in ('preview', 'launch'):
        response = s.client.post(f'/api/{route}', json={'model_id': model['id'], 'options': {}, 'starter': True})
        assert response.status_code == 409, response.text
    assert not s.launches


def workspace_request(s, *, filename='Imported λ & %PATH%.gguf'):
    model = s.library.add(str(_gguf(s.assets.model_path.parent / filename)))
    return {'model_id': model['id'], 'engine': 'llama.cpp',
            'options': {'alias': 'Imported model', 'context': 2048,
                        'gpu_layers': '0', 'port': s.port}}


def test_verified_engine_launches_imported_cpu_model_from_workspace(setup):
    s = setup
    status = ok(s.client.post('/api/setup/starter/engine', json={}))
    assert status['starter']['engine_verified'] and status['starter']['launch'] is None
    request = workspace_request(s)
    preview = ok(s.client.post('/api/preview', json=request))
    assert preview['command_format'] == 'argv' and 'command' not in preview
    assert str(s.assets.model_path.parent / 'Imported λ & %PATH%.gguf') in preview['argv']
    for flag in ('--no-mmproj', '--no-kv-offload', '--no-op-offload', '--offline'):
        assert flag in preview['argv']
    assert preview['argv'][-6:] == ['--verbosity', '4', '--no-log-prefix', '--no-log-timestamps', '--log-colors', 'off']
    assert not s.launches
    run = ok(s.client.post('/api/launch', json={**request, 'review_id': preview['review_id'], 'expected_run_id': None}))
    argv, cwd, worker = s.launches[0]
    assert argv == preview['argv'] and str(cwd) == preview['working_directory']
    assert worker.alive() and not run.get('starter', False)
    assert ok(s.client.get('/api/status'))['run']['state'] == 'ready'
    ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
    assert not worker.alive()


@pytest.mark.parametrize('change', ['missing', 'empty', 'options', 'model', 'engine', 'port'])
def test_workspace_rejects_stale_review_and_foreign_port(setup, change):
    s = setup
    ok(s.client.post('/api/setup/starter/engine', json={}))
    request = workspace_request(s)
    preview = ok(s.client.post('/api/preview', json=request))
    candidate = {**request, 'review_id': preview['review_id']}
    foreign = None
    if change == 'missing':
        del candidate['review_id']
    elif change == 'empty':
        candidate['review_id'] = ''
    elif change == 'options':
        candidate['options']['context'] = 4096
    elif change == 'model':
        file = Path(preview['argv'][2])
        file.write_bytes(file.read_bytes() + b'changed')
    elif change == 'engine':
        s.assets.engine_path.write_bytes(b'changed')
    else:
        foreign = Worker(s.port)
    try:
        assert s.client.post('/api/launch', json=candidate).status_code in (409, 422)
        assert not s.launches
        if foreign:
            assert foreign.accepts == 0
    finally:
        if foreign:
            foreign.stop()


def test_workspace_preset_and_passive_check_do_not_execute_or_download(setup):
    s = setup
    def unexpected(*args, **kwargs):
        pytest.fail('Passive path executed the engine')
    s.config.probe = unexpected
    request = workspace_request(s)
    assert ok(s.client.get('/api/setup/status'))['workspace']['cpu']['state'] == 'unchecked'
    ok(s.client.post('/api/setup/recheck', json={}))
    ok(s.client.get('/api/library'))
    assert s.client.post('/api/preview', json=request).status_code == 409
    saved = ok(s.client.post('/api/presets/' + request['model_id'], json={'name': 'Workspace', 'options': request['options']}))
    assert {key: saved['preset']['options'][key] for key in request['options']} == request['options']
    for key in ('device', 'projector', 'mtp', 'cache_k', 'extra_args'):
        options = {**request['options'], key: False}
        assert s.client.post('/api/presets/' + request['model_id'], json={'name': 'Rejected', 'options': options}).status_code == 422
    assert s.client.post('/api/setup/engine', json={'candidate_id': 'not-linux'}).status_code == 409
    assert s.client.post('/api/library/not-present/strata-check', json={}).status_code == 409


def test_listener_replaced_on_exact_port_before_readiness_is_not_contacted(setup):
    s = setup
    request, _ = prepare(s)
    run = ok(s.client.post('/api/launch', json=request))
    worker = s.launches[0][2]
    worker.stop()
    foreign = Worker(s.port)  # same address and HTTP shape as the previous listener
    try:
        assert ok(s.client.get('/api/status'))['run']['state'] == 'failed'
        assert s.client.post('/api/setup/starter/test', json={
            'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation'],
        }).status_code == 409
        ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
        assert foreign.alive() and foreign.accepts == 0
    finally:
        foreign.stop()


def test_stop_start_while_test_in_flight_does_not_return_previous_response(setup):
    s = setup
    request, _ = prepare(s)
    ok(s.client.post('/api/launch', json=request))
    run = ok(s.client.get('/api/status'))['run']
    worker = s.launches[0][2]
    prompted, reply = Event(), Event()

    def hold_reply():
        prompted.set()
        assert reply.wait(10)

    worker.after_post = hold_reply
    with ThreadPoolExecutor(max_workers=1) as threads:
        pending = threads.submit(s.client.post, '/api/setup/starter/test', json={
            'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation'],
        })
        try:
            assert prompted.wait(5)
            ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
            new_run = ok(s.client.post('/api/launch', json={**request, 'starter_port': free_port()}))
            assert new_run['run_id'] != run['run_id']
            assert ok(s.client.get('/api/status'))['run']['state'] == 'ready'
        finally:
            reply.set()
        rejected = pending.result(timeout=5)
        assert rejected.status_code == 409 and 'Hello' not in rejected.text
