"""Portable contract tests; rendered logs from b13504 source, not GPU acceptance."""
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from lmdash.engine import STARTER_VERSION
from lmdash.windows_process import _RunOutput
from test_windows_cpu_starter import FLAGS, LOG_FLAGS, Pair, ok, setup, workspace_request


DEVICE = 'AMD Radeon RX 7900 XTX'
DEVICES = f'Available devices:\n  Vulkan0: {DEVICE} (24560 MiB, 23120 MiB free)\n'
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
def test_gpu_verification_requires_the_pinned_startup_log_contract(gpu, missing):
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
    for layers in ('', 'custom', 'auto', '00', '01', '+1', '-1', '1.0', '10000', 0, True):
        options = {**request['options'], 'gpu_layers': layers}
        assert s.client.post(path, json={'name': 'invalid', 'options': options}).status_code == 422
    assert not s.launches

@pytest.mark.parametrize('layers', ['0', 'all'])
def test_workspace_advanced_overrides_and_engine_defaults(gpu, layers):
    s = gpu
    req = workspace_request(s)
    req['options'].update(gpu_layers=layers, alias='Model λ', temperature=0, top_k=0, top_p=0.6, min_p=0.1,
                          repeat_penalty=1.05, reasoning='auto', reasoning_budget=0, cache_k='f16', cache_v='q8_0')
    path = '/api/presets/' + req['model_id']
    saved = ok(s.client.post(path, json={'name': 'Advanced', 'options': req['options']}))['preset']
    flags = {'--temp': '0', '--top-k': '0', '--top-p': '0.6', '--min-p': '0.1', '--repeat-penalty': '1.05',
             '--reasoning': 'auto', '--reasoning-budget': '0', '-ctk': 'f16', '--cache-type-v': 'q8_0'}
    def check(extra):
        if layers == 'all':
            s.gpu_flags = (*GPU_FLAGS, *flags, *extra)
            verify(s)
        else:
            s.config.probe = lambda argv, cwd, timeout: (STARTER_VERSION if argv[-1] == '--version' else
                                                         '\n'.join((*FLAGS, *LOG_FLAGS, *flags, *extra)))
            ok(s.client.post('/api/setup/starter/engine', json={}))
    check([])
    denied = s.client.post('/api/preview', json=req)
    assert denied.status_code == 422 and 'attention' in denied.text.lower()
    check(['--flash-attn'])
    req['options'] = next(p['options'] for p in ok(s.client.get(path))['presets'] if p['id'] == saved['id'])
    argv = ok(s.client.post('/api/preview', json=req))['argv']
    for flag, value in {**flags, '--flash-attn': 'on', '--alias': 'Model λ'}.items():
        assert argv.count(flag) == 1 and argv[argv.index(flag)+1] == value
    run = launch(s, req)
    assert s.launches[0][0] == argv and run['configuration']['options'] == saved['options']
    ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
    reset = {k: req['options'][k] for k in ('alias', 'context', 'gpu_layers')}
    req['options'] = ok(s.client.post(path + '/' + saved['id'], json={'options': reset}))['preset']['options']
    assert req['options']['temperature'] is None and req['options']['port'] == s.port
    assert not set([*flags, '--flash-attn']).intersection(ok(s.client.post('/api/preview', json=req))['argv'])

@pytest.mark.parametrize('advanced', ['cpu', 'gpu'])
def test_workspace_verified_features_are_independent_and_revision_bound(gpu, advanced):
    s = gpu
    extra = ('--reasoning-effort LEVEL', '--spec-type none,draft-simple,', '    draft-mtp,ngram', '--spec-draft-n-max N')
    if advanced == 'gpu':
        s.gpu_flags = (*GPU_FLAGS, *extra)
    else:
        original = s.config.probe
        def probe(argv, cwd, *, timeout):
            output = original(argv, cwd, timeout=timeout)
            return '\n'.join((output, *extra)) if argv[-1] == '--help' and Path(argv[0]) == s.assets.engine_path else output
        s.config.probe = probe
    verify(s)
    passive = ok(s.client.get('/api/status'))['workspace']
    assert not passive['cpu'].get('features')
    status = ok(s.client.post('/api/setup/starter/engine', json={}))['workspace']
    assert status == ok(s.client.get('/api/status'))['workspace']
    for mode in ('cpu', 'gpu'):
        features = status[mode]['features']
        assert features['reasoning_effort'] == features['mtp'] == (mode == advanced)
        assert not features['temperature']
    req = workspace_request(s)
    preview = ok(s.client.post('/api/preview', json=req))
    after = ok(s.client.post('/api/setup/starter/engine', json={}))['workspace']
    assert after['cpu']['revision'] != status['cpu']['revision'] and after['gpu'] == status['gpu']
    assert s.client.post('/api/launch', json={**req, 'review_id': preview['review_id']}).status_code == 409
    s.assets.engine_path.write_bytes(b'changed')
    stale = ok(s.client.get('/api/status'))['workspace']['cpu']
    assert not stale.get('features') and not stale.get('revision')
    assert not s.launches

