"""Exercise the native Strata CLI boundary without downloading or loading weights."""
import json
import shlex
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


PROFILE = 'launch-flash-next-iq2_xs-128k-q4'
MODEL = 'qwen3.8-flash-next-iq2_xs'


@pytest.fixture
def strata_cli(tmp_path):
    config = tmp_path / 'prepared config.json'
    config.write_text(json.dumps({'model_name': MODEL, 'port': 8090, 'args': ['--max-context', '131072', '--kv', 'q4_0']}))
    binary = tmp_path / 'fake strata'
    binary.write_text(f'#!{sys.executable}\n' + f'''
import json, sys
from pathlib import Path
args = sys.argv[1:]
profile = {PROFILE!r}
source = Path({str(config)!r})
cfg = json.loads(source.read_text())
if args == ['--version']:
    print('strata test')
    sys.exit(0)
if args[:2] == ['profile', 'list']:
    rows = {{'profiles': [{{'id': profile, 'revision': 'native-fingerprint', 'source_config': str(source)}}]}}
elif args[0] == 'launch':
    assert args[1:3] == ['--model-path', str(source.parent / 'trial.gguf')]
    assert '--plan' in args and '--access' in args and 'local' in args
    assert '--yes' not in args and '--restart' not in args
    print(json.dumps(dict(schema_version=1, ok=False, error={{'code':5, 'message':'this model type is not supported by the Strata engine'}})))
    sys.exit(5)
elif args[0] == 'doctor':
    ref = args[args.index('--profile') + 1]
    cfg = cfg if ref == profile else json.loads(Path(ref).read_text())
    rows = {{'report': {{'ok': not cfg.get('missing', False)}}}}
elif args[0] == 'serve' and '--plan' in args:
    native = args[args.index('--profile') + 1] == profile
    ref = source if native else Path(args[args.index('--profile') + 1])
    cfg = json.loads(ref.read_text())
    assert args[args.index('--host') + 1] == '127.0.0.1'
    assert '--offline' in args
    def flag(name, default):
        return int(args[args.index(name) + 1]) if name in args else default
    rows = {{'plan': {{'profile': profile if native else None, 'profile_revision': 'native-fingerprint' if native else None,
                       'source_config': str(ref), 'model_name': cfg['model_name'],
                       'effective': {{'port': flag('--port', cfg['port']), 'host': '127.0.0.1',
                                      'parallel': flag('--parallel', cfg.get('parallel', 1)), 'offline': True}},
                       'engine_argv': cfg['args'] + cfg.get('user_args', []) + ([] if cfg.get('drafting') == 'off' else ['--draft', 'dflash2'])}}}}
elif args[0] == 'serve':
    import signal
    from http.server import BaseHTTPRequestHandler, HTTPServer
    signal.alarm(40)
    if cfg.get('fail'):
        print('fixture Strata start failed', flush=True)
        sys.exit(12)
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            namefile = source.with_suffix('.served')
            model_id = namefile.read_text() if namefile.exists() else cfg['model_name']
            health = {{'status': 'ok', 'service': 'strata', 'model': model_id,
                       'loaded': source.with_suffix('.loaded').exists()}}
            result = health if self.path == '/health' else {{'data': [{{'id': model_id}}]}}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(result).encode())
    HTTPServer(('127.0.0.1', int(args[args.index('--port') + 1])), Handler).serve_forever()
    sys.exit(0)
else:
    sys.exit(4)
print(json.dumps(dict(schema_version=1, ok=True, **rows)))
''')
    binary.chmod(0o755)
    return binary, config


