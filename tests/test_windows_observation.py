from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import sys
from threading import Thread
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from lmdash.api import create_app
from lmdash import windows_process as process
from lmdash.windows_runtime import assemble_windows
from test_windows_runtime import _portable_profile
from test_windows_cpu_starter import PORT, HEADERS, ORIGIN, ok


@contextmanager
def client_for(profile):
    _, backend = assemble_windows(profile, PORT)
    try:
        with TestClient(create_app(backend=backend, port=PORT, setup=backend.setup),
                        base_url=ORIGIN, headers=HEADERS) as client:
            yield client, backend
    finally:
        backend.runs.close()


@pytest.fixture
def local(tmp_path, monkeypatch):
    s = SimpleNamespace(requests=[], connections=0, image='llama-server.exe', created=1,
                        body={'data': [{'id': 'fixture'}]}, peer=True, pid=2147483647, address='127.0.0.1')

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            s.connections += 1

        def do_GET(self):
            s.requests.append(self.path)
            body = json.dumps(s.body).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server, _portable_profile(tmp_path / 'profile') as profile:
        s.port, s.profile = server.server_port, profile
        s.rows = lambda: [process._TcpRow(2, (s.address, s.port), ('0.0.0.0', 0), s.pid)]
        monkeypatch.setattr(process, '_tcp_table', lambda family: iter(s.rows() if family == socket.AF_INET else []))
        from lmdash import windows_observation as obs
        monkeypatch.setattr(obs, '_identity', lambda pid: obs.Identity(pid, s.created, s.image))
        monkeypatch.setattr(obs, '_peer_matches', lambda sock, identity: s.peer)
        thread = Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            with client_for(profile) as (s.client, s.backend):
                yield s
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize('image,ids', [('llama-server.exe', ['fixture']), ('ollama.exe', [])])
def test_observe_and_recheck_never_adopts(local, image, ids):
    s = local
    s.image = image
    s.body = {'data': [{'id': name} for name in ids]}
    req = {'port': s.port}
    original = s.profile.read_config()
    result = ok(s.client.post('/api/setup/test-connection', json=req))
    assert result['model_ids'] == ids and result['verified'] == bool(ids)
    assert s.profile.read_config() == original
    assert ok(s.client.post('/api/setup/connect', json=req)) == result
    assert s.backend.setup.integration_port_reserved(s.port)
    assert ok(s.client.get('/api/status'))['observation'] == result
    assert not ok(s.client.get('/api/status'))['run']['managed']
    assert s.requests == ['/v1/models'] * 2
    s.created += 1
    assert ok(s.client.get('/api/status'))['observation']['state'] != 'reachable'
    with client_for(s.profile) as (client, backend):
        assert backend.setup.integration_port_reserved(s.port)
        assert ok(client.get('/api/status'))['observation']['reason'] == 'endpoint_configured_not_checked'
        assert ok(client.post('/api/setup/test-connection', json=req)) == result
        assert ok(client.get('/api/status'))['observation'] == result
        ok(client.post('/api/setup/disconnect', json=req))
        assert not backend.setup.integration_port_reserved(s.port)
    assert s.requests == ['/v1/models'] * 3


def test_listener_and_peer_refusals(local):
    s = local
    def test():
        return ok(s.client.post('/api/setup/test-connection', json={'port': s.port}))
    s.address = '0.0.0.0'
    assert test()['state'] != 'reachable'
    s.address, s.image = '127.0.0.1', 'python.exe'
    assert test()['state'] != 'reachable'
    s.image = 'ollama.exe'
    original = s.rows
    s.rows = lambda: original() * 2
    assert test()['state'] != 'reachable'
    s.rows = original
    s.peer = False
    assert test()['state'] != 'reachable' and not s.requests
    s.peer = True
    assert test()['state'] == 'reachable'
    s.created += 1
    assert s.client.post('/api/setup/connect', json={'port': s.port}).status_code == 409
    assert s.requests == ['/v1/models']
    assert not s.backend.setup.integration_port_reserved(s.port)


@pytest.mark.skipif(sys.platform != 'win32', reason='requires the native TCP table and TokenUser')
def test_native_identified_python_service_checks_both_socket_ends(tmp_path):
    import subprocess
    from lmdash.windows_observation import listener

    script = tmp_path / 'ComfyUI' / 'main.py'
    (script.parent / 'comfy').mkdir(parents=True)
    script.with_name('server.py').touch()
    script.write_text("""from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == '/system_stats'
        body = b'{"system":{},"devices":[]}'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
with HTTPServer(('127.0.0.1', 0), Handler) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
""", encoding='utf8')
    with subprocess.Popen([getattr(sys, '_base_executable', sys.executable), '-s', str(script)], stdout=subprocess.PIPE, text=True) as child:
        try:
            port = int(child.stdout.readline())
            assert listener(port, 'llm') is None
            assert listener(port, 'comfyui').pid == child.pid
            with _portable_profile(tmp_path / 'native') as profile, client_for(profile) as (client, _):
                url = '/api/setup/integrations/comfyui/'
                for action in ('test', 'connect'):
                    assert ok(client.post(url + action, json={'port': port}))['state'] == 'running'
            assert child.poll() is None
        finally:
            child.kill()
            child.wait(timeout=10)


def test_another_port_on_owned_process_is_not_an_external_server(local, monkeypatch):
    s = local
    run = SimpleNamespace(process=SimpleNamespace(pid=s.pid), port=1)
    with monkeypatch.context() as patch:
        patch.setattr(s.backend.runs, '_run', run)
        result = ok(s.client.post('/api/setup/test-connection', json={'port': s.port}))
    assert result['state'] != 'reachable' and s.connections == 0


def test_stale_folder_configuration_blocks_scan(local):
    s = local
    with s.profile.paths.config_path.open('ab') as stream:
        stream.write(b'\n# edited separately\n')
    assert s.client.post('/api/library/scan', json={}).status_code == 409


def test_windows_catalog_never_resolves_or_stats_unguarded_paths(local, tmp_path, monkeypatch):
    from pathlib import Path
    s = local
    file = tmp_path / 'untrusted.gguf'
    def guard(original):
        def checked(self, *args, **kwargs):
            assert self != file, 'raw lookup outside NTFS guard'
            return original(self, *args, **kwargs)
        return checked
    monkeypatch.setattr(Path, 'resolve', guard(Path.resolve))
    monkeypatch.setattr(Path, 'is_file', guard(Path.is_file))
    items = [{'id': 'fixture', 'path': str(file), 'available': True}]
    monkeypatch.setattr(s.backend.engines, 'library', lambda: (items, {'llama.cpp': {}}))
    assert ok(s.client.get('/api/library'))['model_entries'][0]['gguf_path'] == str(file)