def thinking_model(s):
    from test_library import gguf, string

    template = ("{% set effort = reasoning_effort|default('xhigh') %}"
                "{% if effort not in ('xhigh','low') %}{{ raise_exception('unsupported effort') }}{% endif %}")
    path = gguf(s.assets.model_path.parent / 'Thinking λ.gguf', layers=1, tensors=('blk.1.nextn.x',),
                extra=[('tokenizer.chat_template', 8, string(template))])
    return s.library.add(str(path))['id']


@pytest.mark.parametrize('layers', ['0', 'all'])
def test_mtp_and_template_effort_require_both_file_and_build(gpu, layers):
    s = gpu
    req = workspace_request(s)
    opts = req['options']
    opts.update(gpu_layers=layers, mtp=True, draft_max=6, reasoning='on', reasoning_effort='low', reasoning_budget=0)
    req['model_id'] = thinking_model(s)
    path = '/api/presets/' + req['model_id']
    saved = ok(s.client.post(path, json={'name': 'MTP', 'options': opts}))['preset']
    for change in ({'reasoning': 'off'}, {'reasoning_effort': 'high'}, {'draft_max': 65}):
        assert s.client.post(path+'/'+saved['id'], json={'options': {**opts, **change}}).status_code == 422
    flags = ('--reasoning', '--reasoning-effort', '--reasoning-budget')
    for supports in (False, True):
        if supports:
            flags += ('--spec-type none,draft-mtp', '--spec-draft-n-max')
        if layers == 'all':
            s.gpu_flags = (*GPU_FLAGS, *flags)
            verify(s)
        else:
            s.config.probe = lambda argv, cwd, timeout: (STARTER_VERSION if argv[-1] == '--version' else
                                                         '\n'.join((*FLAGS, *LOG_FLAGS, *flags)))
            ok(s.client.post('/api/setup/starter/engine', json={}))
        if not supports:
            denied = s.client.post('/api/preview', json=req)
            assert denied.status_code == 422 and 'MTP' in denied.text
    run = launch(s, req)
    assert run['configuration']['options'] == saved['options']
    argv, _, worker = s.launches[-1]
    for flag, value in {'--spec-type':'draft-mtp', '--spec-draft-n-max':'6', '--reasoning-effort':'low',
                        '--reasoning':'on', '--reasoning-budget':'0'}.items():
        assert argv.count(flag) == 1 and argv[argv.index(flag)+1] == value
    worker.startup_lines = lambda: [*FULL, 'MTP startup error']
    failed = ok(s.client.get('/api/status'))['run']
    assert failed['state'] == 'failed' and 'MTP' in failed['detail'] and not worker.alive()
    opts.update(mtp=False, reasoning='off', reasoning_effort=None, reasoning_budget=None)
    updated = ok(s.client.post(path+'/'+saved['id'], json={'options': opts}))['preset']
    assert updated['options']['draft_max'] == 6
    argv = ok(s.client.post('/api/preview', json=req))['argv']
    assert not {'--spec-type','--spec-draft-n-max','--reasoning-effort','--reasoning-budget'} & set(argv)
    assert argv[argv.index('--reasoning')+1] == 'off'

@pytest.mark.parametrize('count,reported,ready', [('1', '1/25', True), ('12', '12/25', True),
                                                ('25', '25/25', True), ('26','25/25',False),
                                                ('12','11/25',False), ('12','12/10',False)])