@pytest.fixture
def client(tmp_path, strata_cli):
    from lmdash.adapters import EngineCatalog, LlamaCpp
    from lmdash.api import create_app
    from lmdash.library import Library
    from lmdash.strata import Strata

    library = Library(tmp_path / 'lmdash.sqlite', tmp_path / 'models')
    backend = SimpleNamespace(
        library=library, root=library.root,
        engines=EngineCatalog(LlamaCpp(library, tmp_path / 'no llama'), Strata(strata_cli[0], config_dir=tmp_path / 'configs')),
    )
    app = create_app(backend=backend, port=7878)
    app.state.fixture_backend = backend
    return TestClient(app, base_url='http://127.0.0.1:7878', headers={'X-LMDash-Request': '1'})


def select(client):
    [model] = client.get('/api/library').json()['models']
    return model, {'model_id': model['id'], 'options': {'revision': model['revision']}}


def test_checks_strata_compatibility_for_the_selected_exact_gguf_without_launching(client, strata_cli):
    from test_library import gguf

    path = gguf(strata_cli[1].parent / 'trial.gguf')
    added = client.post('/api/library/add', json={'path': str(path)})
    assert added.is_success
    entries = client.get('/api/library').json()['model_entries']
    [entry] = [entry for entry in entries if entry.get('gguf_path') == str(path)]
    result = client.post(f"/api/library/{entry['id']}/strata-check", json={})
    assert result.is_success, result.text
    assert result.json()['status'] == 'unsupported'
    assert not hasattr(client.app.state.fixture_backend, 'runs')


def test_native_profile_can_be_previewed_without_llama_or_catalog_writes(client, strata_cli):
    model, body = select(client)
    assert model['engine'] == 'strata'
    assert model['profile'] == PROFILE
    assert model['name'] == MODEL
    assert model['available']
    assert client.get('/api/library').json()['engines']['llama.cpp']['available'] is False
    preview = client.post('/api/preview', json=body)
    assert preview.is_success, preview.text
    spec = preview.json()
    assert spec['engine'] == 'strata'
    assert spec['port'] == 8080 and spec['model_name'] == MODEL
    assert spec['settings'] == {'context': 131072, 'kv': 'q4_0', 'parallel': 1, 'drafting': 'dflash2',
                                'vram_reserve_mib': None, 'conversation_cache_mib': None}
    assert spec['argv'] == shlex.split(spec['command'])
    assert spec['argv'][:4] == [str(strata_cli[0]), 'serve', '--profile', PROFILE]
    assert '--offline' in spec['argv']
    for forbidden in ('launch', '--plan', '--restart', '--alias', '--api-key'):
        assert forbidden not in spec['argv']
    assert client.post('/api/library/scan', json={}).is_success
    assert select(client)[0] == model


def change(config, **values):
    config.write_text(json.dumps({**json.loads(config.read_text()), **values}))


def test_strata_overrides_use_private_copy_and_keep_native_profile_unchanged(client, strata_cli):
    from pathlib import Path

    _, source = strata_cli
    change(source, env={'HSA_USERPTR_FOR_PAGED_MEM': '0'}, user_args=['--native-choice', 'kept', '--kv', 'q4_0'])
    original = source.read_bytes()
    _, body = select(client)
    body['options'].update(context=65536, kv='int8', parallel=2, drafting='off', vram_reserve_mib=3072,
                           conversation_cache_mib=512, port=18081)
    response = client.post('/api/preview', json=body)
    assert response.is_success, response.text
    spec = response.json()
    assert spec['port'] == 18081
    assert spec['settings'] == {'context': 65536, 'kv': 'int8', 'parallel': 2, 'drafting': 'off',
                                'vram_reserve_mib': 3072, 'conversation_cache_mib': 512}
    cfg = Path(spec['argv'][spec['argv'].index('--profile') + 1])
    assert cfg != source and (cfg.stat().st_mode & 0o777) == 0o600
    cloned = json.loads(cfg.read_text())
    assert cloned['env'] == {'HSA_USERPTR_FOR_PAGED_MEM': '0'}
    assert '--native-choice' in cloned['user_args']
    assert source.read_bytes() == original
    assert client.post('/api/preview', json=body).json() == spec


