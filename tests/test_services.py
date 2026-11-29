from contextlib import ExitStack, contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
from select import select
import shutil
import socket
import subprocess
import sys
from subprocess import CompletedProcess, TimeoutExpired
from threading import Barrier

import pytest

from fastapi.testclient import TestClient

from test_onboarding import listener, private_profile, spare_port
from test_setup_api import model_api


@pytest.fixture
def integration_profile(tmp_path, monkeypatch):
    from lmdash.supervisor import Supervisor

    for key, value in private_profile(tmp_path).items():
        monkeypatch.setenv(key, value)
    # Never invoke the host user manager from this fixture.
    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor('user_manager_unavailable'))
    return tmp_path


def integration_client():
    from lmdash.__main__ import assemble
    from lmdash.api import create_app
    from lmdash.settings import Settings

    settings = Settings.load()
    if (settings.port, settings.inference_port) == (7878, 8080):
        with listener() as (_, dashboard), listener() as (_, inference):
            settings = replace(settings, port=dashboard, inference_port=inference)
    backend = assemble(settings)
    return settings, TestClient(create_app(backend=backend, port=settings.port, setup=backend.setup),
                                base_url=f'http://127.0.0.1:{settings.port}', headers={'X-LMDash-Request': '1'})


def test_comfyui_test_and_connect_persist_only_after_verified_probe(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings

    # A fixture web server stands in for a previously identified running process.
    monkeypatch.setattr(_listener_metadata, 'socket_activated', lambda port: False)
    monkeypatch.setattr(_listener_metadata, 'identified_holders', lambda *args, **kwargs: True)
    with model_api({'system': {'private': 'sentinel'}, 'devices': []}) as (port, requests):
        settings, client = integration_client()
        original = b'version = 1\n# Retain private settings\nunknown = "keep"\n'
        settings.config_path.write_bytes(original)
        with client:
            assert client.get('/api/status').json()['services'] == []
            assert not requests
            base = '/api/setup/integrations/comfyui'
            tested = client.post(base + '/test', json={'port': port})
            assert tested.status_code == 200, tested.text
            result = tested.json()
            assert (result['id'], result['state'], result['mode'], result['actions']) == (
                'comfyui', 'running', 'observed', [])
            assert result['url'] == f'http://127.0.0.1:{port}/' and 'sentinel' not in tested.text
            assert settings.config_path.read_bytes() == original
            assert not list(settings.state.iterdir())
            assert client.get('/api/status').json()['services'] == []
            connected = client.post(base + '/connect', json={'port': port})
            assert connected.json() == result
            assert Settings.load().comfyui_port == port
            assert settings.config_path.read_bytes() == f'comfyui_port = {port}\n'.encode() + original
            assert settings.config_path.stat().st_mode & 0o777 == 0o600
            assert client.get('/api/status').json()['services'] == [result]
            assert requests == ['/system_stats', '/system_stats']
            for path, payload in (('comfyui/test', {'port': str(port)}), ('comfyui/test', {'port': True}),
                                  ('comfyui/connect', {'port': port, 'unit': 'fixture.service'}),
                                  ('higgs/test', {'port': port}), ('comfyui/test', {'port': 80})):
                assert client.post('/api/setup/integrations/' + path, json=payload).status_code == 422
            assert not client.post('/api/services/comfyui/start', json={}).is_success
            assert requests == ['/system_stats', '/system_stats']


def test_integration_status_distinguishes_reservation_contention_from_empty(integration_profile):
    from lmdash.settings import locked_reservations

    with model_api({'system': {}, 'devices': []}) as (port, requests):
        settings, client = integration_client()
        settings.config_path.write_text('version = 1\n')
        with client:
            # Change the configured rows while a real reservation is held.
            with locked_reservations(settings.state):
                settings.config_path.write_text(f'version = 1\ncomfyui_port = {port}\n')
                busy = client.get('/api/status')
                assert busy.status_code == 200, busy.text
                assert busy.json()['services_status'] == 'busy'
                assert busy.json()['services'] == []
                assert not requests
            ready = client.get('/api/status').json()
            assert ready['services_status'] == 'ready'
            assert [(row['id'], row['port'], row['actions']) for row in ready['services']] == [('comfyui', port, [])]
            settings.config_path.write_text('version = 1\n')
            empty = client.get('/api/status').json()
            assert empty['services_status'] == 'ready'
            assert empty['services'] == []
            assert not requests


def test_invalid_config_does_not_report_integration_status_as_empty(integration_profile):
    settings, client = integration_client()
    settings.config_path.write_text('version = [invalid]\n')
    with client:
        response = client.get('/api/status')
    assert response.status_code == 200, response.text
    assert response.json()['services_status'] == 'unavailable'
    assert response.json()['services'] == []


def test_comfyui_opted_in_unit_checks_ownership_and_never_retries_pending_start(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.services import integration_control_lock
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    unit = 'fixture-image.service'
    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    monkeypatch.setattr(_listener_metadata, 'socket_activated', lambda port: False)
    props = dict(Id=unit, LoadState='loaded', ActiveState='inactive', SubState='dead', MainPID='0',
                 Job='', NeedDaemonReload='no', TriggeredBy='', Triggers='', KillMode='control-group',
                 ControlGroup='', InvocationID='')
    commands = []
    times_out = True

    def systemctl(argv, *, timeout):
        *_, action, name = argv
        assert name == unit
        if action == 'show':
            return CompletedProcess(argv, 0, '\n'.join(f'{key}={value}' for key, value in props.items()), '')
        commands.append(action)
        if action == 'start':
            if times_out:
                props.update(ActiveState='activating', Job='77')
                raise TimeoutExpired(argv, timeout)
            props.update(ActiveState='active', SubState='running', MainPID=str(os.getpid()))
        else:
            serving_fixture.close()
            props.update(ActiveState='inactive', SubState='dead', Job='', MainPID='0')
        return CompletedProcess(argv, 0, '', '')

    # Stub the user-manager command boundary, not the control decisions.
    monkeypatch.setattr(_listener_metadata, 'user_systemctl', systemctl)
    with ExitStack() as serving_fixture:
        serving, requests = serving_fixture.enter_context(model_api({'system': {}, 'devices': []}))
        port = spare_port()
        settings = Settings.load()
        settings.initialize()
        settings.config_path.write_text(f'version = 1\ncomfyui_port = {port}\ncomfyui_unit = "{unit}"\n')
        _, client = integration_client()
        with client:
            status = lambda: client.get('/api/status').json()['services'][0]
            def act(verb, token=None):
                return client.post(f'/api/services/comfyui/{verb}',
                                   json={'expected_action_token': token} if token else {})

            first = status()
            assert first['mode'] == 'managed' and first['actions'] == ['start']
            token = first.get('action_token')
            assert isinstance(token, str) and token and unit not in token
            assert status()['action_token'] == token
            assert act('start').status_code == 409
            assert act('stop', token).status_code == 409
            assert not commands
            with integration_control_lock(settings.state, 'comfyui'):
                assert act('start', token).status_code == 409
            props['TriggeredBy'] = 'fixture.socket'
            blocked = status()
            assert blocked['actions'] == [] and 'action_token' not in blocked
            assert act('start', token).status_code == 409
            assert not commands
            props['TriggeredBy'] = ''
            settings.config_path.write_bytes(settings.config_path.read_bytes() + b'# new revision\n')
            assert act('start', token).status_code == 409 and not commands
            token = status()['action_token']

            # An on-disk config replacement during the last unit snapshot
            # is not a cooperating writer and cannot be stopped by flock.
            inspections = 0

            def change_directory_before_dispatch(argv, *, timeout):
                nonlocal inspections
                if 'show' in argv:
                    inspections += 1
                    if inspections == 2:
                        parent = settings.config_path.parent
                        old = settings.config_path.read_bytes()
                        parent.rename(parent.with_name('old-profile'))
                        parent.mkdir(mode=0o700)
                        settings.config_path.write_bytes(old + b'# moved config directory\n')
                        settings.config_path.chmod(0o600)
                return systemctl(argv, timeout=timeout)

            with monkeypatch.context() as race:
                race.setattr(_listener_metadata, 'user_systemctl', change_directory_before_dispatch)
                assert act('start', token).status_code == 409 and not commands
            token = status()['action_token']
            assert act('start', token).status_code == 409
            assert act('start', token).status_code == 409 and commands == ['start']
            assert status()['actions'] == []
            props.update(ActiveState='inactive', SubState='dead', Job='')
            times_out = False
            assert act('start', status()['action_token']).json()['state'] == 'loading'

            settings.config_path.write_text(f'version = 1\ncomfyui_port = {serving}\ncomfyui_unit = "{unit}"\n')
            props.update(ActiveState='active', SubState='running', Job='', MainPID='1', InvocationID='1' * 32,
                         ControlGroup=Path('/proc/self/cgroup').read_text().split('0::', 1)[1].strip())
            assert status()['actions'] == [] and act('stop').status_code == 409
            assert not requests and commands == ['start', 'start']
            props['MainPID'] = str(os.getpid())
            running = status()
            assert running['state'] == 'running' and running['actions'] == ['stop']
            props['InvocationID'] = '2' * 32  # same service, port, listener and PID
            assert act('stop', running['action_token']).status_code == 409
            assert commands == ['start', 'start']
            # No second HTTP request at the control authorization boundary.
            token = status()['action_token']
            n = len(requests)
            assert act('stop', token).json()['state'] == 'stopped'
            assert commands == ['start', 'start', 'stop'] and len(requests) == n


@contextmanager
def fixture_worker(script, payload):
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('''import json, os, signal, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
signal.alarm(15)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        print(self.path, flush=True)
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
data = json.loads(sys.argv[1])
if data.get('pid') == 'self': data['pid'] = os.getpid()
with HTTPServer(('127.0.0.1', 0), Handler) as server:
    print(server.server_port, flush=True)
    server.serve_forever()
''')
    with subprocess.Popen([sys.executable, str(script), json.dumps(payload)],
                          stdout=subprocess.PIPE, text=True) as worker:
        try:
            assert worker.stdout is not None and select([worker.stdout], [], [], 3)[0]
            yield int(worker.stdout.readline()), worker.stdout
        finally:
            worker.terminate()
            worker.wait(timeout=3)


def test_kokoro_observes_only_the_recognized_wrapper_and_vetted_health(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings

    monkeypatch.setattr(_listener_metadata, 'socket_activated', lambda port: False)
    tmp = integration_profile
    settings, client = integration_client()
    route = '/api/setup/integrations/kokoro/connect'
    before = settings.config_path.read_bytes()
    with client, fixture_worker(tmp / 'kokoro_server.py', {'status': 'ok', 'voice_default': 'fixture'}) as (port, hits):
        response = client.post(route, json={'port': port})
        assert response.status_code == 200, response.text
        row = response.json()
        assert (row['id'], row['state'], row['mode'], row['actions']) == ('kokoro', 'running', 'observed', [])
        assert 'fixture' not in response.text and 'url' not in row
        assert hits.readline().strip() == '/health'
        assert Settings.load().kokoro_port == port
        saved = settings.config_path.read_bytes()
        assert before != saved
        with fixture_worker(tmp / 'foreign.py', {'status': 'ok', 'voice_default': 'fixture'}) as (foreign, foreign_hits):
            assert client.post(route, json={'port': foreign}).json()['reason'] == 'unidentified_listener'
            assert not select([foreign_hits], [], [], 0)[0]
        with fixture_worker(tmp / 'bad/kokoro_server.py', {'status': 'ok', 'voice_default': []}) as (wrong, wrong_hits):
            assert client.post(route, json={'port': wrong}).json()['reason'] == 'wrong_api'
            assert wrong_hits.readline().strip() == '/health'
        assert settings.config_path.read_bytes() == saved


def test_parakeet_requires_matching_health_pid_and_never_contacts_socket_activation(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings

    activated = set()
    monkeypatch.setattr(_listener_metadata, 'socket_activated', activated.__contains__)
    tmp = integration_profile
    settings, client = integration_client()
    route = '/api/setup/integrations/parakeet/'
    before = settings.config_path.read_bytes()
    with client, fixture_worker(tmp / 'hermes_parakeet_server.py',
                                {'ok': True, 'pid': 'self', 'model_dir': 'private/sentinel'}) as (port, hits):
        activated.add(port)
        blocked = client.post(route + 'connect', json={'port': port})
        assert blocked.status_code == 200, blocked.text
        assert blocked.json()['reason'] == 'socket_activated' and not select([hits], [], [], 0)[0]
        assert settings.config_path.read_bytes() == before
        activated.clear()
        tested = client.post(route + 'test', json={'port': port})
        assert tested.json()['state'] == 'running' and 'sentinel' not in tested.text
        assert hits.readline().strip() == '/health'
        assert Settings.load().parakeet_port is None
        with fixture_worker(tmp / 'other/hermes_parakeet_server.py',
                            {'ok': True, 'pid': os.getpid(), 'model_dir': 'fixture'}) as (wrong, wrong_hits):
            assert client.post(route + 'connect', json={'port': wrong}).json()['reason'] == 'wrong_api'
            assert wrong_hits.readline().strip() == '/health'
        assert settings.config_path.read_bytes() == before
        assert client.post(route + 'connect', json={'port': port}).json()['mode'] == 'observed'
        assert Settings.load().parakeet_port == port


def test_private_socket_mapping_rehearses_ready_on_demand_without_contact(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    socket_unit, worker_unit = 'fixture-private.socket', 'fixture-private.service'
    socket_state = dict(Id=socket_unit, LoadState='loaded', NeedDaemonReload='no',
                        ActiveState='active', SubState='listening', Job='', Triggers=worker_unit, TriggeredBy='',
                        InvocationID='1' * 32)
    worker_state = dict(Id=worker_unit, LoadState='loaded', NeedDaemonReload='no',
                        ActiveState='inactive', SubState='dead', Job='', TriggeredBy=socket_unit, InvocationID='')
    units = {socket_unit: socket_state, worker_unit: worker_state}
    calls = []

    def systemctl(args, *, timeout):
        if 'show' in args:
            props = units[args[-1]]
            return CompletedProcess(args, 0, '\n'.join(f'{key}={value}' for key, value in props.items()), '')
        verb, *names = args[1:]
        calls.append((verb, names))
        if verb == 'stop':
            socket_state.update(ActiveState='inactive', SubState='dead', InvocationID='')
            worker_state['TriggeredBy'] = ''  # Ubuntu 24.04 omits the reverse edge once both are inactive.
        elif verb == 'start':
            assert names == [socket_unit]
            socket_state.update(ActiveState='active', SubState='listening', InvocationID='3' * 32)
            worker_state['TriggeredBy'] = socket_unit
        return CompletedProcess(args, 0, '', '')

    monkeypatch.setattr(_listener_metadata, 'user_systemctl', systemctl)
    settings = Settings.load()
    settings.initialize()
    settings.config_path.write_text(f'version = 1\n[private_socket]\nsocket = "{socket_unit}"\nworker = "{worker_unit}"\n')
    _, client = integration_client()
    with listener() as (sock, port), client:
        status = lambda: client.get('/api/status').json()['services']
        controls = '/api/services/private_socket/'
        assert len(status()) == 1 and (row := status()[0])['id'] == 'private_socket'
        assert row['label'] == 'Ready on demand' and row['actions'] == ['stop'] and row['mode'] == 'managed'
        assert isinstance(row.get('action_token'), str) and row['action_token']
        assert client.post(controls + 'stop', json={}).status_code == 409
        assert not calls and socket_unit not in json.dumps(row) and worker_unit not in json.dumps(row)
        assert client.post('/api/setup/integrations/private_socket/test', json={'port': port}).status_code == 422
        worker_state['TriggeredBy'] = ''
        assert status()[0]['actions'] == []  # An active socket still needs the exact reverse edge.
        worker_state['TriggeredBy'] = socket_unit
        worker_state['TriggeredBy'] += ' another.socket'
        assert status()[0]['actions'] == [] and client.post(controls + 'stop', json={}).status_code == 409
        assert not calls
        worker_state['TriggeredBy'] = socket_unit
        socket_state['InvocationID'] = '2' * 32
        assert client.post(controls + 'stop', json={'expected_action_token': row['action_token']}).status_code == 409
        assert not calls
        assert client.post(controls + 'stop', json={'expected_action_token': status()[0]['action_token']}).json()['state'] == 'stopped'
        worker_state['TriggeredBy'] = 'another.socket'
        assert status()[0]['actions'] == []
        worker_state['TriggeredBy'] = ''
        assert client.post(controls + 'start', json={'expected_action_token': status()[0]['action_token']}).json()['label'] == 'Ready on demand'
        assert calls == [('stop', [socket_unit, worker_unit]), ('start', [socket_unit])]
        assert not select([sock], [], [], 0)[0]


@pytest.mark.parametrize('metadata_unknown', [False, True], ids=['socket-activated', 'unknown'])
def test_compatibility_health_paths_do_not_contact_a_socket(integration_profile, monkeypatch, metadata_unknown):
    from lmdash import _listener_metadata, runs, services

    monkeypatch.setenv('PATH', os.defpath)
    with model_api({'status': 'ok', 'voice_default': 'fixture', 'system': {}, 'devices': []}) as (port, hits):
        def socket_activated(selected):
            assert selected == port
            if metadata_unknown:
                raise ValueError('Incomplete listing')
            return True

        monkeypatch.setattr(_listener_metadata, 'socket_activated', socket_activated)
        assert runs._unmanaged(port, legacy_probe=True)['state'] == 'conflict'
        supervisor = runs.Runs(integration_profile / 'runs', default_port=port)
        monkeypatch.setattr(supervisor, '_describe', lambda _:
                            {'ActiveState': 'active', 'MainPID': str(os.getpid())})
        record = {'id': 'fixture', 'name': 'fixture', 'port': port, 'argv': ['/fixture']}
        assert not hits, 'unmanaged compatibility observation contacted the socket'
        assert supervisor._status(record)['state'] == 'conflict'

        monkeypatch.setattr(services, '_COMFY_PORT', port)
        monkeypatch.setattr(services, '_show', lambda _:
                            {'LoadState': 'loaded', 'ActiveState': 'active', 'MainPID': str(os.getpid())})
        assert services._comfyui()['actions'] == []

        launcher = integration_profile / 'fixture-launcher'
        launcher.touch(mode=0o700)
        spec = services.Spec('kokoro', launcher, port, launcher.with_suffix('.pid'))
        monkeypatch.setattr(services.Spec, 'worker_argv', lambda _: [str(launcher), str(launcher)])
        monkeypatch.setattr(services, '_verbs', lambda *args: {'start', 'stop', 'status'})
        monkeypatch.setattr(services, '_pid_record', lambda _: (os.getpid(), 0))
        monkeypatch.setattr(services, '_pid_state', lambda *args: 'worker')
        assert services._speech(spec)['state'] == 'conflict'
        assert not hits, 'a compatibility path contacted the socket'


def test_comfyui_cli_plan_apply_and_doctor_check_only_selected_recognized_server(integration_profile, monkeypatch, capsys):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings
    from lmdash.setup import cli

    monkeypatch.setattr(_listener_metadata, 'socket_activated', lambda port: False)
    project = integration_profile / 'ComfyUI'
    (project / 'comfy').mkdir(parents=True)
    (project / 'server.py').touch()
    with fixture_worker(project / 'main.py', {'system': {'private': 'fixture'}, 'devices': []}) as (port, hits):
        assert cli(['setup', 'preflight', '--json', '--comfyui-port', str(port)]) == 0
        assert json.loads(capsys.readouterr().out)['checks']['comfyui_port']['reason'] == 'port_in_use'
        assert cli(['setup', 'plan', '--json', '--comfyui-port', str(port)]) == 0
        receipt = json.loads(capsys.readouterr().out)['plan_id']
        assert not Settings.load().config_path.exists()
        assert cli(['setup', 'apply', '--json', receipt]) == 0
        capsys.readouterr()
        assert Settings.load().comfyui_port == port
        cli(['doctor', '--json'])
        assert json.loads(capsys.readouterr().out)['checks']['comfyui_port']['reason'] == 'endpoint_configured_not_checked'
        assert not select([hits], [], [], 0)[0]
        cli(['doctor', '--json', '--details', '--check-endpoint', 'comfyui'])
        output = capsys.readouterr().out
        check = json.loads(output)['checks']['comfyui_port']
        assert (check['status'], check['reason']) == ('reachable', 'metadata_verified')
        assert 'fixture' not in output and hits.readline().strip() == '/system_stats'


@pytest.mark.parametrize('legacy_port', [None, 24123])
def test_legacy_comfyui_cannot_be_replaced_by_browser_or_cli(integration_profile, monkeypatch, legacy_port):
    from lmdash import services
    from lmdash import __main__ as entrypoint
    from lmdash.settings import Settings
    from lmdash.setup import SetupChoices, plan
    from lmdash.supervisor import Supervisor

    original = '# saved before optional integrations\n'
    if legacy_port is not None:
        original += f'comfyui_port = {legacy_port}\n'
    path = Settings.load().config_path
    Settings.load().initialize()
    path.write_text(original)
    monkeypatch.setattr(entrypoint, 'LEGACY_OBSERVED_PORTS', ())
    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    props = dict(LoadState='loaded', ActiveState='inactive', SubState='dead', MainPID='0')
    monkeypatch.setattr(services, '_show', lambda _: props)
    legacy_control_port = spare_port()
    monkeypatch.setattr(services, '_COMFY_PORT', legacy_control_port)
    calls = []

    def systemctl(argv, *, timeout):
        calls.append(argv)
        props.update(ActiveState='active', SubState='running')
        return CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(services, '_command', systemctl)
    settings, client = integration_client()
    with client, listener() as (sock, port):
        row = client.post('/api/setup/integrations/comfyui/connect', json={'port': port}).json()
        assert row['reason'] == 'legacy_integration_preserved' and 'config.toml' in row['detail']
        assert plan(SetupChoices(comfyui_port=port)).checks['comfyui_port'].reason == 'legacy_integration_preserved'
        row = next(row for row in client.get('/api/status').json()['services'] if row['id'] == 'comfyui')
        assert row['actions'] == ['start'] and 'action_token' not in row
        ownership = settings.state / 'run.json'
        ownership.write_text(json.dumps({'id': 'a' * 32, 'owner': 'b' * 32, 'name': 'Fixture',
                                         'argv': ['/fixture'], 'port': legacy_control_port}))
        assert client.post('/api/services/comfyui/start', json={}).status_code == 409 and not calls
        ownership.unlink()
        assert client.post('/api/services/comfyui/start', json={}).json()['state'] == 'loading'
        assert calls == [['systemctl', '--user', 'start', 'comfyui.service']]
        assert not select([sock], [], [], 0)[0] and path.read_text() == original


def test_managed_comfyui_blocks_observe_only_connect_and_cli_even_at_same_port(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings
    from lmdash.setup import SetupChoices, plan

    with listener() as (sock, port):
        path = Settings.load().config_path
        Settings.load().initialize()
        original = f'version = 1\ncomfyui_port = {port}\ncomfyui_unit = "fixture.service"\n'
        path.write_text(original)
        _, client = integration_client()
        inspected = []
        monkeypatch.setattr(_listener_metadata, 'socket_activated', inspected.append)
        with client:
            for candidate in (port, spare_port()):
                row = client.post('/api/setup/integrations/comfyui/connect', json={'port': candidate}).json()
                assert row['reason'] == 'managed_port_change'
                assert plan(SetupChoices(comfyui_port=candidate)).checks['comfyui_port'].reason == 'managed_port_change'
        assert not inspected and not select([sock], [], [], 0)[0] and path.read_text() == original


def test_legacy_comfyui_can_explicitly_migrate_in_local_toml(integration_profile, monkeypatch):
    from lmdash import __main__ as entrypoint, services
    from lmdash.settings import Settings
    from lmdash.setup import SetupChoices, apply, plan

    path = Settings.load().config_path
    Settings.load().initialize()
    port = spare_port()
    path.write_text(f'comfyui_port = {port}\ncomfyui_observe_only = true\n')
    monkeypatch.setattr(entrypoint, 'LEGACY_OBSERVED_PORTS', ())
    monkeypatch.setattr(services, '_show', lambda _: {'LoadState': 'not-found'})
    _, client = integration_client()
    with client:
        row = next(row for row in client.get('/api/status').json()['services'] if row['id'] == 'comfyui')
        assert row['mode'] == 'observed' and not row['actions']
        assert client.post('/api/services/comfyui/start', json={}).status_code == 409
    new_port = spare_port()
    receipt = plan(SetupChoices(comfyui_port=new_port))
    assert receipt.plan_id is not None and apply(receipt.plan_id).status == 'ok'
    assert Settings.load().legacy and Settings.load().comfyui_port == new_port


def test_integration_never_checks_reserved_ports_from_browser_or_cli(integration_profile, monkeypatch):
    from lmdash import _listener_metadata
    from lmdash.settings import Settings
    from lmdash.setup import SetupChoices, doctor, plan, preflight

    with listener() as (dashboard, dash_port), listener() as (inference, llm_port), \
            listener() as (observed, observed_port), listener() as (speech, speech_port):
        reserved = [dashboard, inference, observed, speech]
        settings = Settings.load()
        settings.initialize()
        original = (f'version = 1\nport = {dash_port}\ninference_port = {llm_port}\n'
                    f'observe_llm_port = {observed_port}\nkokoro_port = {speech_port}\n')
        settings.config_path.write_text(original)
        _, client = integration_client()
        monkeypatch.setattr(_listener_metadata, 'socket_activated', lambda port: pytest.fail('reserved port inspected'))
        with client:
            for sock in reserved:
                port = sock.getsockname()[1]
                for action in ('test', 'connect'):
                    row = client.post(f'/api/setup/integrations/comfyui/{action}', json={'port': port}).json()
                    assert row['reason'] == 'port_conflicts_with_config' and row['mode'] == 'not_connected'
                assert plan(SetupChoices(comfyui_port=port)).checks['comfyui_port'].reason == 'port_conflicts_with_config'
                assert preflight(comfyui_port=port).checks['comfyui_port'].reason == 'port_conflicts_with_config'
            assert settings.config_path.read_text() == original
            settings.config_path.write_text(f'comfyui_port = {speech_port}\n' + original)
            check = doctor(check_endpoint='comfyui').checks['comfyui_port']
            assert check.reason == 'port_conflicts_with_config'
        assert not select(reserved, [], [], 0)[0]


@pytest.mark.parametrize(('active', 'reason'), [(True, 'port_conflicts_with_config'), (False, 'socket_activated')])
def test_setup_checks_port_only_after_exact_run_settlement(integration_profile, monkeypatch, active, reason):
    from lmdash import _listener_metadata, runs
    from lmdash.settings import Settings

    settings, client = integration_client()
    with client, listener() as (sock, port):
        record = {'id': 'a' * 32, 'owner': 'b' * 32, 'name': 'synthetic', 'port': port, 'argv': ['fixture']}
        (settings.state / 'run.json').write_text(json.dumps(record))
        inspected = []
        queried = []
        unit = runs._run_unit(settings.state.resolve(), record)

        def local_manager(args, *, timeout):
            assert args[0] == 'show' and args[-1] == unit
            queried.append(unit)
            props = dict(Id=unit, LoadState='loaded', ActiveState='active' if active else 'inactive',
                         MainPID='1234' if active else '0', Job='', Transient='yes', Description='LMDash ' + record['owner'])
            return CompletedProcess(args, 0, '\n'.join(f'{key}={value}' for key, value in props.items()), '')

        def socket_activated(selected):
            inspected.append(selected)
            return True  # Even after release, a socket-activated port must not receive traffic.

        monkeypatch.setattr(_listener_metadata, 'user_systemctl', local_manager)
        monkeypatch.setattr(_listener_metadata, 'socket_activated', socket_activated)
        row = client.post('/api/setup/integrations/comfyui/connect', json={'port': port}).json()
        assert row['reason'] == reason and queried == [unit]
        assert inspected == ([] if active else [port])
        assert not select([sock], [], [], 0)[0]
        assert Settings.load().comfyui_port is None


@pytest.mark.parametrize('operation', ['launch', 'restore'])
def test_run_publication_excludes_connect_and_cli_apply(integration_profile, monkeypatch, operation):
    from lmdash import _listener_metadata, runs
    from lmdash.__main__ import assemble
    from lmdash.adapters import LaunchSpec
    from lmdash.api import create_app
    from lmdash.settings import Settings
    from lmdash.setup import SetupChoices, apply, plan
    from lmdash.supervisor import Supervisor

    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor())
    settings = Settings.load()
    settings.initialize()
    with listener() as (_, dashboard), listener() as (_, inference), listener() as (_, port):
        settings.config_path.write_text(f'version = 1\nport = {dashboard}\ninference_port = {inference}\n')
    settings = Settings.load()
    backend = assemble(settings)
    runner = backend.runs
    receipt = plan(SetupChoices(comfyui_port=port))
    assert receipt.plan_id is not None
    original = settings.config_path.read_bytes()
    argv = [sys.executable, '-c', 'raise SystemExit("synthetic only")']
    old_id = 'a' * 32
    if operation == 'restore':
        runner._write({'id': old_id, 'owner': 'b' * 32, 'name': 'Failed', 'argv': argv,
                       'port': spare_port(), 'failure': 'synthetic',
                       'previous': {'configuration': {}, 'name': 'Fixture', 'port': port}})

    command_calls = []
    running = False
    job = ''

    def describe(record):
        if record['id'] != old_id and running:
            return {'ActiveState': 'active', 'LoadState': 'loaded', 'MainPID': '0', 'Job': job}
        return {'ActiveState': 'inactive', 'LoadState': 'not-found', 'Job': ''}

    def command(args, *, timeout=3):
        nonlocal running
        if args == ['systemd-run', '--help']:
            return CompletedProcess(args, 0, '--expand-environment=', '')
        if args[:3] == ['systemctl', '--user', 'show']:
            # Port claims inspect the unit from the persisted record, not the
            # in-process runner. Metadata reads must not stop the fake unit.
            record = runner._read()
            assert args[-1] == runner._unit(record)
            props = dict(Id=args[-1], Transient='yes', Description='LMDash ' + record['owner'], **describe(record))
            return CompletedProcess(args, 0, '\n'.join(f'{key}={value}' for key, value in props.items()), '')
        command_calls.append(args[0])
        running = args[0] == 'systemd-run'
        return CompletedProcess(args, 0, '', '')

    monkeypatch.setattr(runner, '_describe', describe)
    monkeypatch.setattr(runs, '_command', command)
    inspected = []
    monkeypatch.setattr(_listener_metadata, 'socket_activated', inspected.append)
    before_write, after_attempts = Barrier(2, timeout=5), Barrier(2, timeout=5)
    write = runner._write
    halted = False

    def publish(record):
        nonlocal halted
        if record['port'] == port and not halted:
            halted = True
            before_write.wait()
            after_attempts.wait()
        write(record)

    monkeypatch.setattr(runner, '_write', publish)
    app = create_app(backend=backend, port=settings.port, setup=backend.setup)
    with TestClient(app, base_url=f'http://127.0.0.1:{settings.port}', headers={'X-LMDash-Request': '1'}) as client, \
            ThreadPoolExecutor() as pool:
        if operation == 'launch':
            submitted = pool.submit(runner.launch, argv, 'Fixture', port)
        else:
            submitted = pool.submit(runner.restore, old_id, lambda *_: LaunchSpec('llama.cpp', argv, 'Fixture', port))
        before_write.wait()
        try:
            # A foreign listener only exists during the contested window. Do not even inspect it.
            with socket.socket() as foreign:
                foreign.bind(('127.0.0.1', port))
                foreign.listen()
                busy = client.post('/api/setup/integrations/comfyui/connect', json={'port': port}).json()
                assert busy['reason'] == 'config_busy'
                cli = subprocess.run([sys.executable, '-B', '-m', 'lmdash', 'setup', 'apply',
                                      receipt.plan_id, '--json'], capture_output=True, text=True, timeout=3)
                assert cli.returncode == 2 and json.loads(cli.stdout)['checks']['config']['reason'] == 'config_busy'
                assert not inspected and not select([foreign], [], [], 0)[0]
                assert settings.config_path.read_bytes() == original
        finally:
            after_attempts.wait()
        run = submitted.result(timeout=5)
        assert command_calls == ['systemd-run'] and run['managed']
        assert apply(receipt.plan_id).checks['comfyui_port'].reason == 'port_conflicts_with_config'
        assert client.post('/api/setup/integrations/comfyui/connect', json={'port': port}).json()['reason'] == 'port_conflicts_with_config'
        with pytest.raises(RuntimeError):
            runner.stop('not-the-run')
        job = '81'
        with pytest.raises(RuntimeError, match='unconfirmed'):
            runner.stop(run['run_id'])
        assert apply(receipt.plan_id).status == 'blocked'
        job = ''
        assert runner.stop(run['run_id'])['state'] == 'idle'
        assert apply(receipt.plan_id).status == 'ok'
        assert Settings.load().comfyui_port == port and command_calls == ['systemd-run', 'systemctl']
        with pytest.raises(ValueError, match='reserved'):
            runner.launch(argv, 'Fixture', port)
        assert not inspected


@pytest.mark.parametrize('config', (
    'kokoro_port = true', 'parakeet_port = "8765"', 'comfyui_port = 65536',
    'comfyui_unit = "example.service"', 'comfyui_port = 8188\ncomfyui_unit = "--foo.service"',
    'comfyui_observe_only = "true"', 'comfyui_observe_only = true',
    '[private_socket]\nsocket = "fixture.socket"\nworker = "lmdash.service"',
    '[private_socket]\nsocket = "fixture.socket"\nworker = "fixture.service"\nport = 10000',
))
def test_integration_settings_refuse_invalid_typed_values(integration_profile, config):
    from lmdash.settings import Settings

    settings = Settings.load()
    settings.initialize()
    settings.config_path.write_text('version = 1\n' + config + '\n')
    with pytest.raises(ValueError):
        Settings.load()


@pytest.mark.parametrize('operation', ['status', 'start', 'stop'])
def test_legacy_profile_without_source_socket_adapter(tmp_path, operation):
    # Import a fresh package with the same omission as the release bundle.
    # A second process keeps the shared test runner's source imports intact.
    stage = tmp_path / 'app'
    source = Path(__file__).resolve().parents[1] / 'lmdash'
    shutil.copytree(source, stage / 'lmdash', ignore=shutil.ignore_patterns('_legacy_higgs.py', '__pycache__'))
    env = private_profile(tmp_path)
    config = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
    config.parent.mkdir(parents=True, mode=0o700)
    with listener() as (_, dashboard), listener() as (_, inference):
        config.write_text(f'port = {dashboard}\ninference_port = {inference}\n')
    config.chmod(0o600)

    probe = subprocess.run([sys.executable, '-IB', '-c', '''
import importlib.util
from pathlib import Path
from subprocess import CompletedProcess
import sys

sys.path.insert(0, str(Path.cwd()))
from fastapi.testclient import TestClient
from lmdash import __main__ as entrypoint, services
from lmdash.api import create_app
from lmdash.settings import Settings
from lmdash.supervisor import Supervisor

assert Path(services.__file__).parent == Path.cwd() / 'lmdash'
assert importlib.util.find_spec('lmdash._legacy_higgs') is None
operation = sys.argv[1]
settings = Settings.load()
assert settings.legacy
Supervisor.detect = lambda: Supervisor(None)
entrypoint.LEGACY_OBSERVED_PORTS = ()
probes, dispatches = [], []

def show(unit):
    probes.append(unit)
    if unit == 'comfyui.service':
        return {'LoadState': 'not-found'}
    listening = unit == 'higgs-tts3.socket' and operation != 'start'
    return {'LoadState': 'loaded', 'ActiveState': 'active' if listening else 'inactive',
            'SubState': 'listening' if listening else 'dead'}

def command(argv, timeout):
    dispatches.append(argv)
    return CompletedProcess(argv, 1, '', 'Fixture refused dispatch')

services._show, services._command = show, command
backend = entrypoint.assemble(settings)
backend.gpu = lambda: []
backend.runs.status = lambda: {'state': 'idle'}
with TestClient(create_app(backend=backend, port=settings.port, setup=backend.setup),
                base_url=f'http://127.0.0.1:{settings.port}', headers={'X-LMDash-Request': '1'}) as client:
    if operation == 'status':
        response = client.get('/api/status')
        assert response.status_code == 200, response.text
        ids = [row['id'] for row in response.json()['services']]
        assert ids == ['parakeet', 'kokoro', 'comfyui'], ids
        assert probes == ['comfyui.service'], probes
    else:
        response = client.post(f'/api/services/higgs/{operation}', json={})
        assert not dispatches, dispatches
        assert not probes, probes
        assert response.status_code == 422, response.text
        assert response.json() == {'detail': 'Unknown service or action'}, response.text
''', operation], cwd=stage, env=env, capture_output=True, text=True, timeout=15)
    assert probe.returncode == 0, probe.stdout + probe.stderr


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
    def row():
        only_higgs, = speech.services(exclude=("parakeet", "kokoro", "comfyui"))
        return only_higgs

    assert row()["label"] == "Ready on demand"
    assert not changes
    assert speech.control("higgs", "stop")["state"] == "stopped"
    assert speech.control("higgs", "start")["label"] == "Ready on demand"
    assert changes == ["stop", "start"]
    active["higgs-tts3.service"] = ("active", "running")
    assert row()["label"] == "Worker active"


def test_comfyui_controls_only_its_user_unit_and_links_when_serving(monkeypatch):
    from lmdash import services as integrations

    unit = "comfyui.service"
    props = {"LoadState": "not-found", "ActiveState": "inactive", "MainPID": "0"}
    listeners = set()
    commands = []

    def show(name):
        if name in ("higgs-tts3.socket", "higgs-tts3.service"):
            return {"LoadState": "not-found"}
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
    assert "url" not in row() and row()["actions"] == []
    with pytest.raises(RuntimeError, match="not owned"):
        integrations.control("comfyui", "stop")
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
    actual = pidfile.stat()
    try:
        # A recycled PID can have the exact same argv and own the listener.
        os.utime(pidfile, (0, 0))
        assert speech._speech(spec)["actions"] == []
        with pytest.raises(RuntimeError):
            speech.control(service_id, "stop")
    finally:
        os.utime(pidfile, ns=(actual.st_atime_ns, actual.st_mtime_ns))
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


@pytest.fixture
def speech_lock_profile(tmp_path, monkeypatch):
    from lmdash import services

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('PATH', str(tmp_path / 'empty-bin'))
    for name in ('CONFIG', 'DATA', 'STATE'):
        monkeypatch.setenv(f'XDG_{name}_HOME', str(tmp_path / name.lower()))
    config = tmp_path / 'config/lmdash/config.toml'
    config.parent.mkdir(parents=True)
    config.write_text('')  # An existing legacy profile enables compatibility controls.
    monkeypatch.setattr(services, '_spec', lambda service:
                        services.Spec(service, tmp_path / 'launcher', spare_port(), tmp_path / 'pid'))
    monkeypatch.setattr(services, '_speech', lambda _: {'actions': [], 'detail': 'fixture stopped control'})
    return services


@pytest.mark.parametrize('kind', ['old-file', 'hardlink', 'symlink', 'writable', 'nonempty'])
def test_legacy_speech_control_only_tightens_a_safe_empty_old_lock(tmp_path, speech_lock_profile, kind):
    from lmdash.__main__ import assemble
    from lmdash.settings import Settings

    backend = assemble(Settings.load())
    lock = tmp_path / 'state/lmdash/kokoro.lock'
    target = tmp_path / 'unchanged'
    target.touch()
    target.chmod(0o644)
    if kind == 'symlink':
        lock.symlink_to(target)
    elif kind == 'hardlink':
        os.link(target, lock)
    else:
        lock.write_bytes(b'not a lock' if kind == 'nonempty' else b'')
        lock.chmod(0o664 if kind == 'writable' else 0o644)
    if kind != 'old-file':
        before = lock.lstat()
        with pytest.raises(RuntimeError, match='private regular lock'):
            backend.control('kokoro', 'stop')
        assert lock.lstat() == before
        assert target.stat().st_mode & 0o777 == 0o644
        return
    before = lock.stat()
    with pytest.raises(RuntimeError, match='fixture stopped control'):
        backend.control('kokoro', 'stop')
    after = lock.stat()
    assert (after.st_dev, after.st_ino, after.st_mode & 0o777) == (before.st_dev, before.st_ino, 0o600)


def test_assembled_speech_control_uses_validated_profile_state(tmp_path, monkeypatch, speech_lock_profile):
    from lmdash.__main__ import assemble
    from lmdash.settings import Settings

    settings = Settings.load()
    backend = assemble(settings)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'unrelated'))
    with pytest.raises(RuntimeError, match='fixture stopped control'):
        backend.control('kokoro', 'start')
    assert (settings.state / 'kokoro.lock').is_file()
    assert not (tmp_path / 'unrelated').exists()


@pytest.mark.parametrize('value', ['', 'relative'])
def test_compatibility_speech_control_uses_xdg_fallback(tmp_path, monkeypatch, speech_lock_profile, value):
    monkeypatch.setenv('XDG_STATE_HOME', value)
    with pytest.raises(RuntimeError, match='fixture stopped control'):
        speech_lock_profile.control('kokoro', 'start')
    assert (tmp_path / 'home/.local/state/lmdash/kokoro.lock').is_file()
    assert not (tmp_path / value / 'lmdash').exists()


def test_speech_lock_is_created_private_even_with_permissive_umask(tmp_path, speech_lock_profile):
    import stat

    old_mask = os.umask(0)
    try:
        with pytest.raises(RuntimeError, match='fixture stopped control'):
            speech_lock_profile.control('kokoro', 'start')
    finally:
        os.umask(old_mask)
    lock = tmp_path / 'state/lmdash/kokoro.lock'
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    assert stat.S_IMODE(lock.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize('kind', ['world-readable', 'symlink', 'fifo', 'directory'])
def test_speech_control_rejects_unsafe_existing_lock(tmp_path, speech_lock_profile, kind):
    import stat

    lock = tmp_path / 'state/lmdash/parakeet.lock'
    lock.parent.mkdir(parents=True, mode=0o700)
    if kind == 'world-readable':
        lock.touch()
        lock.chmod(0o644)
    elif kind == 'symlink':
        lock.symlink_to(tmp_path / 'never-create-me')
    elif kind == 'fifo':
        os.mkfifo(lock, 0o600)
    else:
        lock.mkdir(mode=0o700)
    before = lock.lstat()
    with pytest.raises(RuntimeError, match='private regular lock'):
        speech_lock_profile.control('parakeet', 'start')
    after = lock.lstat()
    assert (after.st_ino, stat.S_IMODE(after.st_mode)) == (before.st_ino, stat.S_IMODE(before.st_mode))
    assert not (tmp_path / 'never-create-me').exists()


@pytest.mark.parametrize('kind', ['state-directory', 'lock-file'])
def test_speech_state_rejects_symlink_escape_into_checkout(tmp_path, monkeypatch, speech_lock_profile, kind):
    from lmdash import settings

    checkout = tmp_path / 'synthetic-checkout'
    checkout.mkdir()
    monkeypatch.setattr(settings, 'CHECKOUT', checkout)
    state = tmp_path / 'state/lmdash'
    state.parent.mkdir()
    if kind == 'state-directory':
        state.symlink_to(checkout, target_is_directory=True)
    else:
        state.mkdir()
        (state / 'kokoro.lock').symlink_to(checkout / 'kokoro.lock')

    with pytest.raises(ValueError, match='outside the checkout'):
        speech_lock_profile.control('kokoro', 'start')
    with pytest.raises(ValueError, match='outside the checkout'):
        settings.Settings.load()
    assert not list(checkout.iterdir())