def test_custom_layers_require_exact_hardware_evidence(gpu, count, reported, ready):
    s = gpu
    req = gpu_request(s)
    req['options']['gpu_layers'] = count
    path = '/api/presets/' + req['model_id']
    saved = ok(s.client.post(path, json={'name':'Partial', 'options':req['options']}))['preset']
    assert saved['options']['gpu_layers'] == count
    verify(s)
    launch(s, req)
    argv, _, worker = s.launches[-1]
    for flag, value in {'-ngl':count,'--fit':'off','--split-mode':'none','--device':'Vulkan0'}.items():
        assert argv[argv.index(flag)+1] == value
    worker.startup_lines = lambda: [line.replace('25/25', reported) for line in FULL]
    run = ok(s.client.get('/api/status'))['run']
    if ready:
        assert run['state'] == 'ready' and run['device'] == DEVICE and run['mode'] == 'vulkan'
        assert run['placed_layers'] == int(count) and run['total_layers'] == 25
        assert run['full_offload'] == (count == '25')
    else:
        assert run['state'] == 'failed' and not worker.alive() and not worker.requests
        assert count in run['detail'] and reported in run['detail']


def test_known_block_count_bounds_preview_before_switch(gpu):
    import struct
    from test_library import gguf
    s = gpu
    verify(s)
    req = gpu_request(s)
    path = gguf(s.assets.model_path.parent / 'blocks.gguf', extra=[('qwen35.block_count', 4, struct.pack('<I',24))])
    req['model_id'] = s.library.add(str(path))['id']
    req['options']['gpu_layers'] = '25'
    ok(s.client.post('/api/preview', json=req))
    req['options']['gpu_layers'] = '26'
    denied = s.client.post('/api/preview', json=req)
    assert denied.status_code == 422 and '25' in denied.text and not s.launches

@pytest.mark.parametrize('layers', ['0', 'all'])
def test_projectors_explicit_refresh_hold_and_stale_review(gpu, layers):
    from contextlib import contextmanager
    from test_library import gguf

    s = gpu
    model_id = thinking_model(s)
    req = {'model_id': model_id, 'engine': 'llama.cpp', 'options': {
        'context':2048, 'alias':'Vision λ', 'gpu_layers':layers, 'mtp':True, 'draft_max':4}}
    folder = s.assets.model_path.parent
    # Mixed directory: neither a generic nor a filename-only projector suffices.
    gguf(folder / 'unrelated.gguf')
    gguf(folder / 'mmproj.gguf', arch='clip')
    gguf(folder / 'Thinking λ-mmproj-wrong.gguf')
    proj = gguf(folder / 'Thinking λ-mmproj-F16.gguf', arch='clip')
    refresh = '/api/library/' + model_id + '/refresh'
    assert not next(m for m in s.library.models() if m['id'] == model_id)['projectors']
    assert ok(s.client.post(refresh, json={}))['model']['projectors'] == [str(proj)]
    assert not s.library.presets(model_id)[0]['options']['projector']
    with pytest.raises(ValueError, match='projector'):
        s.library.add(str(proj))
    req['options']['projector'] = str(proj)
    saved = ok(s.client.post('/api/presets/' + model_id, json={'name':'Vision','options':req['options']}))['preset']
    flags = ('--spec-type none,draft-mtp','--spec-draft-n-max','--mmproj','--mmproj-device')
    if layers == 'all':
        s.gpu_flags = (*GPU_FLAGS, *flags)
        verify(s)
    else:
        s.config.probe = lambda argv, cwd, timeout: (STARTER_VERSION if argv[-1] == '--version' else
                                                     '\n'.join((*FLAGS, *LOG_FLAGS, *flags)))
        ok(s.client.post('/api/setup/starter/engine', json={}))
    original, held = s.config._hold_model, []
    @contextmanager
    def hold(path):
        with original(path) as pair:
            held.append(path)
            try:
                yield pair
            finally:
                held.remove(path)
    s.config._hold_model = hold
    req['options'] = saved['options']
    forged = {**req, 'options':{**req['options'], 'projector':str(folder / 'not-indexed.gguf')}}
    assert s.client.post('/api/preview', json=forged).status_code == 422 and not held
    before = ok(s.client.post('/api/preview', json=req))
    assert not held
    gguf(proj, arch='clip',name='replacement')
    assert s.client.post('/api/preview', json=req).status_code == 422
    ok(s.client.post(refresh, json={}))
    assert s.client.post('/api/launch', json={**req,'review_id':before['review_id']}).status_code == 409
    run = launch(s, req)
    argv = s.launches[-1][0]
    assert len(held)==2 and held[1]==str(proj) and argv==before['argv']
    assert argv.count('--mmproj')==1 and argv[argv.index('--mmproj')+1]==str(proj)
    assert argv[argv.index('--mmproj-device')+1]==('none' if layers=='0' else 'Vulkan0')
    assert '--spec-type' in argv and '--no-mmproj' not in argv
    assert not {'--media-path','--media-allow-private-urls'} & set(argv)
    ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
    assert not held
    proj.unlink()
    assert not ok(s.client.post(refresh, json={}))['model']['projectors']
    req['options']['projector'] = ''
    assert '--no-mmproj' in ok(s.client.post('/api/preview', json=req))['argv']

