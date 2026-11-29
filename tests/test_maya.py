import json
import shlex
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from lmdash.adapters import EngineCatalog, LlamaCpp
from lmdash.api import create_app
from lmdash.library import Library
from lmdash.runs import Runs
from test_runs import until

MODEL_ID = 'maya:inkling-2-mini'


@pytest.fixture
def install(tmp_path):
    root = tmp_path / 'Maya install'
    for name in ('local', 'serve', '.venv/bin', 'build-ik2', 'ik2/tokenizer',
                 'build-vision-cpu/bin', 'models'):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / '.venv/bin/python').symlink_to(sys.executable)
    (root / 'VERSION').write_text('1.1.70\n')
    (root / 'serve/server.py').write_text('''import json, os, signal, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
signal.alarm(35)
with open(sys.argv[sys.argv.index('--config') + 1]) as f:
    cfg = json.load(f)
assert os.path.isfile(cfg['args'][1]), 'expected relative checkpoint from correct cwd'
context = int(cfg['args'][cfg['args'].index('--max-context') + 1])
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        value = (dict(status='ok', version='test', max_context=context, model=cfg['model_name'],
                      images='vision' in cfg, unloaded=False) if self.path == '/health'
                 else {'data':[{'id':cfg['model_name']}]})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())
HTTPServer(('127.0.0.1', int(sys.argv[sys.argv.index('--port') + 1])), Handler).serve_forever()
''')
    for name in ('build-ik2/maya-ik2', 'build-vision-cpu/bin/maya-vision',
                 'models/Inkling-2-Mini-UD-Q4_K_XL.gguf', 'models/mmproj-F32.gguf',
                 'models/mtp.safetensors', 'ik2/tokenizer/vocab.json'):
        (root / name).write_text('fixture')
        (root / name).chmod(0o700)
    plain = dict(backend='hip', exe='build-ik2/maya-ik2',
                 args=['--model', 'models/Inkling-2-Mini-UD-Q4_K_XL.gguf', '--max-context', '131072', '--chunk', '1024'],
                 env={'IK2_RESIDENT_ONLY': '1', 'IK2_KV': 'fp8', 'IK2_HOST': 'mmap'},
                 tokenizer='ik2/tokenizer', reasoning_effort='minimal', max_output_tokens=32768,
                 idle_unload_s=900, fit_max_tokens=True, model_name='inkling-2-mini', log='local/native.log',
                 vision={'exe': 'build-vision-cpu/bin/maya-vision', 'mmproj': 'models/mmproj-F32.gguf',
                         'model': 'models/Inkling-2-Mini-UD-Q4_K_XL.gguf', 'gpu': False, 'resident': True, 'max_tokens': 1024})
    (root / 'local/inkling-2-mini.json').write_text(json.dumps(plain))
    draft = {**plain, 'args': [*plain['args'], '--draft', 'models/mtp.safetensors'],
             'env': {**plain['env'], 'IK2_DRAFT_CTX': '8192', 'IK2_STATS': '1'}}
    (root / 'local/inkling-2-mini.dspark.json').write_text(json.dumps(draft))
    return root


def adapter(install, tmp_path):
    from lmdash.maya import Maya
    return Maya(install, config_dir=tmp_path / 'private state' / 'maya-configs')


def config(spec):
    return Path(spec.argv[spec.argv.index('--config') + 1])


