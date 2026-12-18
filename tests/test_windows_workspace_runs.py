"""Portable launch reservation, Switch, and Restore contracts."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from lmdash.engine import validate_options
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
    assert third['mode'] == 'vulkan' and third['configuration']['options'] == validate_options(request['options'], basic=True)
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
                                  'mode': 'vulkan', 'device': DEVICE, 'device_key': old['device_key'], 'gpu_layers': 'all'}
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

def test_review_binds_inactive_draft_even_when_argv_unchanged(setup):
    s = setup
    req, old = start_cpu(s)
    first = ok(s.client.post('/api/preview', json=req))
    req['options'] = dict(reversed(list(validate_options(req['options'], basic=True).items())))
    assert ok(s.client.post('/api/preview', json=req)) == first
    req['options']['draft_max'] = 7
    changed = ok(s.client.post('/api/preview', json=req))
    assert changed['argv'] == first['argv'] and changed['review_id'] != first['review_id']
    denied = s.client.post('/api/launch', json={**req, 'review_id':first['review_id'], 'expected_run_id':old['run_id']})
    assert denied.status_code == 409 and len(s.launches) == 1 and s.launches[0][2].alive()


def test_preflight_port_race_during_device_check_preserves_healthy_run(gpu):
    s = gpu
    _, old = start_cpu(s)
    verify(s)
    candidate = gpu_request(s, filename='switch.gguf')
    candidate['options']['port'] = free_port()
    original = s.config.probe
    foreign = []
    def probe(argv, cwd, *, timeout):
        if argv[-1] == '--list-devices':
            foreign.append(Worker(candidate['options']['port']))
        return original(argv,cwd,timeout=timeout)
    s.config.probe = probe
    try:
        denied = switch(s, candidate, old['run_id'])
        assert denied.status_code == 409 and s.launches[0][2].alive() and not foreign[0].accepts
    finally:
        for worker in foreign:
            worker.stop()


def test_custom_restore_uses_previous_options_not_mutated_preset(gpu, monkeypatch):
    # Keep this exact port reusable without relaxing bind checks for TIME_WAIT.
    monkeypatch.setattr('lmdash.windows_runtime.owned_starter_ready', lambda *args, **kwargs: True)
    s = gpu
    _, initial = start_cpu(s)
    s.gpu_flags = (*s.gpu_flags, '--temp')
    verify(s)
    req = gpu_request(s, filename='Partial.gguf')
    opts = req['options']
    opts.update(gpu_layers='12', temperature=0, draft_max=6, port=free_port())
    path = '/api/presets/' + req['model_id']
    saved = ok(s.client.post(path, json={'name':'Partial', 'options':opts}))['preset']
    req['preset_id'] = saved['id']
    old = launch(s, req, expected=initial['run_id'])
    argv, _, worker = s.launches[-1]
    worker.startup_lines = lambda: [line.replace('25/25','12/25') for line in FULL]
    assert ok(s.client.get('/api/status'))['run']['placed_layers'] == 12
    opts.update(gpu_layers='all', temperature=0.8, draft_max=3, port=free_port())
    ok(s.client.post(path+'/'+saved['id'], json={'options':opts}))
    assert worker.alive()
    fail_next_launch(s)
    failed = launch(s, req, expected=old['run_id'])
    assert failed['previous']['placed_layers'] == 12 and failed['previous']['gpu_layers'] == '12'
    restored = ok(s.client.post('/api/restore', json={'expected_run_id':failed['run_id']}))
    assert restored['configuration']['options'] == saved['options'] and restored['configuration']['preset_id'] == saved['id']
    assert restored['port'] == saved['options']['port'] and s.launches[-1][0] == argv
    assert not restored.get('placed_layers')  # new Job must prove placement again
    ok(s.client.post('/api/stop', json={'expected_run_id':restored['run_id']}))


def test_windows_split_order_and_changed_middle_before_switch(setup):
    from test_library import gguf
    import struct

    s = setup
    req, old = start_cpu(s)
    parts = [gguf(s.assets.model_path.parent / f'Model-{i+1:05}-of-00003.gguf',
                  extra=[('split.count', 2, struct.pack('<H', 3)), ('split.no', 2, struct.pack('<H', i))])
             for i in range(3)]
    model = s.library.add(str(parts[-1]))
    assert model['shards'] == list(map(str, parts))
    req['model_id'] = model['id']
    preview = ok(s.client.post('/api/preview', json=req))
    assert str(parts[0]) in preview['argv']
    parts[1].write_bytes(parts[2].read_bytes())
    assert s.client.post('/api/launch', json={**req, 'review_id': preview['review_id'],
                         'expected_run_id': old['run_id']}).is_error
    assert s.launches[0][2].alive() and not s.library.add(str(parts[0]))['available']
    parts[1].unlink()
    assert not s.library.add(str(parts[0]))['available']
    gguf(parts[1])
    assert not s.library.add(str(parts[0]))['available']
    gguf(parts[1], extra=[('split.count', 2, b'\x03\0'), ('split.no', 2, b'\x01\0')])
    assert s.library.add(str(parts[1]))['available']
    started = ok(switch(s, req, old['run_id']))
    ok(s.client.post('/api/stop', json={'expected_run_id': started['run_id']}))


def test_split_metadata_cannot_mix_different_checkpoints(setup):
    from test_library import gguf
    import struct

    root = setup.assets.model_path.parent
    def part(number, name, count):
        return gguf(root / f'Mixed-{number+1:05}-of-00002.gguf', name=name,
                    extra=[('split.no', 2, struct.pack('<H', number)), ('split.count', 2, b'\x02\0'),
                           ('split.tensors.count', 5, struct.pack('<i', count))])
    primary = part(0, 'First', 2)
    part(1, 'Other', 2)
    assert not setup.library.add(str(primary))['available']
    part(1, 'First', 3)
    assert not setup.library.add(str(primary))['available']
    part(0, 'First', 3)
    assert not setup.library.add(str(primary))['available']
    part(0, 'First', 2)
    part(1, 'First', 2)
    assert setup.library.add(str(primary))['available']


def test_split_sharing_violation_preserves_run_then_holds_every_file_through_stop(setup, monkeypatch):
    from contextlib import contextmanager
    from test_library import gguf
    from lmdash import windows_profile
    from test_windows_runtime import _portable_local_file

    s = setup
    monkeypatch.setattr(windows_profile, 'hold_local_directory', _portable_local_file)
    original = s.config.probe
    s.config.probe = lambda argv, cwd, timeout: original(argv, cwd, timeout=timeout) + (
        '\n--mmproj\n--mmproj-device' if argv[-1] == '--help' else '')
    req, old = start_cpu(s)
    folder = s.assets.model_path.parent / 'Sharded'
    parts = [gguf(folder / f'Model-{i+1:05}-of-00003.gguf',
                  extra=[('split.count', 2, b'\x03\0'), ('split.no', 2, i.to_bytes(2, 'little'))])
             for i in range(3)]
    projector = gguf(folder / 'mmproj.gguf', arch='clip')
    req['model_id'] = s.library.add(str(parts[1]))['id']
    req['options']['projector'] = str(projector)
    review = ok(s.client.post('/api/preview', json=req))
    held, denied, guard = [], True, s.config._hold_model

    @contextmanager
    def hold(path):
        if denied and path == str(parts[1]):
            raise PermissionError('Sharing violation')
        with guard(path) as pair:
            held.append(path)
            try:
                yield pair
            finally:
                held.remove(path)

    s.config._hold_model = hold
    body = {**req, 'review_id': review['review_id'], 'expected_run_id': old['run_id']}
    assert s.client.post('/api/launch', json=body).is_error
    assert not held and s.launches[0][2].alive()
    denied = False
    result = ok(s.client.post('/api/launch', json=body))
    assert held == list(map(str, [*parts, projector]))
    ok(s.client.post('/api/stop', json={'expected_run_id': result['run_id']}))
    assert not held


def test_reservations_protect_start_switch_and_restore(setup):
    s = setup
    ok(s.client.post('/api/setup/starter/engine', json={}))
    req = workspace_request(s)
    reserved = {s.port}
    s.runs.port_reserved = reserved.__contains__
    assert switch(s, req, None).status_code == 409 and not s.launches
    reserved.clear()
    run = launch(s, req)
    replacement = workspace_request(s, filename='Other.gguf')
    port = replacement['options']['port'] = free_port()
    reserved.add(port)
    assert switch(s, replacement, run['run_id']).status_code == 409 and s.launches[0][2].alive()
    reserved.clear()
    fail_next_launch(s)
    failed = ok(switch(s, replacement, run['run_id']))
    reserved.add(s.port)
    body = {'expected_run_id': failed['run_id']}
    assert s.client.post('/api/restore', json=body).status_code == 409
    reserved.clear()
    assert ok(s.client.post('/api/restore', json=body))['port'] == s.port


class Prepared:
    """A second, trusted engine supplied by assembly, never by a request."""
    id = 'strata'
    revision = 'one'
    healthy = False
    held = False

    def __init__(self, s):
        self.s = s
        self.path = s.library.models()[0]['path']
        self.cwd = s.assets.model_path.parent / 'control'

    def describe(self):
        return {'available': True, 'version': 'fixture'}

    def models(self):
        return [dict(id='strata:prepared', engine=self.id, available=True, revision=self.revision,
                     profile='prepared', name='Imported model', weights=[self.path])]

    def spec(self, model, options):
        from contextlib import contextmanager
        from hashlib import sha256
        from lmdash.adapters import LaunchSpec
        from lmdash.strata import validate_overrides

        if options.get('revision') != self.revision:
            raise ValueError('The prepared revision changed.')
        values = validate_overrides({k: v for k, v in options.items() if k != 'revision'})
        port = values.get('port', self.s.port)
        argv = [str(self.cwd / 'runner.exe'), 'serve', '--port', str(port)]
        key = sha256(repr((self.revision, argv, values.get('kv'))).encode()).hexdigest()

        @contextmanager
        def hold():
            self.held = True
            try:
                yield
            finally:
                self.held = False

        def preflight():
            assert self.held
            if self.revision != model['revision']:
                raise RuntimeError('Changed profile')

        return LaunchSpec(self.id, argv, model['name'], port, {'context': 8192, **values}, self.cwd,
                          preflight, key, hold, source_key=key, policy=self)

    def launch(self, spec):
        assert self.held and spec.cwd == self.cwd
        worker = Worker(spec.port)
        self.s.launches.append((spec.argv, spec.cwd, worker))
        return worker

    def ready(self, spec, connected):
        return self.healthy


def test_prepared_engine_only_switch_and_exact_rollback(setup):
    s = setup
    cpu, old = start_cpu(s)
    adapter = Prepared(s)
    s.backend.engines.engines[adapter.id] = adapter
    catalog = ok(s.client.get('/api/library'))
    assert catalog['model_entries'][0]['targets'] == {'llama.cpp': [cpu['model_id']], 'strata': ['strata:prepared']}
    assert 'weights' not in catalog['models'][-1]
    request = dict(model_id='strata:prepared', engine='strata', options={'revision': 'one', 'kv': 'int8'})
    path = '/api/presets/strata:prepared'
    saved = ok(s.client.post(path, json={'name': 'Native', 'options': request['options']}))['preset']
    assert saved['options'] == {'kv': 'int8'}
    assert saved not in ok(s.client.get('/api/presets/' + cpu['model_id']))['presets']
    preview = ok(s.client.post('/api/preview', json=request))
    payload = {**request, 'review_id': preview['review_id'], 'expected_run_id': old['run_id'], 'preset_id': saved['id']}
    assert s.client.post('/api/launch', json=payload).status_code == 409  # no launch authority
    assert s.launches[0][2].alive()
    s.runs.prepared = (adapter,)
    adapter.revision = 'two'
    assert s.client.post('/api/launch', json=payload).status_code == 422
    assert s.launches[0][2].alive()
    adapter.revision = 'one'
    switched = ok(s.client.post('/api/launch', json=payload))
    assert not s.launches[0][2].alive() and adapter.held
    assert switched['engine'] == 'strata' and 'mode' not in switched
    assert switched['configuration'] == {**request, 'preset_id': saved['id']}
    assert s.launches[-1][:2] == (preview['argv'], Path(preview['working_directory']))
    assert ok(s.client.get('/api/status'))['run']['state'] == 'loading'
    adapter.healthy = True
    assert ok(s.client.get('/api/status'))['run']['state'] == 'ready'
    fail_next_launch(s)
    failed = ok(switch(s, cpu, switched['run_id']))
    assert not adapter.held and failed['previous']['engine'] == 'strata' and 'mode' not in failed['previous']
    restored = ok(s.client.post('/api/restore', json={'expected_run_id': failed['run_id']}))
    assert restored['configuration'] == switched['configuration'] and restored['port'] == s.port
    assert s.launches[-1][:2] == s.launches[-2][:2]
    ok(s.client.post('/api/stop', json={'expected_run_id': restored['run_id']}))
    assert not adapter.held and not s.launches[-1][2].alive()


def test_windows_restore_after_library_removal(setup, monkeypatch):
    s = setup
    monkeypatch.setattr('lmdash.windows_runtime.owned_starter_ready', lambda *a, **kw: True)
    req, old = start_cpu(s)
    assert ok(s.client.get('/api/status'))['run']['state'] == 'ready'
    argv, cwd, worker = s.launches[0]
    target = workspace_request(s, filename='Replacement.gguf')
    model_id = req['model_id']
    ok(s.client.post('/api/library/remove', json={'model_ids': [model_id]}))
    assert s.library.removed_model(model_id)['available'] and worker.alive()
    assert s.client.post('/api/preview', json=req).status_code == 404
    fail_next_launch(s)
    failed = ok(switch(s, target, old['run_id']))
    assert failed['state'] == 'failed' and failed['previous'] and not worker.alive()
    restored = ok(s.client.post('/api/restore', json={'expected_run_id': failed['run_id']}))
    assert restored['configuration'] == old['configuration'] and restored['port'] == old['port']
    assert s.launches[-1][:2] == (argv, cwd)
    assert s.library.removed_model(model_id)['available']
    assert s.client.post('/api/preview', json=req).status_code == 404
    ok(s.client.post('/api/stop', json={'expected_run_id': restored['run_id']}))