def test_reselecting_same_device_does_not_resurrect_a_stale_review(gpu):
    s = gpu
    s.device_output += '  Vulkan1: NVIDIA GeForce RTX 4090 (24500 MiB, 21710 MiB free)\n'
    devices = verify(s)['devices']
    req = gpu_request(s)
    def select(i):
        ok(s.client.post('/api/setup/workspace/gpu/device', json={'device_id':devices[i]['id']}))
    select(0)
    reviewed = ok(s.client.post('/api/preview', json=req))
    select(1)
    select(0)
    assert s.client.post('/api/launch', json={**req,'review_id':reviewed['review_id']}).status_code == 409
    assert not s.launches

def test_session_device_identity_survives_reverification_but_not_a_device_switch(gpu):
    s = gpu
    s.device_output += f'  Vulkan1: {DEVICE} (16384 MiB, 14000 MiB free)\n'
    first, second = verify(s)['devices']
    assert first['key'] != second['key'] and second['total_mib'] == 16384
    choose = '/api/setup/workspace/gpu/device'
    ok(s.client.post(choose, json={'device_id': first['id']}))
    run = launch(s, gpu_request(s))
    assert run['device_key'] == first['key']
    assert 'device_key' not in run['configuration']['options']
    again, other = verify(s)['devices']
    assert again['id'] != first['id'] and again['key'] == first['key']
    ok(s.client.post(choose, json={'device_id': other['id']}))
    status = ok(s.client.get('/api/status'))
    assert status['run']['device_key'] != status['workspace']['gpu']['selected']['key']

def test_guard_covers_model_classification_through_sibling_inspection(gpu):
    from contextlib import contextmanager
    from test_library import gguf

    library = gpu.library
    folder = gpu.assets.model_path.parent / 'race'
    model = gguf(folder / 'import.gguf')
    sibling = gguf(folder / 'mmproj.gguf', arch='clip')
    original = library._open_local_file
    held = 0
    @contextmanager
    def guard(path):
        nonlocal held
        with original(path) as checked:
            if checked == model:
                held += 1
            if checked == sibling:
                assert held
            yield checked
        if checked == model:
            held -= 1
            if not held:
                # A replacement is possible only after the last reader closes.
                gguf(model, arch='clip', name='replacement projector')
    library._open_local_file = guard
    indexed = library.add(str(model))
    library._open_local_file = original
    assert indexed['architecture'] == 'qwen35' and indexed['projectors'] == [str(sibling)]
    assert not library.models()[0]['available']

def test_help_continuation_text_is_not_a_windows_feature_declaration(gpu):
    s = gpu
    # b12359 prints declarations in column 0 and wraps descriptions at 40.
    s.gpu_flags = (*GPU_FLAGS, '-ctk,  --cache-type-k TYPE', '--spec-type none,draft-simple',
                   ' ' * 40 + '--spec-type none,draft-mtp is only an example',
                   '--spec-draft-n-max N', ' ' * 40 + '--reasoning-effort LEVEL for a different build',
                   ' ' * 40 + '--temp. Use the engine default instead.')
    features = verify(s)['features']
    assert features['cache_k'] and not features['mtp']
    assert not features['reasoning_effort'] and not features['temperature']
    request = gpu_request(s)
    request['options']['temperature'] = 0
    denied = s.client.post('/api/preview', json=request)
    assert denied.status_code == 422 and 'temperature' in denied.text.lower()
    assert not s.launches

