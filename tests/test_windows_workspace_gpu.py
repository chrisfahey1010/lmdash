"""Portable contract tests; rendered log fixtures are based on b12359 source, not GPU acceptance."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from lmdash.engine import STARTER_VERSION
from test_windows_cpu_starter import FLAGS, Pair, ok, setup, workspace_request


DEVICE = 'AMD Radeon RX 7900 XTX'
DEVICES = f'Available devices:\n  Vulkan0: {DEVICE} (24560 MiB, 23120 MiB free)\n'
LOG_FLAGS = ('--verbosity', '--no-log-prefix', '--no-log-timestamps', '--log-colors')
GPU_FLAGS = (*FLAGS, '--fit', '--split-mode', '--list-devices', *LOG_FLAGS)
FULL = [f'llama_prepare_model_devices: using device Vulkan0 ({DEVICE}) (0000:03:00.0) - 23120 MiB free',
        'load_tensors: offloaded 25/25 layers to GPU',
        'load_tensors:      Vulkan0 model buffer size =  342.00 MiB']


@pytest.fixture
def gpu(setup, tmp_path):
    s = setup
    root = tmp_path / 'vulkan'
    root.mkdir()
    s.gpu_assets = Pair(root)
    s.gpu_assets.asset = SimpleNamespace(id='llama-vulkan', public=lambda: {'id': 'llama-vulkan'})
    s.config.gpu = s.gpu_assets
    s.runs.gpu = s.gpu_assets
    s.device_output = DEVICES
    s.gpu_flags = GPU_FLAGS
    base_probe = s.config.probe

    def probe(argv, cwd, *, timeout):
        if Path(argv[0]) != s.gpu_assets.engine_path:
            return base_probe(argv, cwd, timeout=timeout)
        if argv[-1] == '--list-devices':
            if isinstance(s.device_output, Exception):
                raise s.device_output
            return s.device_output
        return STARTER_VERSION if argv[-1] == '--version' else '\n'.join(s.gpu_flags)

    s.config.probe = probe
    return s


def verify(s):
    return ok(s.client.post('/api/setup/workspace/gpu/verify', json={}))['workspace']['gpu']


def gpu_request(s, **kwargs):
    request = workspace_request(s, **kwargs)
    request['options']['gpu_layers'] = 'all'
    return request


def launch(s, request, *, expected=None):
    preview = ok(s.client.post('/api/preview', json={key: value for key, value in request.items() if key != 'preset_id'}))
    return ok(s.client.post('/api/launch', json={**request, 'review_id': preview['review_id'],
                                                'expected_run_id': expected}))


def test_gpu_all_previews_and_launches_verified_vulkan_argv(gpu):
    s = gpu
    assert verify(s)['selected']['name'] == DEVICE
    assert not ok(s.client.get('/api/setup/status'))['starter']['engine_verified']
    request = gpu_request(s)
    preview = ok(s.client.post('/api/preview', json=request))
    argv = preview['argv']
    assert argv[0] == str(s.gpu_assets.engine_path)
    for flag, value in {'-ngl': 'all', '--fit': 'off', '--device': 'Vulkan0', '--split-mode': 'none',
                        '--host': '127.0.0.1', '--verbosity': '4', '--log-colors': 'off'}.items():
        assert argv[argv.index(flag) + 1] == value
    assert {'--no-mmproj', '--offline', '--no-log-prefix', '--no-log-timestamps'} <= set(argv)
    assert not {'--no-kv-offload', '--no-op-offload', 'none'} & set(argv[:argv.index('--split-mode')])
    assert not s.launches
    run = ok(s.client.post('/api/launch', json={**request, 'review_id': preview['review_id']}))
    assert run['mode'] == 'vulkan' and run['device'] == DEVICE
    actual, cwd, worker = s.launches[0]
    assert actual == argv and str(cwd) == preview['working_directory']
    worker.startup_lines = lambda: FULL
    ready = ok(s.client.get('/api/status'))['run']
    assert ready['state'] == 'ready' and ready['full_offload'] is True
    ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
    assert not worker.alive() and s.gpu_assets.held == 0


@pytest.mark.parametrize('missing', LOG_FLAGS)
def test_gpu_verification_requires_the_b12359_startup_log_contract(gpu, missing):
    gpu.gpu_flags = tuple(flag for flag in GPU_FLAGS if flag != missing)
    assert verify(gpu)['state'] == 'failed'
    assert gpu.client.post('/api/preview', json=gpu_request(gpu)).status_code == 409
    assert not gpu.launches


@pytest.mark.parametrize('reported', [
    [], FULL[:2], FULL[1:], [*FULL[:1], FULL[1].replace('25/25', '24/25'), FULL[2]],
    [FULL[0].replace(DEVICE, 'Other hardware'), *FULL[1:]],
    [*FULL[:2], FULL[2].replace('342.00', '0.00')],
    [*FULL, 'ggml_vulkan: device lost on Vulkan0'],
])
def test_gpu_run_never_reports_ready_without_full_hardware_offload(gpu, reported, monkeypatch):
    from lmdash import windows_runtime

    s = gpu
    verify(s)
    launch(s, gpu_request(s))
    worker = s.launches[-1][2]
    worker.startup_lines = lambda: reported
    assert ok(s.client.get('/api/status'))['run']['state'] != 'ready'
    assert worker.requests == []
    clock = windows_runtime.monotonic
    monkeypatch.setattr(windows_runtime, 'monotonic', lambda: clock() + 240)
    failed = ok(s.client.get('/api/status'))['run']
    assert failed['state'] == 'failed' and not failed['managed']
    assert 'smaller' in failed['detail'] and not worker.alive()


@pytest.mark.parametrize('reported,state', [
    ('Available devices:\n  (none)\n', 'no_device'),
    ('Available devices:\n  Vulkan0: llvmpipe (LLVM 21.0.0, 256 bits) (24560 MiB, 23120 MiB free)\n', 'no_device'),
    ('not a device list', 'failed'),
    (RuntimeError('native probe failed'), 'failed'),
    (FileNotFoundError('loader unavailable'), 'failed'),
])
def test_vulkan_setup_reports_no_device_and_failed_checks_separately(gpu, reported, state):
    gpu.device_output = reported
    assert verify(gpu)['state'] == state
    assert gpu.client.post('/api/preview', json=gpu_request(gpu)).status_code == 409
    assert not gpu.launches


def test_vulkan_selects_verified_device_and_denies_changed_hardware_before_dispatch(gpu):
    s = gpu
    s.device_output += '  Vulkan1: NVIDIA GeForce RTX 4090 (24500 MiB, 21710 MiB free)\n'
    status = verify(s)
    assert status['state'] == 'select_device' and len(status['devices']) == 2
    request = gpu_request(s)
    assert s.client.post('/api/preview', json=request).status_code == 409
    selected = status['devices'][1]
    result = ok(s.client.post('/api/setup/workspace/gpu/device', json={'device_id': selected['id']}))
    assert result['workspace']['gpu']['selected'] == selected
    preview = ok(s.client.post('/api/preview', json=request))
    assert 'Vulkan1' in preview['argv']
    s.device_output = s.device_output.replace('RTX 4090', 'RTX 4080')
    assert s.client.post('/api/launch', json={**request, 'review_id': preview['review_id']}).status_code == 409
    assert not s.launches
    assert ok(s.client.get('/api/setup/status'))['workspace']['gpu']['state'] == 'unchecked'


def test_gpu_presets_do_not_run_or_download_an_engine(gpu):
    s = gpu
    def unexpected(*args, **kwargs):
        pytest.fail('Passive path probed the engine')
    s.config.probe = unexpected
    request = gpu_request(s)
    path = '/api/presets/' + request['model_id']
    saved = ok(s.client.post(path, json={'name': 'GPU', 'options': request['options']}))['preset']
    assert saved['options']['gpu_layers'] == 'all'
    edited = ok(s.client.post(path + '/' + saved['id'], json={'options': {**request['options'], 'context': 4096}}))
    assert edited['preset']['options']['context'] == 4096
    assert ok(s.client.get(path))['presets'][-1]['options']['gpu_layers'] == 'all'
    assert s.client.post('/api/preview', json=request).status_code == 409
    for layers in ('1', 'auto', '00', 0):
        options = {**request['options'], 'gpu_layers': layers}
        assert s.client.post(path, json={'name': 'invalid', 'options': options}).status_code == 422
    assert not s.launches