def test_strata_presets_save_only_overrides_and_update_by_id(client, strata_cli):
    model, body = select(client)
    path = '/api/presets/' + model['id']
    assert client.get(path).json() == {'presets': []}
    initial = {**body['options'], 'context': 65536, 'kv': 'int8'}
    created = client.post(path, json={'name': 'Local profile', 'options': initial})
    assert created.is_success, created.text
    saved = created.json()['preset']
    assert saved['options'] == {'context': 65536, 'kv': 'int8'}
    assert client.post(path, json={'name': 'Local profile', 'options': initial}).status_code == 409
    change(strata_cli[1], port=8092)
    assert client.post(path + '/' + saved['id'], json={'options': initial}).status_code == 422
    _, fresh = select(client)
    updated = client.post(path + '/' + saved['id'], json={'options': {**fresh['options'], 'context': 32768}})
    assert updated.is_success, updated.text
    assert client.get(path).json()['presets'] == [{**saved, 'options': {'context': 32768}}]


def test_strata_launch_waits_for_loaded_and_model_id_and_recovers_after_restart(
    client, strata_cli, tmp_path
):
    import socket
    import subprocess
    from lmdash.runs import Runs
    from test_runs import port_listens, until

    if subprocess.run(['systemctl', '--user', 'show', '-p', 'Version'], capture_output=True).returncode:
        pytest.skip('needs live systemd --user')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    _, config = strata_cli
    change(config, port=port)
    _, body = select(client)
    body['options']['port'] = port
    backend = client.app.state.fixture_backend
    runs = backend.runs = Runs(tmp_path / 'state', default_port=port)
    launched = client.post('/api/launch', json={**body, 'preset_id': None})
    assert launched.is_success, launched.text
    run = launched.json()
    try:
        assert run['engine'] == 'strata'
        until(lambda: port_listens(port))
        assert runs.status()['state'] == 'loading'
        config.with_suffix('.served').write_text('foreign-model')
        config.with_suffix('.loaded').touch()
        until(lambda: runs.status()['state'] == 'conflict')
        config.with_suffix('.served').unlink()
        reopened = Runs(runs.state_dir, default_port=port)
        until(lambda: reopened.status()['state'] == 'ready')
        assert reopened.status()['run_id'] == run['run_id']
        (unit,) = subprocess.check_output(
            ['systemctl', '--user', 'show', '--value', '-p', 'Id', runs._unit(runs._read())], text=True
        ).splitlines()
        properties = subprocess.check_output(
            ['systemctl', '--user', 'show', '-p', 'MemoryMax,MemorySwapMax,TimeoutStopUSec', unit], text=True
        )
        assert 'MemoryMax=infinity' not in properties
        assert 'MemorySwapMax=0' in properties
        assert 'TimeoutStopUSec=45s' in properties
    finally:
        assert runs.stop(run['run_id'])['state'] == 'idle'
        assert not port_listens(port)


@pytest.mark.parametrize('changed_config, detail', [
    ({'missing': True}, 'components failed validation'),
    ({'api_key': 'secret-fixture-value'}, 'requires a Strata profile without'),
])
def test_strata_does_not_offer_unlaunchable_profiles(client, strata_cli, changed_config, detail):
    _, config = strata_cli
    change(config, **changed_config)
    _, body = select(client)
    response = client.post('/api/preview', json=body)
    assert response.status_code == 422
    assert detail in response.text
    assert 'secret-fixture-value' not in response.text and 'secret-fixture-value' not in client.get('/api/library').text


def test_strata_stale_revision_and_foreign_options_are_rejected(client, strata_cli):
    _, body = select(client)
    invalid = {**body, 'options': {**body['options'], 'host': '0.0.0.0'}}
    assert client.post('/api/preview', json=invalid).status_code == 422
    reserved = {**body, 'options': {**body['options'], 'port': 7878}}
    assert 'cannot be the dashboard port' in client.post('/api/preview', json=reserved).text
    change(strata_cli[1], model_name='changed-model')
    stale = client.post('/api/launch', json=body)
    assert stale.status_code == 422 and 'profile changed' in stale.text
    assert client.post('/api/presets/' + body['model_id'], json={'name': 'Custom', 'options': {}}).status_code == 422