def test_all_workspace_overrides_and_reset_match_basic_adapter(gpu, tmp_path):
    """Real catalog and API on both sides; intercept submission, never run llama.cpp."""
    from fastapi.testclient import TestClient
    from lmdash.adapters import EngineCatalog, LlamaCpp
    from lmdash.api import create_app
    from lmdash.engine import EngineConfirmation, file_signature, parse_capabilities
    from lmdash.library import Library
    from test_library import gguf
    from test_windows_cpu_starter import HEADERS, ORIGIN, PORT, free_port

    s = gpu
    projector = gguf(s.assets.model_path.parent / 'Thinking λ-mmproj.gguf', arch='clip')
    model_id = thinking_model(s)
    model = next(m for m in s.library.models() if m['id'] == model_id)
    path = '/api/presets/' + model_id
    flags = {'--alias':'Advanced λ', '-c':'4096', '--port':str(free_port()), '-ngl':'12',
             '--reasoning':'auto', '--reasoning-effort':'low', '--reasoning-budget':'0',
             '--spec-type':'draft-mtp', '--spec-draft-n-max':'6', '--mmproj':str(projector),
             '-ctk':'f16', '-ctv':'f16', '--temp':'0', '--top-k':'0', '--top-p':'0.8',
             '--min-p':'0.05', '--repeat-penalty':'1.1'}
    options = dict(alias='Advanced λ', context=4096, port=int(flags['--port']), gpu_layers='12',
                   reasoning='auto', reasoning_effort='low', reasoning_budget=0, mtp=True, draft_max=6, webui=True,
                   projector=str(projector), cache_k='f16', cache_v='f16', temperature=0, top_k=0,
                   top_p=0.8, min_p=0.05, repeat_penalty=1.1)
    extra = (*[f for f in flags if f not in FLAGS and f != '--spec-type'],
             '--spec-type none,draft-mtp', '--mmproj-device', '--cors-origins', '--ui,  --webui, --no-ui, --no-webui')
    s.gpu_flags = (*GPU_FLAGS, *extra)
    verify(s)
    help_text = '\n'.join((*FLAGS, *LOG_FLAGS, *extra))
    original = s.config.probe
    def probe(argv, cwd, *, timeout):
        if Path(argv[0]) == s.assets.engine_path and argv[-1] == '--help':
            return help_text
        return original(argv, cwd, timeout=timeout)
    s.config.probe = probe
    ok(s.client.post('/api/setup/starter/engine', json={}))

    library = Library(tmp_path / 'basic.sqlite3', None, basic=True, default_port=s.port)
    assert library.add(model['path'])['id'] == model_id
    binary = s.assets.engine_path
    adapter = LlamaCpp(library, binary, basic=True, default_port=s.port, current_registration=lambda: binary)
    assert adapter.accept_confirmation(binary, EngineConfirmation(binary, tuple(file_signature(binary)),
                                                                  parse_capabilities(STARTER_VERSION, help_text)))
    captured = []
    def submit(argv, *args, configuration, **kwargs):
        captured.append(argv)
        return {'configuration': configuration}
    backend = SimpleNamespace(library=library, root=None, engines=EngineCatalog(adapter), runs=SimpleNamespace(launch=submit))
    with TestClient(create_app(backend=backend, port=PORT), base_url=ORIGIN, headers=HEADERS) as basic:
        [seed] = ok(basic.get(path))['presets']
        defaults = seed['options']
        assert defaults == ok(s.client.get(path))['presets'][0]['options']
        for client, catalog in ((basic, library), (s.client, s.library)):
            preset = ok(client.post(path, json={'name':'All overrides', 'options':options}))['preset']
            for reset in (False, True):
                if reset:
                    ok(client.post(path + '/' + preset['id'], json={'options':defaults}))
                reopened = Library(catalog.db_path, None, basic=True, default_port=s.port,
                                   open_local_file=catalog._open_local_file)
                saved = next(p for p in reopened.presets(model_id) if p['id'] == preset['id'])
                assert saved['name'] == 'All overrides' and saved['options'] == (defaults if reset else options)
                body = {'model_id':model_id, 'options':saved['options'], 'engine':'llama.cpp'}
                review = ok(client.post('/api/preview', json=body))
                argv = review['argv']
                assert argv.count('--webui') == int(not reset)
                if not reset:
                    assert argv[argv.index('--cors-origins') + 1] == 'localhost'
                assert argv.count('--no-webui') == int(reset)
                expected = flags
                if reset:
                    expected = {'--alias':defaults['alias'], '-c':'2048', '--port':str(s.port), '-ngl':'0'}
                    assert '--no-mmproj' in argv and not (flags.keys() - expected.keys()).intersection(argv)
                for flag, value in expected.items():
                    assert argv.count(flag) == 1 and argv[argv.index(flag) + 1] == value, flag
                if client is s.client:
                    body['review_id'] = review['review_id']
                run = ok(client.post('/api/launch', json={**body, 'preset_id':saved['id'], 'expected_run_id':None}))
                assert run['configuration']['options'] == saved['options']
                assert run['configuration']['preset_id'] == saved['id']
                if client is s.client:
                    assert s.launches[-1][0] == argv and str(s.launches[-1][1]) == review['working_directory']
                    ok(client.post('/api/stop', json={'expected_run_id':run['run_id']}))
                else:
                    assert captured[-1] == argv


