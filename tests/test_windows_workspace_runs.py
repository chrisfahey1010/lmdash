"""Portable launch reservation, Switch, and Restore contracts."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from test_windows_cpu_starter import Worker, free_port, ok, prepare, setup, workspace_request
from test_windows_workspace_gpu import DEVICE, FULL, gpu, gpu_request, launch, verify


def start_cpu(s, **kwargs):
    ok(s.client.post('/api/setup/starter/engine', json={}))
    request = workspace_request(s, **kwargs)
    return request, launch(s, request)


def switch(s, request, expected):
    preview = ok(s.client.post('/api/preview', json=request))
    return s.client.post('/api/launch', json={**request, 'review_id': preview['review_id'], 'expected_run_id': expected})


def test_windows_workspace_switch_validates_before_stopping_current_run(gpu):
    s = gpu
    _, old = start_cpu(s)
    old_worker = s.launches[-1][2]
    candidate = gpu_request(s, filename='Second & λ.gguf')
    assert s.client.post('/api/preview', json=candidate).status_code == 409
    verify(s)
    preview = ok(s.client.post('/api/preview', json=candidate))
    payload = {**candidate, 'review_id': preview['review_id'], 'expected_run_id': old['run_id']}
    s.device_output = s.device_output.replace(DEVICE, 'NVIDIA GeForce RTX 4080')
    assert s.client.post('/api/launch', json=payload).status_code == 409
    assert old_worker.alive() and len(s.launches) == 1
    assert old_worker.requests == []


def test_windows_workspace_switches_cpu_vulkan_vulkan_cpu(gpu):
    s = gpu
    request, old = start_cpu(s)
    verify(s)
    target = gpu_request(s, filename='Second model.gguf')
    second = ok(switch(s, target, old['run_id']))
    assert second['port'] == old['port'] and second['mode'] == 'vulkan'
    assert not s.launches[-2][2].alive()
    s.launches[-1][2].startup_lines = lambda: FULL
    assert ok(s.client.get('/api/status'))['run']['state'] == 'ready'
    request['options']['port'] = free_port()
    request['options']['gpu_layers'] = 'all'
    third = ok(switch(s, request, second['run_id']))
    assert third['mode'] == 'vulkan' and third['configuration']['options'] == request['options']
    assert not s.launches[-2][2].alive()
    target['options'].update(gpu_layers='0', port=free_port())
    fourth = ok(switch(s, target, third['run_id']))
    assert fourth['mode'] == 'cpu' and 'device' not in fourth
    assert not s.launches[-2][2].alive()


def test_switch_rejects_foreign_port_and_stale_or_concurrent_requests(setup):
    s = setup
    _, old = start_cpu(s)
    worker = s.launches[0][2]
    foreign = Worker(0)
    candidate = workspace_request(s, filename='switch.gguf')
    try:
        candidate['options']['port'] = foreign.port
        denied = switch(s, candidate, old['run_id'])
        assert denied.status_code == 409 and foreign.accepts == 0 and worker.alive()
    finally:
        foreign.stop()
    candidate['options']['port'] = free_port()
    assert switch(s, candidate, 'f' * 32).status_code == 409 and worker.alive()
    assert switch(s, candidate, None).status_code == 409 and worker.alive()
    in_stop, release = Event(), Event()
    old_stop = worker.stop

    def slow_stop():
        in_stop.set()
        assert release.wait(10)
        old_stop()

    worker.stop = slow_stop
    with ThreadPoolExecutor(max_workers=1) as threads:
        first = threads.submit(switch, s, candidate, old['run_id'])
        try:
            assert in_stop.wait(3)
            assert switch(s, candidate, old['run_id']).status_code == 409
            assert len(s.launches) == 1
        finally:
            release.set()
        current = ok(first.result(timeout=5))
    assert current['run_id'] != old['run_id']
    assert switch(s, candidate, old['run_id']).status_code == 409 and len(s.launches) == 2


def test_windows_workspace_requires_starter_stop(setup):
    s = setup
    starter, _ = prepare(s)
    old = ok(s.client.post('/api/launch', json=starter))
    candidate = workspace_request(s)
    for expected in (None, old['run_id']):
        response = switch(s, candidate, expected)
        assert response.status_code == 409 and 'starter' in response.json()['detail'].lower()
    assert s.launches[0][2].alive()


def fail_next_launch(s):
    previous = s.runs._launch
    def fail(*_args):
        s.runs._launch = previous
        raise OSError('deterministic native startup rejection')
    s.runs._launch = fail


def test_windows_workspace_failed_switch_restores_previous_spec_and_port(setup):
    s = setup
    ok(s.client.post('/api/setup/starter/engine', json={}))
    request = workspace_request(s)
    path = '/api/presets/' + request['model_id']
    saved = ok(s.client.post(path, json={'name': 'Original', 'options': request['options']}))['preset']
    del request['options']['port']
    request['preset_id'] = saved['id']
    old = launch(s, request)
    old_argv = s.launches[0][0]
    target = workspace_request(s, filename='Broken replacement.gguf')
    target['options']['port'] = free_port()
    fail_next_launch(s)
    failed = ok(switch(s, target, old['run_id']))
    assert failed['state'] == 'failed' and not failed['managed']
    assert failed['previous']['port'] == s.port and not s.launches[0][2].alive()
    assert failed['previous']['mode'] == 'cpu' and 'device' not in failed['previous']
    s.config.default_port = free_port()
    token = {'expected_run_id': failed['run_id']}
    assert s.client.post('/api/restore', json={'expected_run_id': old['run_id']}).status_code == 409
    restored = ok(s.client.post('/api/restore', json=token))
    assert restored['run_id'] not in (old['run_id'], failed['run_id']) and restored['port'] == s.port
    assert restored['configuration']['preset_id'] == saved['id'] and s.launches[-1][0] == old_argv
    assert saved in ok(s.client.get(path))['presets']
    assert s.client.post('/api/restore', json=token).status_code == 409


def test_failed_switch_restores_exact_vulkan_device_mode_and_port(gpu):
    s = gpu
    verify(s)
    old = launch(s, gpu_request(s))
    old_argv = s.launches[0][0]
    ok(s.client.post('/api/setup/starter/engine', json={}))
    target = workspace_request(s, filename='Failed CPU.gguf')
    target['options']['port'] = free_port()
    fail_next_launch(s)
    failed = ok(switch(s, target, old['run_id']))
    assert failed['previous'] == {'name': old['name'], 'port': s.port, 'engine': 'llama.cpp',
                                  'mode': 'vulkan', 'device': DEVICE}
    restored = ok(s.client.post('/api/restore', json={'expected_run_id': failed['run_id']}))
    assert restored['run_id'] not in (old['run_id'], failed['run_id'])
    assert restored['mode'] == 'vulkan' and restored['device'] == DEVICE and restored['port'] == s.port
    assert s.launches[-1][0] == old_argv


def test_failed_workspace_run_keeps_the_final_drained_diagnostics(setup):
    s = setup
    _, old = start_cpu(s)
    worker = s.launches[-1][2]
    stop = worker.stop
    visible = []
    worker.log_lines = lambda: visible.copy()

    def settle():
        stop()
        visible.append('Engine final startup diagnostic')

    worker.stop = settle
    stop()  # Root exited; the Job has not finished draining its output.
    failed = ok(s.client.get('/api/status'))['run']
    assert failed['state'] == 'failed' and failed['run_id'] == old['run_id']
    assert s.runs.logs() == ['Engine final startup diagnostic', failed['detail']]


@pytest.mark.parametrize('change', ['engine', 'model', 'device', 'port'])
def test_workspace_restore_rechecks_previous_vulkan_configuration(gpu, change):
    s = gpu
    verify(s)
    first = gpu_request(s)
    old = launch(s, first)
    ok(s.client.post('/api/setup/starter/engine', json={}))
    target = workspace_request(s, filename='Failed CPU.gguf')
    target['options']['port'] = free_port()
    fail_next_launch(s)
    failed = ok(switch(s, target, old['run_id']))
    foreign = None
    if change == 'engine':
        s.gpu_assets.engine_path.write_bytes(b'changed')
    elif change == 'model':
        Path(s.launches[0][0][2]).unlink()
    elif change == 'device':
        s.device_output = s.device_output.replace(DEVICE, 'NVIDIA GeForce RTX 4080')
        verify(s)
    else:
        foreign = Worker(s.port)
    try:
        response = s.client.post('/api/restore', json={'expected_run_id': failed['run_id']})
        assert response.status_code in (409, 422)
        assert len(s.launches) == 1 and (foreign is None or foreign.accepts == 0)
        assert ok(s.client.get('/api/status'))['run']['run_id'] == failed['run_id']
    finally:
        if foreign:
            foreign.stop()


def test_failed_switch_keeps_unsettled_job_until_exact_stop(gpu):
    s = gpu
    verify(s)
    _, old = start_cpu(s)
    request = gpu_request(s, filename='Failing GPU.gguf')
    request['options']['port'] = free_port()
    replacement = ok(switch(s, request, old['run_id']))
    worker = s.launches[-1][2]
    stop = worker.stop
    worker.startup_lines = lambda: [*FULL, 'ggml_vulkan: device lost on Vulkan0']
    def fail_stop():
        raise RuntimeError('deterministic Job shutdown timeout')
    worker.stop = fail_stop
    try:
        failed = ok(s.client.get('/api/status'))['run']
        assert failed['managed'] and not failed.get('previous')
        assert 'cleanup' in failed['detail'] and worker.alive() and s.gpu_assets.held
        assert s.client.post('/api/restore', json={'expected_run_id': replacement['run_id']}).status_code == 409
        assert switch(s, request, replacement['run_id']).status_code == 409
        assert s.client.post('/api/stop', json={'expected_run_id': old['run_id']}).status_code == 409
    finally:
        worker.stop = stop
    ok(s.client.post('/api/stop', json={'expected_run_id': replacement['run_id']}))
    assert not worker.alive() and not s.gpu_assets.held