@pytest.fixture
def api(install, tmp_path, spare_port, monkeypatch):
    from lmdash import runs as runtime

    maya = adapter(install, tmp_path)
    library = Library(tmp_path / 'catalog.sqlite3', tmp_path)
    # Use real transient test units, but never consult the workstation's model endpoints or units.
    with socket.socket() as standalone:
        standalone.bind(('127.0.0.1', 0))
        standalone_port = standalone.getsockname()[1]
    # The stand-in port is unoccupied; holding a bound fixture socket would
    # itself be a conflict, even if that socket did not listen.
    monkeypatch.setattr(runtime, 'MAYA_PORT', standalone_port)
    monkeypatch.setattr(runtime, 'STANDALONE_UNITS', ('lmdash-test-maya-standalone.service',))
    runs = Runs(tmp_path / 'private state', default_port=spare_port)
    engines = EngineCatalog(LlamaCpp(library, Path('/nonexistent'), probe=lambda _: {'available': False}), maya)
    backend = SimpleNamespace(root=tmp_path, library=library, engines=engines, runs=runs,
                              services=lambda: [], gpu=lambda: None)
    with TestClient(create_app(backend=backend, port=7878), base_url='http://127.0.0.1:7878',
                    headers={'X-LMDash-Request': '1'}) as client:
        yield client, backend


@pytest.fixture
def spare_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_maya_api_launch_uses_preview_workdir_and_owns_the_endpoint(api, spare_port):
    if subprocess.run(['systemctl', '--user', 'show', '-p', 'Version'], capture_output=True).returncode:
        pytest.skip('needs live systemd --user')
    client, backend = api
    [model] = client.get('/api/library').json()['models']
    body = dict(model_id=MODEL_ID, options={'revision': model['revision'], 'port': spare_port,
                                          'context': 8192, 'vision': False, 'profile': 'dspark'})
    preview = client.post('/api/preview', json=body).json()
    assert shlex.split(preview['command']) == [
        'cd', preview['working_directory'], '&&', *preview['argv'],
    ]
    assert preview['settings']['max_output_tokens'] == 8192
    started = client.post('/api/launch', json=body)
    assert started.is_success, started.text
    run_id = started.json()['run_id']
    try:
        # Recover from a fresh supervisor using only persisted ownership.
        backend.runs = Runs(backend.runs.state_dir, default_port=spare_port)
        until(lambda: client.get('/api/status').json()['run']['state'] == 'ready')
        run = client.get('/api/status').json()['run']
        assert run['run_id'] == run_id and run['managed'] and run['engine'] == 'maya'
        assert run['configuration'] == body
        unit = backend.runs._unit({'id': run_id})
        props = subprocess.check_output(['systemctl', '--user', 'show', unit,
                                         '-p', 'WorkingDirectory,MemoryMax,MemorySwapMax,MainPID'], text=True)
        parsed = dict(row.split('=', 1) for row in props.splitlines())
        assert parsed['WorkingDirectory'] == preview['working_directory']
        assert int(parsed['MemoryMax']) == 12 * 1024**3 and parsed['MemorySwapMax'] == '0'
        assert Path('/proc', parsed['MainPID'], 'cmdline').read_bytes().decode().split('\0')[:-1] == preview['argv']
        unrelated = client.post('/api/stop', json={'expected_run_id': 'wrong-id'})
        assert unrelated.status_code == 409
    finally:
        assert client.post('/api/stop', json={'expected_run_id': run_id}).json()['state'] == 'idle'


def test_maya_presets_save_overrides_without_pinning_the_installation(api, install):
    client, _ = api
    [model] = client.get('/api/library').json()['models']
    path = f'/api/presets/{MODEL_ID}'
    overrides = {'context': 16384, 'vision': False, 'max_output_tokens': 4096,
                 'kv': 'fp8-global', 'reasoning_effort': 'low', 'idle_unload_s': 0, 'port': 8102}
    options = {'revision': model['revision'], **overrides}
    response = client.post(path, json={'name': 'Inkling Daily', 'options': options})
    assert response.is_success, response.text
    saved = response.json()['preset']
    assert saved['model_id'] == MODEL_ID and saved['options'] == overrides
    assert client.post(path, json={'name': 'inkling daily', 'options': options}).status_code == 409
    updated = {**options, 'profile': 'dspark'}
    assert client.post(f"{path}/{saved['id']}", json={'options': updated}).is_success
    assert client.get(path).json()['presets'] == [{**saved, 'options': {**overrides, 'profile': 'dspark'}}]

    # A native edit invalidates the old draft/launch but does not erase named presets.
    native = install / 'local/inkling-2-mini.json'
    native.write_text(native.read_text() + '\n')
    stale = client.post('/api/launch', json={'model_id': MODEL_ID, 'options': updated})
    assert stale.status_code == 422 and 'changed' in stale.json()['detail']
    assert client.get(path).json()['presets'][0]['id'] == saved['id']