def test_gpu_cache_recovery_is_explicit_fixed_and_stopped_only(gpu):
    s = gpu
    path = '/api/setup/workspace/gpu/recovery'
    location = dict(asset_id='llama-vulkan', folder='private-folder', name='fixture-vulkan')
    calls = []
    s.gpu_assets.recovery_location = lambda key: calls.append(key) or location
    assert s.client.post(path, json={'path': 'other'}).status_code == 422
    assert not calls
    assert ok(s.client.post(path, json={})) == location
    assert calls == ['llama-vulkan']
    verify(s)
    run = launch(s, gpu_request(s))
    denied = s.client.post(path, json={})
    assert denied.status_code == 409 and 'private-folder' not in denied.text
    ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))


def test_limits_apply_to_save_as_well_as_preview(gpu):
    import struct
    from test_library import gguf
    s = gpu
    req = gpu_request(s)
    p = gguf(s.assets.model_path.parent / 'Bounded.gguf', extra=[('qwen35.block_count', 4, struct.pack('<I', 24))])
    req['model_id'] = s.library.add(str(p))['id']
    url = '/api/presets/' + req['model_id']
    options = req['options']
    options['gpu_layers'] = '25'
    valid = ok(s.client.post(url, json={'name': 'Exact', 'options': options}))['preset']
    before = ok(s.client.get(url))
    options['gpu_layers'] = '26'
    create = s.client.post(url, json={'name': 'Oversize', 'options': options})
    update = s.client.post(url + '/' + valid['id'], json={'options': options})
    verify(s)
    preview = s.client.post('/api/preview', json=req)
    assert create.status_code == update.status_code == preview.status_code == 422
    assert create.json() == update.json() == preview.json() and '25' in preview.text
    assert ok(s.client.get(url)) == before and not s.launches


# b13504 common/speculative.cpp:3319,1073 (both variants log from the base
# constructor), then server-context.cpp:1641 at verbosity 4 and server.cpp:897.
_DRAFT_LOADING = "common_speculative_init_result: loading draft model 'PRIVATE'"
_DFLASH_IMPL = "common_speculative_impl_draft_dflash: adding speculative implementation 'draft-dflash2'"
_SPEC_READY = 'srv    load_model: speculative decoding context initialized'
_MODEL_LOADED = 'srv  server_run_i: model loaded'
_DRAFT_FULL = [FULL[0], 'load_tensors: offloaded 5/5 layers to GPU', FULL[2].replace('342.00', '73.00')]


def _record_startup(output, *lines):
    for line in lines:
        output._record(line.encode())


@pytest.mark.parametrize('variant', ['draft-dflash', 'draft-dflash2'])
def test_b13504_dflash_startup_captures_initialization_without_paths(variant):
    output = _RunOutput(None, None)
    _record_startup(output, _DRAFT_LOADING, _DFLASH_IMPL.replace('draft-dflash2', variant),
                    'init: DFlash target features via device buffer', _SPEC_READY, _MODEL_LOADED, _DRAFT_LOADING)
    assert output.snapshot(startup=True) == ['Loading draft model', 'DFlash implementation',
                                             'Speculative context initialized', 'Model loaded']
    assert 'PRIVATE' not in str(output.snapshot())


def _dflash_worker(s, layers='0'):
    from lmdash.adapters import LLAMA_CPP, LaunchSpec
    from lmdash.windows_vulkan import VulkanDevice
    from test_library import gguf

    # Supply the validated workspace contract directly; no engine or CLI probe.
    target = s.assets.model_path
    draft = gguf(target.parent / 'dflash' / 'Drafter λ.gguf', arch='dflash')
    model = {'path': str(target), 'shards': [str(target)], 'file_signatures': {str(target): ()},
             'drafters': [{'path': str(draft), 'variant': 'dflash2', 'max_tokens': 7}]}
    options = {'gpu_layers': layers, 'mtp': False, 'projector': None, 'dflash': str(draft), 'draft_max': 7}
    device = VulkanDevice('Vulkan0', DEVICE, 24560) if layers != '0' else None
    assets = s.gpu_assets if device else s.assets

    @contextmanager
    def hold():
        with assets.hold_engine(), s.config._hold_sources(model, options):
            yield

    spec = LaunchSpec(LLAMA_CPP, [str(assets.engine_path), '--port', str(s.port)], 'Fixture', s.port,
                      settings=options, cwd=assets.engine_path.parent, before_claim=lambda: None,
                      hold=hold, device=device, source_key='fixture')
    s.runs.launch(spec.argv, spec.model_name, spec.port, None, engine=spec.engine, identity=None,
                  configuration={'model_id': 'fixture'}, cwd=spec.cwd, before_claim=spec.before_claim,
                  workspace_spec=spec)
    worker = s.launches[-1][2]
    output = _RunOutput(None, None)
    worker.startup_lines = lambda: output.snapshot(startup=True)
    worker.log_lines = output.snapshot
    return output, worker


