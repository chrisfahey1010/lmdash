"""Keep all dashboard subprocesses, listeners and test data private."""

from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
import tomllib
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from test_library import gguf

ROOT = Path(__file__).resolve().parents[1]
LOCAL = build_opener(ProxyHandler({}))
built_assets = pytest.mark.skipif(not (ROOT / 'web/dist/index.html').is_file(),
                                  reason='Build isolated assets with npm --prefix web run build')


def private_profile(tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    return {
        **os.environ, 'HOME': str(home), 'PATH': str(tmp_path / 'empty-bin'),
        'XDG_CONFIG_HOME': str(tmp_path / 'config'), 'XDG_DATA_HOME': str(tmp_path / 'data'),
        'XDG_STATE_HOME': str(tmp_path / 'state'), 'XDG_CACHE_HOME': str(tmp_path / 'cache'),
        'XDG_RUNTIME_DIR': str(tmp_path / 'runtime'),
        'DBUS_SESSION_BUS_ADDRESS': f'unix:path={tmp_path}/no-user-bus',
    }


@contextmanager
def listener():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        yield sock, sock.getsockname()[1]


def spare_port():
    with listener() as (_, port):
        return port


def local_read(url):
    with LOCAL.open(url, timeout=2) as response:
        return response.read(), response.headers


def local_json(url):
    return json.loads(local_read(url)[0])


@contextmanager
def running_dashboard(tmp_path, env, *, command=None, cwd=ROOT):
    if command is None:
        assert (ROOT / 'web/dist/index.html').is_file(), 'Build isolated assets with npm --prefix web run build'
        command = [sys.executable, '-m', 'lmdash', 'serve']
    config = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
    port = int(next(line.split('=')[1] for line in config.read_text().splitlines()
                    if line.startswith('port = ')))
    base = f'http://127.0.0.1:{port}'
    with (tmp_path / 'dashboard.log').open('w+') as log, subprocess.Popen(
        command, cwd=cwd, env=env,
        stdout=log, stderr=subprocess.STDOUT,
    ) as proc:
        try:
            deadline = time.monotonic() + 8
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    if local_json(f'{base}/api/health') == {'app': 'lmdash', 'status': 'ok'}:
                        break
                except (URLError, TimeoutError):
                    time.sleep(.05)
            else:
                log.seek(0)
                pytest.fail(f'Private dashboard failed to start: {log.read()}')
            yield base
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)


def write_profile(env, port, inference_port, extra=''):
    path = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.write_text(f'version = 1\nport = {port}\ninference_port = {inference_port}\n{extra}')
    path.chmod(0o600)
    return path


def read_local_guide_commands(url, *extra):
    browser = subprocess.run(['node', ROOT / 'web/tests/actual-dashboard.mjs', url, '--local-guide-commands', *extra],
                             capture_output=True, text=True, timeout=30)
    assert browser.returncode == 0, browser.stderr or browser.stdout
    commands, smoke = browser.stdout.strip().splitlines()
    print(smoke)
    return json.loads(commands)