def test_maya_launch_refuses_an_activating_standalone_unit_before_it_listens(api, spare_port, monkeypatch):
    from lmdash import runs

    if subprocess.run(['systemctl', '--user', 'show', '-p', 'Version'], capture_output=True).returncode:
        pytest.skip('needs live systemd --user')
    client, backend = api
    real_show = runs._show
    monkeypatch.setattr(runs, '_show', lambda unit: (
        {'ActiveState': 'activating'} if unit in runs.STANDALONE_UNITS else real_show(unit)))
    [model] = client.get('/api/library').json()['models']
    result = client.post('/api/launch', json={'model_id': MODEL_ID,
                         'options': {'revision': model['revision'], 'port': spare_port}})
    assert result.status_code == 409 and 'Standalone Maya' in result.json()['detail']
    assert backend.runs.status()['run_id'] is None


@pytest.mark.parametrize('bad', [
    {'context': True}, {'context': 131073}, {'port': 7878}, {'vision': 'off'}, {'api_key': 'secret'},
    {'reasoning_effort': 'auto'}, {'kv': 'q4'}, {'idle_unload_s': -1}, {'profile': 'custom'},
    {'context': 1024, 'max_output_tokens': 1025},
])
def test_maya_preview_rejects_invalid_or_unowned_settings(api, bad):
    client, _ = api
    [model] = client.get('/api/library').json()['models']
    result = client.post('/api/preview', json={'model_id': MODEL_ID, 'options': {'revision': model['revision'], **bad}})
    assert result.status_code == 422, result.text


def test_missing_drafter_does_not_disable_plain_maya(install, tmp_path):
    (install / 'models/mtp.safetensors').unlink()
    maya = adapter(install, tmp_path)
    [model] = maya.models()
    assert model['available'] and set(model['profiles']) == {'plain'}
    with pytest.raises(ValueError, match='DSpark'):
        maya.spec(model, {'revision': model['revision'], 'profile': 'dspark'})


def test_detect_inkling_and_preview_the_vision_enabled_plain_defaults(install, tmp_path):
    maya = adapter(install, tmp_path)
    assert maya.describe() == {'available': True, 'version': '1.1.70'}
    [model] = maya.models()
    assert (model['id'], model['engine'], model['name']) == (MODEL_ID, 'maya', 'Inkling 2 Mini')
    assert model['available']
    assert set(model['profiles']) == {'plain', 'dspark'}
    spec = maya.spec(model, {'revision': model['revision']})
    assert spec.cwd == install
    assert spec.port == 8080 and spec.model_name == 'inkling-2-mini'
    assert spec.argv == [str(install / '.venv/bin/python'), '-m', 'serve.server', '--engine', 'maya',
                         '--config', str(config(spec)), '--host', '127.0.0.1', '--port', '8080']
    assert spec.settings == model['profiles']['plain'] == {
        'profile': 'plain', 'context': 131072, 'kv': 'fp8', 'reasoning_effort': 'minimal',
        'max_output_tokens': 32768, 'vision': True, 'idle_unload_s': 900, 'port': 8080,
    }
    native = json.loads((install / 'local/inkling-2-mini.json').read_text())
    generated = json.loads(config(spec).read_text())
    assert generated['vision'] == native['vision'] and generated['args'] == native['args']
    assert generated['tokenizer'] == native['tokenizer'] and generated['fit_max_tokens'] is True
    assert generated['env'] | native['env'] == generated['env']
    assert Path(generated['log']).parent == config(spec).parent
    assert config(spec).stat().st_mode & 0o077 == 0
    assert config(maya.spec(model, {'revision': model['revision']})) == config(spec)
