"""Setup API tests with private config, catalog, and loopback listeners."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from select import select
import shlex
import shutil
import socket
import subprocess
import sys
from threading import Thread
from types import SimpleNamespace
import tomllib

from fastapi.testclient import TestClient
import pytest

from lmdash.adapters import EngineCatalog, LlamaCpp
from lmdash.api import create_app
from lmdash.endpoints import ListenerKind
from lmdash.library import Library
from lmdash.runs import Runs
from lmdash.settings import Settings
from lmdash.supervisor import Supervisor
from test_engine import CORE_FLAGS, fake_build
from test_library import gguf
from test_onboarding import listener, private_profile, spare_port, write_profile


@pytest.fixture
def profile(tmp_path, monkeypatch):
    for key, value in private_profile(tmp_path).items():
        monkeypatch.setenv(key, value)
    return tmp_path


def backend_for(settings, *, default_port):
    settings.initialize()
    library = Library(settings.data / 'library.sqlite3', settings.root,
                      basic=not settings.legacy, default_port=settings.inference_port)
    llama = LlamaCpp(library, settings.binary, basic=not settings.legacy,
                     default_port=settings.inference_port,
                     current_registration=None if settings.legacy else lambda: Settings.load().registered_llama_binary)
    runs = Runs(settings.state, default_port=default_port, legacy_observation=False,
                supervisor=Supervisor('user_manager_unavailable'))
    return SimpleNamespace(library=library, root=settings.root, engines=EngineCatalog(llama),
                           runs=runs, services=lambda: [], control=None, gpu=lambda: None)


@contextmanager
def client_for(backend, settings, **kwargs):
    from lmdash.setup_dashboard import SetupDashboard
    from lmdash.settings import ProfilePaths

    setup = SetupDashboard(paths=ProfilePaths.load(), port=settings.port, library=backend.library,
                           llama=backend.engines.engine_for('local-gguf'),
                           supervisor=backend.runs.supervisor, **kwargs)
    with TestClient(create_app(backend=backend, port=settings.port, setup=setup),
                    base_url=f'http://127.0.0.1:{settings.port}',
                    headers={'X-LMDash-Request': '1'}) as client:
        yield client


def test_opening_guide_and_polling_do_not_scan_or_contact_an_occupied_default(profile, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail('Opening the guide should not classify, contact, or scan')

    monkeypatch.setattr(Library, 'scan', unexpected)
    settings = Settings.load()
    with listener() as (foreign, port):
        backend = backend_for(settings, default_port=port)
        with client_for(backend, settings, classify=unexpected) as client:
            for _ in range(2):
                response = client.get('/api/setup/status')
                assert response.is_success, response.text
                overview = response.json()
                assert overview['version'] == 1 and overview['legacy'] is False
                assert overview['engine']['state'] == 'not_configured'
                assert overview['engine']['candidates'] == []
                assert overview['model']['state'] == 'not_configured'
                assert overview['supervisor'] == {'available': False, 'reason': 'user_manager_unavailable'}
                assert overview['observation'] is None
                assert overview.get('manual_command') is None
                status = client.get('/api/status').json()
                assert status.get('observation') is None
                assert status['run']['state'] == 'conflict' and status['run']['managed'] is False
            model_path = gguf(profile / 'models with spaces' / 'A local model.gguf')
            added = client.post('/api/library/add', json={'path': str(model_path)})
            assert added.is_success, added.text
            overview = client.get('/api/setup/status').json()
            assert overview['model']['state'] == 'available'
            assert overview['engine']['state'] == 'not_configured'
        assert not select([foreign], [], [], 0)[0]
    assert settings.config_path.read_text() == 'version = 1\n'
    assert list(settings.state.iterdir()) == []


def test_linked_legacy_config_keeps_preview_and_refuses_setup_writes(profile, monkeypatch):
    from lmdash.__main__ import assemble
    from lmdash import setup_dashboard
    from lmdash.settings import ProfilePaths

    monkeypatch.setenv('PATH', os.defpath)
    binary = fake_build(profile / 'llama-server')
    root = profile / 'models'
    gguf(root / 'Existing model.gguf')
    path = ProfilePaths.load().config_path
    target = profile / 'shared.toml'
    reserved = spare_port()
    raw = (f'model_root = "{root}"\nllama_binary = "{binary}"\ninference_port = {spare_port()}\n'
           f'observe_llm_port = {reserved}\n').encode()
    target.write_bytes(raw)
    path.parent.mkdir(parents=True, mode=0o700)
    path.symlink_to(target)
    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    monkeypatch.setattr(setup_dashboard, 'services', lambda **_: [])
    settings = Settings.load()
    assert settings.legacy
    backend = assemble(settings)
    with TestClient(create_app(backend=backend, port=settings.port, setup=backend.setup),
                    base_url=f'http://127.0.0.1:{settings.port}',
                    headers={'X-LMDash-Request': '1'}) as client:
        status = client.get('/api/setup/status')
        assert status.is_success, status.text
        assert status.json()['config_read_only'] is True
        assert client.get('/api/status').json()['services_status'] == 'ready'
        [model] = backend.library.models()
        [preset] = backend.library.presets(model['id'])
        preview = client.post('/api/preview', json={'model_id': model['id'],
                              'options': {**preset['options'], 'port': settings.inference_port}})
        assert preview.is_success, preview.text
        assert preview.json()['port'] == settings.inference_port
        blocked = client.post('/api/preview', json={'model_id': model['id'],
                              'options': {**preset['options'], 'port': reserved}})
        assert blocked.status_code == 422 and 'reserved' in blocked.json()['detail']
        denied = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
        assert not denied.is_success
        assert not (settings.state / 'setup-plans').exists()
    assert path.is_symlink() and path.readlink() == target and target.read_bytes() == raw


@pytest.mark.parametrize('kind', ['symlink', 'writable-directory'])
def test_unsafe_config_does_not_authorize_passive_http_to_an_unowned_listener(profile, monkeypatch, kind):
    from lmdash.__main__ import assemble
    from lmdash import runs
    from lmdash.settings import ProfilePaths

    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    monkeypatch.setattr(runs, 'socket_activation_excluded', lambda _: True)
    attempted = []
    monkeypatch.setattr(runs, '_json_get', lambda port, path: attempted.append((port, path)) or {})
    with listener() as (_, port):
        config = ProfilePaths.load().config_path
        config.parent.mkdir(parents=True, mode=0o700)
        if kind == 'symlink':
            target = profile / 'linked.toml'
            target.write_text(f'inference_port = {port}\n')
            config.symlink_to(target)
        else:
            config.write_text(f'inference_port = {port}\n')
            config.parent.chmod(0o770)
        backend = assemble(Settings.load())
        status = backend.runs.status()
        assert (status['state'], status['port'], status['managed']) == ('conflict', port, False)
        assert attempted == []


@contextmanager
def model_api(payload):
    requests = []
    body = json.dumps(payload).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})
        thread.start()
        try:
            yield server.server_port, requests
        finally:
            server.shutdown()
            thread.join(2)
            assert not thread.is_alive()


def test_selected_api_is_observed_and_never_takes_ownership(profile):
    with model_api({'data': [{'id': 'external only'}], 'private': 'do not serialize'}) as (port, requests):
        settings = Settings.load()
        backend = backend_for(settings, default_port=port)
        original_config = 'version = 1\n# keep this comment\nunknown = "keep this setting"\n'
        settings.config_path.write_text(original_config)
        owner = settings.state / 'run.json'
        original_owner = json.dumps({'id': 'a' * 32, 'owner': 'b' * 32, 'name': 'another server',
                                     'argv': ['/fixture'], 'port': 1}).encode() + b'\n'
        owner.write_bytes(original_owner)
        classified = []

        def classifier(endpoint, *, registered_binary):
            assert endpoint.port == port
            assert registered_binary is None
            classified.append(endpoint.port)
            return ListenerKind.RUNNING_SERVER

        observed = {'port': port, 'state': 'reachable', 'reason': 'models_listed',
                    'model_ids': ['external only'], 'verified': True}
        with client_for(backend, settings, classify=classifier) as client:
            response = client.post('/api/setup/test-connection', json={'port': port})
            assert response.is_success, response.text
            assert response.json() == observed
            assert settings.config_path.read_text() == original_config
            assert list(settings.state.iterdir()) == [owner]
            assert client.get('/api/setup/status').json()['observation'] is None
            assert client.get('/api/status').json()['observation'] is None

            saved = client.post('/api/setup/connect', json={'port': port})
            assert saved.is_success, saved.text
            assert saved.json() == observed
            assert tomllib.loads(settings.config_path.read_text()) == {
                'version': 1, 'unknown': 'keep this setting', 'observe_llm_port': port,
            }
            assert '# keep this comment' in settings.config_path.read_text()
            assert owner.read_bytes() == original_owner
            assert client.get('/api/library').json()['models'] == []
            assert client.get('/api/setup/status').json()['observation'] == observed
            runtime = client.get('/api/status').json()
            assert runtime['observation'] == observed
            assert runtime['run']['managed'] is False and runtime['run']['run_id'] is None
            assert client.post('/api/stop', json={'expected_run_id': 'observer'}).status_code == 409
            assert owner.read_bytes() == original_owner

        # Restarting with a saved port doesn't read a model list until the user checks again.
        with client_for(backend, settings, classify=classifier) as client:
            assert client.get('/api/setup/status').json()['observation'] == {
                'port': port, 'state': 'skipped', 'reason': 'endpoint_configured_not_checked',
                'model_ids': [], 'verified': False,
            }
        assert classified == [port, port]
        assert requests == ['/v1/models', '/v1/models']


@pytest.mark.parametrize('models', [[], [{'id': 'external only'}]])
def test_runtime_matches_only_the_saved_listener_from_an_explicit_check(profile, models):
    with ExitStack() as clients:
        with model_api({'data': models}) as (port, requests):
            settings = Settings.load()
            backend = backend_for(settings, default_port=port)
            client = clients.enter_context(client_for(
                backend, settings, classify=lambda *_args, **_kwargs: ListenerKind.RUNNING_SERVER))

            assert not client.get('/api/status').json().get('observed_runtime')
            assert client.post('/api/setup/test-connection', json={'port': port}).json()['state'] == 'reachable'
            assert not client.get('/api/status').json().get('observed_runtime')
            observation = client.post('/api/setup/connect', json={'port': port}).json()
            assert observation['verified'] is bool(models)
            for _ in range(2):
                status = client.get('/api/status').json()
                assert status.get('observed_runtime') is True
                assert status['observation'] == observation
                # Presentation must not reclassify either the run or its control authority.
                run = status['run']
                assert (run['state'], run['managed'], run['run_id']) == ('conflict', False, None)
            assert requests == ['/v1/models', '/v1/models']
            assert client.post('/api/stop', json={'expected_run_id': 'observer'}).status_code == 409

        with socket.socket() as foreign:
            foreign.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            foreign.bind(('127.0.0.1', port))
            foreign.listen()
            status = client.get('/api/status').json()
            assert status['run']['state'] == 'conflict'
            assert status['observation'] == observation  # still the last explicit result
            assert not status.get('observed_runtime')
            assert not select([foreign], [], [], 0)[0]


@pytest.mark.parametrize('supported', [True, False])
def test_engine_candidate_can_only_run_after_explicit_approval(profile, supported):
    settings = Settings.load()
    binary = settings.data / 'engines/llama-b12359/llama-server'
    binary.parent.mkdir(parents=True)
    rejected = profile / 'candidate invoked'
    help_text = '\n'.join(flag + ' N' for flag in [*CORE_FLAGS, '-np'] if supported or flag != '--host')
    binary.write_text(
        '#!/usr/bin/env python3\nimport pathlib, sys\n'
        f'with pathlib.Path({str(rejected)!r}).open("a") as out: out.write(sys.argv[1] + "\\n")\n'
        f'print({help_text!r} if sys.argv[1] == "--help" else "version: fixture")\n'
    )
    binary.chmod(0o700)

    with listener() as (_, port):
        backend = backend_for(settings, default_port=port)
        with client_for(backend, settings) as client:
            response = client.get('/api/setup/status')
            assert response.is_success, response.text
            candidate = response.json()
            assert candidate['engine']['state'] == 'candidate'
            assert 'pinned' in [item['id'] for item in candidate['engine']['candidates']]
            assert candidate['model']['state'] == 'not_configured'
            assert not rejected.exists()
            assert str(binary) not in response.text
            assert candidate['install_kind'] == 'source'

            for body in ({'candidate_id': str(binary)}, {'candidate_id': 'pinned', 'path': str(binary)},
                         {'candidate_id': False}, {'command': 'llama-server --help'}):
                assert client.post('/api/setup/engine', json=body).status_code == 422
            assert not rejected.exists()

            approved = client.post('/api/setup/engine', json={'candidate_id': 'pinned'})
            assert approved.is_success, approved.text
            assert str(binary) not in approved.text
            engine = approved.json()['engine']
            assert rejected.read_text().splitlines() == ['--version', '--help']
            if supported:
                assert engine['state'] == 'available' and engine['reason'] == 'engine_capabilities_verified'
                assert Settings.load().binary == binary
                assert backend.engines.engine_for('local-gguf').binary == binary
                assert client.get('/api/setup/status').json()['engine']['state'] == 'available'
            else:
                assert engine['state'] == 'unsupported' and engine['reason'] == 'engine_candidate_unsupported'
                assert Settings.load().binary is None
                assert backend.engines.engine_for('local-gguf').binary is None
            assert approved.json()['model']['state'] == 'not_configured'
            assert approved.json().get('manual_command') is None


def test_recheck_after_cli_registration_requires_selecting_the_candidate_in_the_running_app(profile):
    from lmdash.setup import SetupChoices, apply, plan

    binary = fake_build(profile / 'custom build', [*CORE_FLAGS, '-np'])
    settings = Settings.load()
    with listener() as (_, port):
        backend = backend_for(settings, default_port=port)
        with client_for(backend, settings) as client:
            preview = plan(SetupChoices(llama_binary=binary), local_cli=True)
            assert preview.status == 'ok' and preview.plan_id is not None
            assert apply(preview.plan_id, local_cli=True).status == 'ok'
            rechecked = client.get('/api/setup/status').json()['engine']
            assert rechecked['state'] == 'candidate'
            assert 'configured' in [item['id'] for item in rechecked['candidates']]
            chosen = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
            assert chosen.is_success and chosen.json()['engine']['state'] == 'available'
            assert backend.engines.engine_for('local-gguf').binary == binary


@contextmanager
def registered_engine(profile, binary):
    from lmdash.__main__ import assemble

    write_profile(os.environ, spare_port(), spare_port(), f'llama_binary = {json.dumps(str(binary))}\n')
    settings = Settings.load()
    backend = assemble(settings)
    model = backend.library.add(str(gguf(profile / 'fixture model.gguf')))
    [preset] = backend.library.presets(model['id'])
    with TestClient(create_app(backend=backend, port=settings.port, setup=backend.setup),
                    base_url=f'http://127.0.0.1:{settings.port}',
                    headers={'X-LMDash-Request': '1'}) as client:
        yield client, {'model_id': model['id'], 'options': preset['options']}


@pytest.mark.parametrize('build', ['compatible', 'missing-required-flag', 'true'])
def test_registered_engine_requires_explicit_compatibility_check(profile, build):
    marker = profile / 'invocations'
    binary = profile / 'custom engine'
    if build == 'true':
        # A host root-owned file may be unmapped in the private user namespace.
        shutil.copy('/usr/bin/true', binary)
    else:
        fake_build(binary, CORE_FLAGS if build == 'compatible' else CORE_FLAGS[:-1],
                   version='version: 1.2.3 (build 456, commit abcdef01)\nRAW_PRIVATE_PROBE_LINE', marker=marker)
    supported = build == 'compatible'
    with registered_engine(profile, binary) as (client, preview):
        assert not marker.exists(), 'Startup must not execute the configured engine'
        for method, path in [('GET', '/api/setup/status'), ('GET', '/api/setup/status'),
                             ('GET', '/api/library'), ('GET', '/api/library'), ('POST', '/api/setup/recheck')]:
            response = client.request(method, path, json={} if method == 'POST' else None)
            assert response.is_success, response.text
            engine = response.json()['engine']
            if path == '/api/library':
                assert not engine['available']
            else:
                assert (engine['state'], engine['reason']) == ('candidate', 'engine_registered_unchecked')
                assert 'configured' in [candidate['id'] for candidate in engine['candidates']]
        pending = client.post('/api/preview', json=preview)
        assert pending.status_code == 422 and 'Help → Setup' in pending.json()['detail']
        assert not marker.exists()

        checked = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
        assert checked.is_success and str(binary) not in checked.text
        engine = checked.json()['engine']
        assert (engine['state'], engine['reason']) == (
            ('available', 'engine_capabilities_verified') if supported else
            ('unsupported', 'engine_candidate_unsupported'))
        library = client.get('/api/library')
        assert 'RAW_PRIVATE_PROBE_LINE' not in library.text
        assert library.json()['engine']['available'] is supported
        ready = client.post('/api/preview', json=preview)
        assert ready.is_success is supported
        if supported:
            assert ready.json()['argv'][0] == str(binary)
            assert library.json()['engine']['version'] == 'version: 1.2.3 (build 456, commit abcdef01)'
        if build != 'true':
            assert marker.read_text().splitlines() == ['--version', '--help']


def test_replaced_engine_does_not_inherit_readiness_or_run_for_stale_preview(profile):
    marker = profile / 'original calls'
    binary = fake_build(profile / 'configured engine', CORE_FLAGS, marker=marker)
    # Also enable the old unpinned probe in the red run, despite the empty test PATH.
    binary.write_text(binary.read_text().replace('/usr/bin/env python3', sys.executable, 1))
    replacement_calls = profile / 'replacement calls'
    replacement = fake_build(profile / 'replacement', CORE_FLAGS, marker=replacement_calls)
    with registered_engine(profile, binary) as (client, preview):
        assert client.post('/api/setup/engine', json={'candidate_id': 'configured'}).json()['engine']['state'] == 'available'
        assert client.post('/api/preview', json=preview).is_success
        replacement.replace(binary)
        engine = client.get('/api/setup/status').json()['engine']
        assert (engine['state'], engine['reason']) == ('candidate', 'engine_registered_unchecked')
        assert not client.get('/api/library').json()['engine']['available']
        assert client.post('/api/setup/recheck', json={}).json()['engine'] == engine
        stale = client.post('/api/preview', json=preview)
        assert stale.status_code == 422 and 'Help → Setup' in stale.json()['detail']
        assert not replacement_calls.exists()
        assert marker.read_text().splitlines() == ['--version', '--help']


def test_replacement_after_approval_is_not_cached_as_checked(profile, monkeypatch):
    from lmdash.setup_dashboard import SetupDashboard

    binary = fake_build(profile / 'configured engine', CORE_FLAGS)
    replacement_calls = profile / 'replacement calls'
    replacement = fake_build(profile / 'replacement', CORE_FLAGS, marker=replacement_calls)
    original = SetupDashboard._apply

    def apply_then_replace(self, proposed):
        result = original(self, proposed)
        assert result.status == 'ok'
        replacement.replace(binary)
        return result

    with registered_engine(profile, binary) as (client, preview):
        monkeypatch.setattr(SetupDashboard, '_apply', apply_then_replace)
        result = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
        assert result.is_success
        assert result.json()['engine']['reason'] == 'engine_candidate_changed'
        assert client.get('/api/setup/status').json()['engine']['reason'] == 'engine_registered_unchecked'
        assert not client.get('/api/library').json()['engine']['available']
        assert client.post('/api/preview', json=preview).status_code == 422
        assert not replacement_calls.exists()


def test_failed_check_only_discards_confirmation_for_the_attempted_engine(profile, monkeypatch):
    from lmdash import setup

    binary = fake_build(profile / 'configured engine', CORE_FLAGS)
    with registered_engine(profile, binary) as (client, preview):
        assert client.post('/api/setup/engine', json={'candidate_id': 'configured'}).json()['engine']['state'] == 'available'
        alternate = Settings.load().data / 'engines/llama-b12359/llama-server'
        alternate.parent.mkdir(parents=True)
        fake_build(alternate, CORE_FLAGS[:-1])
        assert client.post('/api/setup/engine', json={'candidate_id': 'pinned'}).json()['engine']['reason'] == 'engine_candidate_unsupported'
        assert client.post('/api/preview', json=preview).is_success

        def timeout(path, fd, option):
            assert path == binary
            raise subprocess.TimeoutExpired([str(path), option], 4)

        monkeypatch.setattr(setup, '_engine_output', timeout)
        assert client.post('/api/setup/engine', json={'candidate_id': 'configured'}).json()['engine']['reason'] == 'engine_probe_timed_out'
        assert not client.get('/api/library').json()['engine']['available']
        assert client.post('/api/preview', json=preview).status_code == 422


def test_restore_llama_with_inherited_port_uses_the_previous_launch_port(profile, monkeypatch):
    old_default, new_default, dashboard_port = 32188, 32288, 32388
    binary = fake_build(profile / 'llama-server', CORE_FLAGS)
    binary.write_text(binary.read_text().replace('/usr/bin/env python3', sys.executable, 1))
    settings = Settings.load()
    lib = Library(settings.data / 'library.sqlite3', None, basic=True, default_port=new_default)
    model = lib.add(str(gguf(profile / 'previous model.gguf')))
    configuration = {'model_id': model['id'], 'options': {'alias': 'Previous', 'context': 2048,
                                                           'gpu_layers': '0'}}
    runs = Runs(settings.state, default_port=new_default, legacy_observation=False, supervisor=Supervisor())
    failed_id = 'a' * 32
    runs._write({'id': failed_id, 'owner': 'b' * 32, 'argv': ['fixture'], 'name': 'Failed',
                 'engine': 'llama.cpp', 'port': new_default,
                 'previous': {'configuration': configuration, 'port': old_default,
                              'name': 'Previous', 'engine': 'llama.cpp'}})
    monkeypatch.setattr(runs, '_describe', lambda _: {
        'ActiveState': 'failed', 'Result': 'exit-code', 'ExecMainStatus': '1',
    })

    def captured_launch(argv, name, port, old, current, saved, engine, identity, cwd):
        return {'argv': argv, 'port': port, 'configuration': saved}

    monkeypatch.setattr(runs, '_launch_locked', captured_launch)
    backend = SimpleNamespace(runs=runs, engines=EngineCatalog(
        LlamaCpp(lib, binary, basic=True, default_port=new_default),
    ))
    with TestClient(create_app(backend=backend, port=dashboard_port),
                    base_url=f'http://127.0.0.1:{dashboard_port}', headers={'X-LMDash-Request': '1'}) as client:
        response = client.post('/api/restore', json={'expected_run_id': failed_id})
        assert response.is_success, response.text
        restored = response.json()
        assert restored['configuration'] == configuration
        assert restored['port'] == old_default
        argv = restored['argv']
        assert argv[argv.index('--port') + 1] == str(old_default)


def test_runtime_reflects_later_explicit_checks_of_the_saved_port_without_config_writes(profile):
    settings = Settings.load()
    kind = ListenerKind.RUNNING_SERVER
    with model_api({'data': [{'id': 'fixture-model'}]}) as (port, requests):
        backend = backend_for(settings, default_port=port)
        def classifier(*args, **kwargs):
            return kind

        with client_for(backend, settings, classify=classifier) as client:
            selected = client.post('/api/setup/connect', json={'port': port}).json()
            assert selected['verified'] is True
            config_identity = settings.config_path.stat().st_ctime_ns
            kind = ListenerKind.NOT_LISTENING
            failed = client.post('/api/setup/test-connection', json={'port': port}).json()
            assert failed['reason'] == 'not_listening'
            assert client.get('/api/status').json()['observation'] == failed
            assert settings.config_path.stat().st_ctime_ns == config_identity

        kind = ListenerKind.RUNNING_SERVER
        with client_for(backend, settings, classify=classifier) as client:
            assert client.get('/api/status').json()['observation']['reason'] == 'endpoint_configured_not_checked'
            checked = client.post('/api/setup/test-connection', json={'port': port}).json()
            assert checked == selected
            assert client.get('/api/status').json()['observation'] == checked
            assert settings.config_path.stat().st_ctime_ns == config_identity
        assert requests == ['/v1/models', '/v1/models']


@pytest.mark.parametrize(('payload', 'state', 'reason'), [
    ({'data': []}, 'reachable', 'no_models'),
    ({'data': {'id': 'not a list'}}, 'invalid_response', 'wrong_api'),
])
def test_connect_saves_an_empty_model_list_but_not_a_wrong_shape(profile, payload, state, reason):
    settings = Settings.load()
    with model_api(payload) as (port, requests):
        backend = backend_for(settings, default_port=port)
        with client_for(backend, settings, classify=lambda *a, **kw: ListenerKind.RUNNING_SERVER) as client:
            response = client.post('/api/setup/connect', json={'port': port})
            assert response.is_success, response.text
            expected = {'port': port, 'state': state, 'reason': reason, 'model_ids': [], 'verified': False}
            assert response.json() == expected
            if state == 'reachable':
                assert Settings.load().observe_llm_port == port
                assert client.get('/api/status').json()['observation'] == expected
            else:
                assert Settings.load().observe_llm_port is None
                assert list(settings.state.iterdir()) == []
                assert client.get('/api/status').json()['observation'] is None
        assert requests == ['/v1/models']


@pytest.mark.parametrize(('kind', 'reason'), [
    (ListenerKind.UNIDENTIFIED, 'unidentified_listener'),
    (ListenerKind.SOCKET_ACTIVATED, 'socket_activated'),
])
def test_explicit_selection_never_contacts_an_unidentified_or_socket_listener(profile, kind, reason):
    settings = Settings.load()
    with listener() as (foreign, port):
        backend = backend_for(settings, default_port=port)
        def classifier(endpoint, *, registered_binary):
            assert endpoint.port == port  # Never classify the dashboard itself.
            return kind

        with client_for(backend, settings, classify=classifier) as client:
            for route in ('test-connection', 'connect'):
                response = client.post(f'/api/setup/{route}', json={'port': port})
                assert response.json() == {'port': port, 'state': 'skipped', 'reason': reason,
                                           'model_ids': [], 'verified': False}
                reserved = client.post(f'/api/setup/{route}', json={'port': settings.port})
                assert reserved.json()['reason'] == 'port_conflicts_with_config'
        assert not select([foreign], [], [], 0)[0]
    assert Settings.load().observe_llm_port is None
    assert list(settings.state.iterdir()) == []


def test_only_explicit_engine_registration_is_given_to_the_listener_classifier(profile):
    implicit = Path.home() / 'llama.cpp/build/bin/llama-server'
    implicit.parent.mkdir(parents=True)
    fake_build(implicit, CORE_FLAGS)
    config = Settings.load().config_path
    config.parent.mkdir(parents=True, mode=0o700)
    config.write_text('# legacy config with an implicit executable\n')
    config.chmod(0o600)
    settings = Settings.load()
    assert settings.legacy and settings.binary == implicit

    with listener() as (foreign, port):
        backend = backend_for(settings, default_port=port)
        registered = []

        def classifier(endpoint, *, registered_binary):
            assert endpoint.port == port
            registered.append(registered_binary)
            return ListenerKind.UNIDENTIFIED

        with client_for(backend, settings, classify=classifier) as client:
            response = client.get('/api/setup/status')
            assert response.is_success, response.text
            assert response.json()['legacy'] is True
            assert client.post('/api/setup/test-connection', json={'port': port}).is_success
            config.write_text(f'llama_binary = {json.dumps(str(implicit))}\n')
            assert client.post('/api/setup/test-connection', json={'port': port}).is_success
        assert not select([foreign], [], [], 0)[0]
    assert registered == [None, implicit]


def test_setup_mutations_reject_invalid_bodies_and_missing_origin_guard(profile):
    settings = Settings.load()
    with listener() as (foreign, port):
        backend = backend_for(settings, default_port=port)
        def classifier(*args, **kwargs):
            pytest.fail('Invalid or disallowed input reached the classifier')

        with client_for(backend, settings, classify=classifier) as client:
            for route in ('test-connection', 'connect'):
                path = f'/api/setup/{route}'
                for body in ({}, {'port': str(port)}, {'port': float(port)}, {'port': True},
                             {'port': port, 'host': 'localhost'}, {'port': None}, {'port': 1023},
                             {'port': 65536}, [port]):
                    response = client.post(path, json=body)
                    assert response.status_code == 422, response.text
                    assert 'body' in response.json()['detail']
                assert client.post(path, json={'port': port}, headers={'X-LMDash-Request': '0'}).status_code == 403
                assert client.post(path, json={'port': port}, headers={'Origin': 'http://example.com'}).status_code == 403
                assert client.post(path, content=b'{', headers={'Content-Type': 'application/json'}).status_code == 422
                assert client.post(path, content=b'not JSON').status_code == 415
        assert not select([foreign], [], [], 0)[0]
    assert list(settings.state.iterdir()) == []


def test_manual_command_is_the_exact_preview_only_for_the_pinned_cpu_assets(profile, monkeypatch):
    from lmdash import engine, setup_dashboard
    from test_engine import STARTER_FLAGS

    settings = Settings.load()
    binary = settings.data / 'engines/llama-b12359/llama-server'
    binary.parent.mkdir(parents=True)
    marker = profile / 'pinned engine calls'
    fake_build(binary, CORE_FLAGS + STARTER_FLAGS + ['--device', '--no-kv-offload', '--no-op-offload', '--no-mmproj', '--reasoning'],
               version=engine.STARTER_VERSION, marker=marker)
    binary.write_text(binary.read_text().replace('/usr/bin/env python3', sys.executable, 1))
    path = gguf(profile / 'folder with spaces' / 'Qwen3.5-0.8B-Q4_K_M.gguf')
    unrelated = gguf(profile / 'other' / path.name, layers=2)

    def fixture_identity(file):
        data = file.read_bytes()
        return len(data), sha256(data).hexdigest()

    monkeypatch.setattr(setup_dashboard, '_STARTER_ENGINE', fixture_identity(binary), raising=False)
    monkeypatch.setattr(setup_dashboard, '_STARTER_MODEL', fixture_identity(path), raising=False)
    with listener() as (_, port):
        backend = backend_for(settings, default_port=port)
        with client_for(backend, settings) as client:
            assert client.post('/api/library/add', json={'path': str(unrelated)}).is_success
            response = client.post('/api/setup/engine', json={'candidate_id': 'pinned'})
            assert response.is_success, response.text
            assert response.json()['engine']['state'] == 'available'
            assert response.json().get('manual_command') is None
            added = client.post('/api/library/add', json={'path': str(path)})
            assert added.is_success, added.text
            model = added.json()['model']
            options = {'alias': path.stem, 'context': 2048, 'gpu_layers': '0', 'reasoning': 'off'}
            preview = client.post('/api/preview', json={'model_id': model['id'], 'options': options})
            assert preview.is_success, preview.text
            manual = client.get('/api/setup/status').json()['manual_command']
            assert manual == preview.json()['command'] == shlex.join(preview.json()['argv'])
            assert str(path) in shlex.split(manual)
        def no_probe(*args, **kwargs):
            pytest.fail('Rechecking prerequisites must not probe an endpoint')

        restarted = Settings.load()
        with client_for(backend_for(restarted, default_port=port), restarted, classify=no_probe) as client:
            assert client.get('/api/setup/status').json()['manual_command'] is None
            assert client.post('/api/setup/recheck', json={'shell': 'anything'}).status_code == 422
            assert client.post('/api/setup/recheck', json={}, headers={'X-LMDash-Request': '0'}).status_code == 403
            rechecked = client.post('/api/setup/recheck', json={})
            assert rechecked.is_success, rechecked.text
            assert rechecked.json()['manual_command'] is None
            assert marker.read_text().splitlines() == ['--version', '--help'], 'Recheck must not execute an engine'
            approved = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
            assert approved.is_success and approved.json()['manual_command'] == manual
            assert marker.read_text().splitlines() == ['--version', '--help'] * 2
            assert client.post('/api/library/remove', json={'model_ids': [model['id']]}).is_success
            assert client.get('/api/setup/status').json()['manual_command'] is None
            assert client.post('/api/library/add', json={'path': str(path)}).is_success
            assert client.get('/api/setup/status').json()['manual_command'] == manual
            path.unlink()
            assert client.get('/api/setup/status').json().get('manual_command') is None

def test_existing_llama_discovery_review_and_restart(profile, monkeypatch):
    home = profile / 'home'
    marker = profile / 'called'
    source = home / 'llama.cpp/build/bin/llama-server'
    portable = home / 'Applications/llama.cpp-b123-vulkan/llama-server'
    for binary in (source, portable):
        binary.parent.mkdir(parents=True)
        fake_build(binary, CORE_FLAGS, marker=marker)
    monkeypatch.setenv('PATH', f'.:{source.parent}:{portable.parent}')
    settings = Settings.load()
    backend = backend_for(settings, default_port=spare_port())
    with client_for(backend, settings) as client:
        find = '/api/setup/llama/find'
        use = '/api/setup/llama/use'
        result = client.post(find, json={})
        assert result.is_success, result.text
        choices = result.json()['candidates']
        assert sorted(row['path'] for row in choices) == sorted(map(str, (source, portable)))
        assert not marker.exists()
        assert settings.config_path.read_text() == 'version = 1\n'
        chosen = next(row for row in choices if row['path'] == str(portable))
        request = {'path': chosen['path'], 'review_id': chosen['review_id']}
        assert client.post(use, json={**request, 'path': str(source)}).status_code == 409
        assert not marker.exists()
        assert client.post(use, json=request).json()['engine']['state'] == 'available'
        assert marker.read_text().splitlines() == ['--version', '--help']
        assert Settings.load().registered_llama_binary == portable
        assert client.get('/api/library').json()['engine']['available']
        assert client.post(use, json=request).status_code == 409
    settings = Settings.load()
    with client_for(backend_for(settings, default_port=spare_port()), settings) as client:
        assert client.get('/api/setup/status').json()['engine']['reason'] == 'engine_registered_unchecked'
        assert client.post(find, json={}).json()['configured'] == str(portable)
        assert marker.read_text().splitlines() == ['--version', '--help']

def test_existing_llama_private_build_permissions_and_stale_file(profile, monkeypatch):
    import grp
    import pwd
    home = profile / 'home'
    home.chmod(0o750)
    marker = profile / 'called'
    folder = home / 'My builds/llama.cpp/build/bin'
    folder.mkdir(parents=True)
    folder.chmod(0o775)
    binary = fake_build(folder / 'llama-server', CORE_FLAGS, marker=marker)
    binary.chmod(0o775)
    user = pwd.getpwuid(os.geteuid())
    monkeypatch.setattr(pwd, 'getpwall', lambda: [user])
    members = []
    monkeypatch.setattr(grp, 'getgrgid', lambda gid: grp.struct_group((user.pw_name, 'x', gid, members)))
    settings = Settings.load()
    with client_for(backend_for(settings, default_port=spare_port()), settings) as client:
        def lookup():
            return client.post('/api/setup/llama/find', json={'path': '"~/My builds/llama.cpp"'}).json()['candidates'][0]
        choice = lookup()
        assert choice.get('review_id'), choice
        members.append('another')
        assert 'issue' in lookup()
        members.clear()
        binary.chmod(0o777)
        assert 'issue' in lookup()
        binary.chmod(0o775)
        assert client.post('/api/setup/llama/use', json=choice).status_code == 409
        assert not marker.exists() and Settings.load().registered_llama_binary is None
        assert client.post('/api/setup/llama/use', json=lookup()).json()['engine']['state'] == 'available'
        assert client.get('/api/setup/status').json()['engine']['state'] == 'available'

def test_existing_llama_reverify_preserves_configured_alias_and_failed_replacement(profile):
    source = fake_build(profile / 'llama-server', CORE_FLAGS)
    alias = profile / 'link'
    alias.symlink_to(source)
    settings = Settings.load()
    settings.initialize()
    original = f'version = 1\nllama_binary = "{alias}"  # user choice\n'.encode()
    settings.config_path.write_bytes(original)
    settings = Settings.load()
    alternate = profile / 'alt/llama-server'
    alternate.parent.mkdir()
    fake_build(alternate, [])
    with client_for(backend_for(settings, default_port=spare_port()), settings) as client:
        for path in (source, alternate):
            found = client.post('/api/setup/llama/find', json={'path': str(path)}).json()
            assert found['configured'] == str(source)
            result = client.post('/api/setup/llama/use', json=found['candidates'][0]).json()
            assert result['engine']['state'] == ('available' if path == source else 'unsupported')
            assert settings.config_path.read_bytes() == original
            assert client.get('/api/library').json()['engine']['available']

def test_existing_llama_denies_unsafe_and_changed_locations(profile):
    folder = profile / 'untrusted'
    folder.mkdir()
    folder.chmod(0o777)
    binary = fake_build(folder / 'llama-server', CORE_FLAGS)
    settings = Settings.load()
    with client_for(backend_for(settings, default_port=spare_port()), settings) as client:
        def candidate():
            return client.post('/api/setup/llama/find', json={'path': str(folder)}).json()['candidates'][0]
        assert 'issue' in candidate()
        folder.chmod(0o700)
        approved = candidate()
        assert client.post('/api/setup/llama/use', json=approved).json()['engine']['state'] == 'available'
        assert client.get('/api/library').json()['engine']['available']
        folder.chmod(0o777)
        assert not client.get('/api/library').json()['engine']['available']
        assert binary.exists()