def test_external_strata_listener_is_observe_only(client, strata_cli, tmp_path):
    import subprocess
    from lmdash.runs import Runs
    from test_runs import port_listens, until
    import socket

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    _, config = strata_cli
    change(config, port=port)
    _, body = select(client)
    body['options']['port'] = port
    backend = client.app.state.fixture_backend
    # Keep the observed-port fallback exercised without inspecting the live dashboard's API port.
    with socket.socket() as primary:
        primary.bind(('127.0.0.1', 0))
        default_port = primary.getsockname()[1]
    backend.runs = Runs(tmp_path / 'state', default_port=default_port, observed_ports=(port,))
    command = client.post('/api/preview', json=body).json()['argv']
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as foreign:
        try:
            until(lambda: port_listens(port))
            run = backend.runs.status()
            assert (run['state'], run['engine'], run['managed'], run['run_id']) == ('external', 'strata', False, None)
            assert client.post('/api/launch', json=body).status_code == 409
            assert client.post('/api/stop', json={'expected_run_id': 'external'}).status_code == 409
            assert foreign.poll() is None
        finally:
            foreign.terminate()


def test_failed_llama_replacement_can_restore_exact_strata_profile(client, strata_cli, tmp_path):
    import socket
    import subprocess
    from lmdash.adapters import LlamaCpp
    from lmdash.runs import Runs
    from test_runs import until

    if subprocess.run(['systemctl', '--user', 'show', '-p', 'Version'], capture_output=True).returncode:
        pytest.skip('needs live systemd --user')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    _, config = strata_cli
    change(config, port=port)
    original = config.read_bytes()
    config.with_suffix('.loaded').touch()
    _, body = select(client)
    body['options']['port'] = port
    backend = client.app.state.fixture_backend
    runs = backend.runs = Runs(tmp_path / 'state', default_port=port)
    backend.engines.engines['llama.cpp'] = LlamaCpp(
        SimpleNamespace(models=lambda: [{'id': 'replacement'}]), sys.executable,
        build=lambda binary, model, opts: [binary, '-c', 'raise SystemExit(12)', '--alias', 'broken'],
    )
    start = client.post('/api/launch', json=body)
    assert start.is_success, start.text
    first = start.json()['run_id']
    try:
        until(lambda: runs.status()['state'] == 'ready')
        replacement = {'model_id': 'replacement', 'options': {'port': port}}
        assert client.post('/api/launch', json=replacement).status_code == 409
        second = client.post('/api/launch', json={**replacement, 'expected_run_id': first})
        assert second.is_success, second.text
        failed = second.json()['run_id']
        until(lambda: runs.status()['state'] == 'failed')
        assert runs.status()['previous'] == {'name': MODEL, 'port': port, 'engine': 'strata'}
        # Pre-shared-port records carry the selected profile revision, but no port in options.
        record = runs._read()
        assert record is not None
        record['previous']['configuration']['options'].pop('port')
        runs._write(record)
        change(config, args=['--max-context', '2048'])
        restore = {'expected_run_id': failed}
        assert client.post('/api/restore', json=restore).status_code == 422
        assert runs.status()['run_id'] == failed
        config.write_bytes(original)
        third = client.post('/api/restore', json=restore)
        assert third.is_success, third.text
        until(lambda: runs.status()['state'] == 'ready')
        assert third.json()['run_id'] not in (first, failed)
        assert runs.status()['port'] == port
        assert runs.status()['configuration'] == record['previous']['configuration']
    finally:
        if (run := runs.status())['managed']:
            runs.stop(run['run_id'])