def test_dflash_holds_selected_drafter_until_job_settlement(setup):
    held = set()
    original = setup.config._hold_model

    @contextmanager
    def track(path):
        with original(path) as identity:
            held.add(path)
            try:
                yield identity
            finally:
                held.remove(path)

    setup.config._hold_model = track
    _, worker = _dflash_worker(setup)
    target = setup.assets.model_path
    expected = {str(target), str(target.parent / 'dflash' / 'Drafter λ.gguf')}
    assert held == expected
    close = worker.close

    def check_close():
        assert held == expected
        close()

    worker.close = check_close
    setup.runs.close()
    assert not held and not worker.alive()


@pytest.mark.parametrize('rejection', [
    "common_speculative_init_result: failed to load draft model, 'PRIVATE'",
    "srv    load_model: failed to load draft model, 'PRIVATE'",
    'common_speculative_init_result: failed to create MTP context',
    'srv    load_model: failed to create MTP context',
    'srv    load_model: speculative decoding not supported by this context',
    'srv    load_model: failed to initialize speculative decoding context: PRIVATE',
    'init: requested draft size (n_max=7, n_min=0) '
    'exceeds the trained block size 4 -- clamping to 3',
])
def test_dflash_rejection_overrides_healthy_listener_and_redacts_logs(setup, rejection):
    log, worker = _dflash_worker(setup)
    _record_startup(log, _DRAFT_LOADING, _DFLASH_IMPL, rejection, _SPEC_READY, _MODEL_LOADED)
    failed = setup.runs.status()
    assert failed['state'] == 'failed' and not failed['managed'] and 'DFlash' in failed['detail']
    assert not worker.requests and not worker.alive()
    logs = setup.runs.logs()
    assert 'PRIVATE' not in str(logs)
    assert 'DFlash startup error' in logs and 'MTP startup error' not in logs


@pytest.mark.parametrize('finish', ['success', 'reject', 'timeout', 'eof'])
def test_dflash_waits_for_complete_startup_before_probing(setup, finish, monkeypatch):
    from lmdash import windows_runtime

    log, worker = _dflash_worker(setup)
    _record_startup(log, _DRAFT_LOADING, _DFLASH_IMPL, _SPEC_READY)
    assert setup.runs.status()['state'] == 'loading' and not worker.requests
    if finish == 'eof':
        log._done.set()
    elif finish == 'timeout':
        monkeypatch.setattr(windows_runtime, 'monotonic', lambda: float('inf'))
    else:
        if finish == 'reject':
            _record_startup(log, 'srv    load_model: failed to initialize speculative decoding context: PRIVATE')
        _record_startup(log, _MODEL_LOADED)
    run = setup.runs.status()
    if finish == 'success':
        assert run['state'] == 'ready' and worker.alive() and worker.requests == ['/health']
    else:
        assert run['state'] == 'failed' and not worker.alive() and not worker.requests


@pytest.mark.parametrize('markers', [
    (), (_DFLASH_IMPL, _SPEC_READY), (_DRAFT_LOADING, _DFLASH_IMPL),
    (_DRAFT_LOADING, _DFLASH_IMPL.replace('draft-dflash2', 'draft-dspark'),
     'init: DFlash target features via device buffer', _SPEC_READY),
    (_DFLASH_IMPL, _DRAFT_LOADING, _SPEC_READY), (_DRAFT_LOADING, _DRAFT_LOADING, _DFLASH_IMPL, _SPEC_READY),
])
def test_model_loaded_does_not_prove_dflash_initialization(setup, markers):
    log, worker = _dflash_worker(setup)
    _record_startup(log, *markers, _MODEL_LOADED)
    run = setup.runs.status()
    assert run['state'] == 'failed' and 'DFlash' in run['detail']
    assert not worker.requests and not worker.alive()