def run_setup_example(command, placeholder, value, env, cwd):
    assert command.count(placeholder) == 1
    result = subprocess.run(['/bin/sh', '-ec', command.replace(placeholder, shlex.quote(str(value)))],
                            cwd=cwd, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr or result.stdout
    return result.stdout


def exercise_engine_guide(commands, tmp_path, env, cwd, config, url, cli):
    from test_engine import CORE_FLAGS, fake_build

    assert commands == {
        'plan': f"{cli} setup plan --json --details --llama-binary '/absolute/path/to/llama-server'",
        'apply': f"{cli} setup apply 'PLAN_ID'",
    }
    folder = tmp_path / 'custom engine with spaces'
    folder.mkdir(mode=0o700)
    marker = folder / 'calls'
    binary = fake_build(folder / 'llama-server', CORE_FLAGS, marker=marker)
    before = config.read_bytes()
    plan = json.loads(run_setup_example(commands['plan'], "'/absolute/path/to/llama-server'", binary, env, cwd))
    assert config.read_bytes() == before and not marker.exists()
    run_setup_example(commands['apply'], "'PLAN_ID'", plan['plan_id'], env, cwd)
    assert tomllib.loads(config.read_text()) == {**tomllib.loads(before.decode()), 'llama_binary': str(binary)}
    assert marker.read_text().splitlines() == ['--version', '--help']
    assert local_json(url + '/api/library')['models'] == []
    assert local_json(url + '/api/status')['run']['managed'] is False
    assert not (Path(env['XDG_STATE_HOME']) / 'lmdash/run.json').exists()


@built_assets
@pytest.mark.skipif(os.environ.get('LMDASH_BROWSER_SMOKE') != '1', reason='Opt in to production Chromium smoke')
def test_source_setup_uses_checkout_cli(tmp_path):
    env = private_profile(tmp_path)
    # Discovery is relative to the running app, not the caller's working directory.
    unrelated = tmp_path / 'unrelated directory'
    unrelated.mkdir()
    (unrelated / 'release.json').write_text('{}')
    with listener() as (_, inference_port):
        config = write_profile(env, spare_port(), inference_port)
        # Import the checkout explicitly; the test CLI below uses the instructed cwd.
        env['PYTHONPATH'] = str(ROOT)
        with running_dashboard(tmp_path, env, command=[sys.executable, '-B', '-m', 'lmdash', 'serve'],
                               cwd=unrelated) as url:
            assert local_json(url + '/api/setup/status').get('install_kind') == 'source'
            env.pop('PYTHONPATH')
            exercise_engine_guide(read_local_guide_commands(url), tmp_path, env, ROOT, config, url,
                                  '.venv/bin/python -B -m lmdash')


@built_assets
def test_blank_profile_starts_without_scanning_or_probing(tmp_path):
    env = private_profile(tmp_path)
    # Allow the old probe's actual HTTP client; lack of curl must not make this pass.
    if curl := shutil.which('curl'):
        bin_dir = Path(env['PATH'])
        bin_dir.mkdir()
        (bin_dir / 'curl').symlink_to(curl)
    gguf(Path(env['HOME']) / 'LLM' / 'Decoy model.gguf')
    # No server is adopted or contacted, even though the configured default port is occupied.
    with listener() as (foreign, inference_port):
        write_profile(env, spare_port(), inference_port)
        with running_dashboard(tmp_path, env) as url:
            html, headers = local_read(url + '/')
            assert html == (ROOT / 'web/dist/index.html').read_bytes()
            assert "connect-src 'self'" in headers['Content-Security-Policy']
            catalog = local_json(url + '/api/library')
            assert catalog['models'] == catalog['model_entries'] == []
            assert catalog['root'] is None
            assert not catalog['engine']['available']
            assert set(catalog['engines']) <= {'llama.cpp'}
            setup = local_json(url + '/api/setup/status')
            assert setup['version'] == 1 and setup['legacy'] is False
            assert setup['engine']['state'] in {'not_configured', 'candidate'}
            assert setup['model']['state'] == 'not_configured' and setup['observation'] is None
            assert setup['supervisor']['available'] is False
            for _ in range(2):
                status = local_json(url + '/api/status')
                assert status['run']['state'] == 'conflict' and status['run']['port'] == inference_port
                assert status['run']['managed'] is False and status['services'] == []
            if os.environ.get('LMDASH_BROWSER_SMOKE') == '1':
                browser = subprocess.run(['node', 'web/tests/actual-dashboard.mjs', url], cwd=ROOT,
                                         capture_output=True, text=True, timeout=30)
                assert browser.returncode == 0, browser.stderr
                print(browser.stdout.strip())
            foreign.setblocking(False)
            with pytest.raises(BlockingIOError):
                foreign.accept()
            data = Path(env['XDG_DATA_HOME']) / 'lmdash/library.sqlite3'
            with sqlite3.connect(data) as db:
                assert db.execute('SELECT COUNT(*) FROM models').fetchone() == (0,)
            state = Path(env['XDG_STATE_HOME']) / 'lmdash'
            assert [path.name for path in state.iterdir()] == ['dashboard.lock']
            assert stat.S_IMODE((state / 'dashboard.lock').stat().st_mode) == 0o600


def test_blank_assembly_stays_fresh_when_reopened(tmp_path, monkeypatch):
    from lmdash.__main__ import assemble
    from lmdash.library import Library
    from lmdash import runs
    from lmdash.settings import Settings

    env = private_profile(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    gguf(Path(env['HOME']) / 'LLM' / 'Decoy model.gguf')
    forbidden = lambda *_: pytest.fail('A clean boot must not scan for models')
    monkeypatch.setattr(Library, 'scan', forbidden)
    first = Settings.load()
    assert not first.config_path.exists()

    inference = spare_port()
    assemble(replace(first, inference_port=inference))

    reopened = Settings.load()
    assert not reopened.legacy
    assert first.config_path.read_text() == 'version = 1\n'
    assert first.config_path.parent.stat().st_mode & 0o777 == 0o700
    assert first.config_path.stat().st_mode & 0o777 == 0o600
    assert (reopened.data / 'library.sqlite3').stat().st_mode & 0o777 == 0o600
    with listener() as (_, occupied):
        backend = assemble(replace(reopened, inference_port=occupied))
        monkeypatch.setattr(runs, '_json_get', lambda *_: pytest.fail('Fresh status must not probe HTTP'))
        assert backend.runs.status()['state'] == 'conflict' and backend.library.models() == []
        assert backend.services() == []


def test_legacy_assembly_does_not_scan_when_every_indexed_model_was_removed(tmp_path, monkeypatch):
    from lmdash.__main__ import assemble
    from lmdash.settings import Settings

    env = private_profile(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    root = tmp_path / 'models'
    file = gguf(root / 'first.gguf')
    config = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text(f'model_root = "{root}"\ninference_port = {spare_port()}\n')
    settings = Settings.load()
    assert settings.legacy
    [model] = assemble(settings).library.models()
    assert model['path'] == str(file)
    library = assemble(settings).library
    assert library.remove([model['id']])
    gguf(root / 'unindexed.gguf')
    assert assemble(settings).library.models() == []


def test_fresh_assembly_uses_cpu_preset_and_configured_inference_port(tmp_path, monkeypatch):
    from lmdash.__main__ import assemble
    from lmdash.settings import Settings

    env = private_profile(tmp_path)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    model_path = Path(env['HOME']) / 'model folder' / 'Starter model.gguf'
    gguf(model_path)
    port = spare_port()
    backend = assemble(replace(Settings.load(), inference_port=port))
    model = backend.library.add(str(model_path))
    [preset] = backend.library.presets(model['id'])
    assert preset['name'] == 'CPU starter'
    assert {key: preset['options'][key] for key in ('context', 'gpu_layers', 'port')} == {
        'context': 2048, 'gpu_layers': '0', 'port': port,
    }
    engine, = backend.engines.engines.values()
    assert engine.basic and engine.default_port == port and engine.binary is None


@built_assets
def test_foreground_dashboard_observes_without_user_manager(tmp_path):
    env = private_profile(tmp_path)  # No systemctl on PATH and no user session bus.
    inference_port = spare_port()
    write_profile(env, spare_port(), inference_port)
    with running_dashboard(tmp_path, env) as url:
        assert local_json(url + '/api/health') == {'app': 'lmdash', 'status': 'ok'}
        assert b'<div id="root"></div>' in local_read(url + '/')[0]
        status = local_json(url + '/api/status')
        assert status['run']['state'] == 'idle'
        assert status['run']['port'] == inference_port and status['run']['managed'] is False
        assert status['supervisor'] == {'available': False, 'reason': 'user_manager_unavailable'}


@built_assets
def test_foreground_mutation_routes_cannot_control_workloads(tmp_path):
    env = private_profile(tmp_path)
    write_profile(env, spare_port(), spare_port())
    requests = {
        '/launch': {'model_id': 'test-model', 'options': {}},
        '/restore': {'expected_run_id': 'test-run'},
        '/stop': {'expected_run_id': 'test-run'},
        '/services/kokoro/start': {},
        '/services/parakeet/stop': {},
    }
    with running_dashboard(tmp_path, env) as url:
        for route, payload in requests.items():
            req = Request(f'{url}/api{route}', data=json.dumps(payload).encode(),
                          headers={'Content-Type': 'application/json', 'X-LMDash-Request': '1'})
            with pytest.raises(HTTPError) as response:
                LOCAL.open(req, timeout=2)
            with response.value as denied:
                assert denied.code == 409, route
                assert 'user manager' in json.loads(denied.read())['detail']
        assert [path.name for path in (Path(env['XDG_STATE_HOME']) / 'lmdash').iterdir()] == ['dashboard.lock']


def test_old_systemd_disables_launch_and_restore_but_keeps_existing_controls(monkeypatch):
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from lmdash.api import create_app
    from lmdash import supervisor

    monkeypatch.setattr(supervisor._listener_metadata, 'user_systemctl',
                        lambda *_, **__: SimpleNamespace(returncode=0, stdout='254'))
    monkeypatch.setattr(supervisor, '_output', lambda _: 'systemd-run --help')
    manager = supervisor.Supervisor.detect()
    seen = []
    run_id = 'a' * 32
    row = {'id': 'comfyui', 'actions': ['stop']}
    runs = SimpleNamespace(supervisor=manager, status=lambda: {'managed': True},
                           stop=lambda expected: seen.append(('stop', expected)) or {'stopped': True})
    backend = SimpleNamespace(runs=runs, services=lambda: [row], gpu=lambda: None,
                              control=lambda name, verb: seen.append((name, verb)) or row)
    with TestClient(create_app(backend=backend, port=7878), base_url='http://127.0.0.1:7878',
                    headers={'X-LMDash-Request': '1'}) as client:
        status = client.get('/api/status').json()
        assert status['supervisor'] == {'available': True, 'reason': 'literal_argv_unsupported'}
        assert status['services'] == [row]
        for route, payload in [('/launch', {'model_id': 'fixture', 'options': {}}),
                               ('/restore', {'expected_run_id': run_id})]:
            response = client.post(f'/api{route}', json=payload)
            assert response.status_code == 409 and 'literal argument' in response.json()['detail']
        assert seen == []
        assert client.post('/api/stop', json={'expected_run_id': run_id}).is_success
        assert client.post('/api/services/comfyui/stop', json={}).is_success
        assert seen == [('stop', run_id), ('comfyui', 'stop')]


def test_supervisor_blocks_direct_run_mutations_before_touching_state(tmp_path):
    from lmdash.runs import Runs
    from lmdash.supervisor import Supervisor

    port = spare_port()
    runs = Runs(tmp_path / 'runs', port, legacy_observation=False,
                supervisor=Supervisor('user_manager_unavailable'))
    calls = [lambda: runs.launch([], 'local', port), lambda: runs.stop('local'),
             lambda: runs.restore('local', lambda *_: pytest.fail('Restore must not build argv'))]
    for call in calls:
        with pytest.raises(RuntimeError, match='user manager'):
            call()
    assert list(runs.state_dir.iterdir()) == []


def test_fresh_managed_status_never_writes_run_state(tmp_path, monkeypatch):
    from lmdash.runs import Runs

    port = spare_port()
    runs = Runs(tmp_path / 'runs', port, legacy_observation=False)
    record = runs.state_dir / 'run.json'
    with record.open('w') as f:
        json.dump({'id': 'ab' * 16, 'owner': 'cd' * 16, 'name': 'test-model',
                   'port': port, 'argv': ['/fixture/llama-server']}, f)
    monkeypatch.setattr(runs, '_describe', lambda _: {
        'ActiveState': 'failed', 'Result': 'exit-code', 'ExecMainStatus': '3',
    })
    before = record.read_bytes()
    status = runs.status()
    assert status['state'] == 'failed' and status['detail'] == 'exit-code (status 3)'
    assert record.read_bytes() == before
    assert set(runs.state_dir.iterdir()) == {record}


@pytest.mark.parametrize('profile', ['fresh', 'legacy-probe-denied', 'legacy-probe-allowed'])
def test_maya_launch_blocks_unverified_standalone_port_without_probing(tmp_path, monkeypatch, profile):
    from types import SimpleNamespace
    from lmdash import runs

    with listener() as (_, occupied):
        port = spare_port()
        supervisor = runs.Runs(tmp_path / 'state', port, legacy_observation=profile != 'fresh',
                               legacy_probe_allowed=lambda _: profile == 'legacy-probe-allowed')
        monkeypatch.setattr(runs, 'MAYA_PORT', occupied)
        monkeypatch.setattr(runs, '_show', lambda _: {'LoadState': 'not-found', 'ActiveState': 'inactive'})
        monkeypatch.setattr(runs, 'socket_activation_excluded', lambda _: True)
        monkeypatch.setattr(runs, '_json_get', lambda *_: pytest.fail('Must leave the external listener untouched'))
        monkeypatch.setattr(supervisor, '_write', lambda *_: pytest.fail('Must fail before publishing a run'))

        def command(args, **_):
            assert args == ['systemd-run', '--help'], 'A conflicting listener must block launch'
            return SimpleNamespace(stdout='--expand-environment=')

        monkeypatch.setattr(runs, '_command', command)
        with pytest.raises(RuntimeError, match='standalone Maya port is occupied'):
            supervisor.launch([sys.executable], 'fixture', port,
                              engine='maya', identity='fixture', cwd=tmp_path)


@pytest.mark.parametrize('owned', [False, True])
def test_maya_alternate_launch_requires_ownership_of_the_old_standalone_port(tmp_path, monkeypatch, owned):
    from types import SimpleNamespace
    from lmdash import runs

    with listener() as (_, occupied):
        port = spare_port()
        runner = runs.Runs(tmp_path / 'state', port, legacy_observation=False)
        old = {'id': 'a' * 32, 'port': occupied}
        monkeypatch.setattr(runs, 'MAYA_PORT', occupied)
        monkeypatch.setattr(runs, '_show', lambda _: {'ActiveState': 'inactive'})
        monkeypatch.setattr(runs, '_command', lambda *_, **__: SimpleNamespace(stdout='--expand-environment='))
        monkeypatch.setattr(runs, '_json_get', lambda *_: pytest.fail('No HTTP in the launch guard'))
        monkeypatch.setattr(runs, '_owns_listeners', lambda pid, inodes: bool(inodes and pid == 321 and owned))
        monkeypatch.setattr(runner, '_read', lambda: old)
        monkeypatch.setattr(runner, '_status', lambda _: {'managed': True, 'run_id': old['id'], 'state': 'ready'})
        monkeypatch.setattr(runner, '_describe', lambda record: {'MainPID': '321'} if record is old else {'LoadState': 'not-found'})

        def stop(record):
            assert record is old and owned
            raise RuntimeError('verified owner reached the switch boundary')

        monkeypatch.setattr(runner, '_stop_owned', stop)
        with pytest.raises(RuntimeError, match='switch boundary' if owned else 'standalone Maya port is occupied'):
            runner.launch([sys.executable], 'fixture', port, old['id'], engine='maya', identity='fixture', cwd=tmp_path)


def test_legacy_fixture_keeps_preview_and_observes_without_a_user_manager(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    from fastapi.testclient import TestClient
    from lmdash import runs, services
    from lmdash.__main__ import assemble
    from lmdash.api import create_app
    from lmdash.engine import build_argv
    from lmdash.settings import Settings
    from test_engine import fake_build

    curl = shutil.which('curl')
    if not curl:
        pytest.skip('The legacy HTTP probe uses curl')
    assert curl is not None
    requests = []

    class DemoInference(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body = {'status': 'ok'} if self.path == '/health' else {'data': [{'id': 'legacy-fixture'}]}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, format, *args):
            pass

    env = private_profile(tmp_path)
    for key in ('HOME', 'PATH', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME',
                'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'):
        monkeypatch.setenv(key, env[key])
    bin_dir = Path(env['PATH'])
    bin_dir.mkdir()
    (bin_dir / 'curl').symlink_to(curl)
    (bin_dir / 'python3').symlink_to(sys.executable)
    binary = fake_build(bin_dir / 'llama-server')
    checkpoint = gguf(Path(env['HOME']) / 'LLM' / 'fixture.gguf')
    monkeypatch.setattr(services, '_spec', lambda tag: services.Spec(tag, tmp_path / tag, 1, tmp_path / 'no-pid'))
    monkeypatch.setattr(services, '_show', lambda unit: {
        'LoadState': 'loaded', 'ActiveState': 'active' if unit == 'higgs-tts3.socket' else 'inactive',
        'SubState': 'listening',
    } if unit.startswith('higgs-tts3.') else {'LoadState': 'not-found'})

    with HTTPServer(('127.0.0.1', 0), DemoInference) as inference:
        inference_port = inference.server_port
        port = spare_port()
        config = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
        config.parent.mkdir(parents=True, mode=0o700)
        config.write_text(f'llama_binary = "{binary}"\nport = {port}\ninference_port = {inference_port}\n')
        config.chmod(0o600)
        real_get = runs._json_get

        def private_get(probe_port, path):
            assert probe_port == inference_port, 'Never probe the workstation endpoints'
            return real_get(probe_port, path)

        monkeypatch.setattr(runs, '_json_get', private_get)
        worker = Thread(target=inference.serve_forever)
        worker.start()
        try:
            backend = assemble(Settings.load())
            with TestClient(create_app(backend=backend, port=port), base_url=f'http://127.0.0.1:{port}',
                            headers={'X-LMDash-Request': '1'}) as client:
                runtime = client.get('/api/status').json()
                assert runtime['supervisor']['reason'] == 'user_manager_unavailable'
                assert runtime['run']['state'] == 'external' and runtime['run']['managed'] is False
                assert runtime['run']['name'] == 'legacy-fixture'
                assert requests == ['/health', '/v1/models']
                higgs = next(row for row in runtime['services'] if row['id'] == 'higgs')
                assert higgs['label'] == 'Ready on demand' and higgs['actions'] == []
                [model] = client.get('/api/library').json()['models']
                [preset] = backend.library.presets(model['id'])
                assert model['path'] == str(checkpoint)
                preview = client.post('/api/preview', json={'model_id': model['id'], 'options': preset['options']})
                assert preview.is_success, preview.text
                assert preview.json()['argv'] == build_argv(binary, model, preset['options'])
        finally:
            inference.shutdown()
            worker.join(timeout=3)