@pytest.mark.parametrize('layers,placed', [('all', 25), ('12', 12)])
def test_dflash_verifies_both_vulkan_loads_but_reports_only_target(gpu, layers, placed):
    log, worker = _dflash_worker(gpu, layers)
    target = [line.replace('25/25', f'{placed}/25') for line in FULL]
    _record_startup(log, *target, _DRAFT_LOADING, *_DRAFT_FULL, _DFLASH_IMPL, _SPEC_READY)
    assert gpu.runs.status()['state'] == 'loading' and not worker.requests
    _record_startup(log, _MODEL_LOADED)
    ready = gpu.runs.status()
    assert ready['state'] == 'ready' and worker.requests == ['/health']
    assert (ready['placed_layers'], ready['total_layers'], ready['full_offload']) == (placed, 25, layers == 'all')


@pytest.mark.parametrize('target,draft', [
    ([], _DRAFT_FULL), (FULL, []), (FULL[:2], FULL), (FULL, FULL[1:]), (FULL[1:], FULL), (FULL, FULL[:2]),
    (FULL, [_DRAFT_FULL[0], _DRAFT_FULL[1].replace('5/5', '4/5'), _DRAFT_FULL[2]]),
    (FULL, [line.replace('Vulkan0', 'Vulkan1') for line in _DRAFT_FULL]),
    (FULL, [*_DRAFT_FULL, 'ggml_vulkan: device lost on Vulkan0']),
])
def test_dflash_never_borrows_vulkan_placement_from_the_other_model(gpu, target, draft):
    log, worker = _dflash_worker(gpu, 'all')
    _record_startup(log, *target, _DRAFT_LOADING, *draft, _DFLASH_IMPL, _SPEC_READY, _MODEL_LOADED)
    failed = gpu.runs.status()
    assert failed['state'] == 'failed' and 'Vulkan' in failed['detail']
    assert 'DFlash' in failed['detail'] and 'reported' not in failed['detail']
    assert not worker.requests and not worker.alive()


def test_dflash_wrong_target_placement_fails_before_waiting_for_drafter(gpu):
    log, worker = _dflash_worker(gpu, '12')
    _record_startup(log, *FULL)
    failed = gpu.runs.status()
    assert failed['state'] == 'failed' and 'Requested 12 layers; reported 25/25' in failed['detail']
    assert not worker.requests and not worker.alive()


def mtp_worker(s, output):
    s.gpu_flags += ('--spec-type none,draft-mtp', '--spec-draft-n-max')
    verify(s)
    req = gpu_request(s)
    req['model_id'] = thinking_model(s)
    req['options']['mtp'] = True
    launch(s, req)
    worker = s.launches[-1][2]
    worker.startup_lines = lambda: output.snapshot(startup=True)
    worker.log_lines = output.snapshot
    return worker


@pytest.mark.parametrize('reject', [True, False])
def test_ready_does_not_precede_rejected_mtp_evidence(gpu, reject):
    from lmdash.windows_process import _RunOutput
    log = _RunOutput(None, None)
    worker = mtp_worker(gpu, log)
    for line in FULL:
        log._record(line.encode())
    assert ok(gpu.client.get('/api/status'))['run']['state'] == 'loading'
    if reject:
        log._record(b'srv  load_model: speculative decoding not supported by this context')
    log._record(b'srv  server_run_i: model loaded')
    run = ok(gpu.client.get('/api/status'))['run']
    if reject:
        assert run['state'] == 'failed' and 'MTP' in run['detail'] and not worker.alive()
    else:
        assert run['state'] == 'ready' and worker.alive()
        ok(gpu.client.post('/api/stop', json={'expected_run_id': run['run_id']}))


@pytest.mark.parametrize('failure', ['error', 'eof'])
def test_mtp_requires_intact_startup_capture(gpu, failure):
    from contextlib import ExitStack
    from lmdash.windows_process import _RunOutput
    chunks = iter([('\n'.join(FULL) + '\n').encode()])

    def read(*args):
        try:
            return next(chunks)
        except StopIteration:
            if failure == 'eof':
                return None
            raise OSError('simulated reader failure')

    log = _RunOutput(SimpleNamespace(read_available=read), None)
    worker = mtp_worker(gpu, log)
    log._read(ExitStack())
    if failure == 'error':
        assert 'Windows engine output capture failed.' in log.snapshot()
    for _ in range(2):
        run = ok(gpu.client.get('/api/status'))['run']
        assert run['state'] == 'failed' and 'evidence' in run['detail'] and not worker.alive()
