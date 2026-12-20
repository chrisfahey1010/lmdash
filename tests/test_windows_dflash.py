"""Exercise the Windows workspace API and argv without a hardware dependency."""
from contextlib import contextmanager

from lmdash.engine import STARTER_VERSION
from test_dflash import DRAFT_FLAGS, glimmer
from test_windows_cpu_starter import FLAGS, LOG_FLAGS, ok, setup
from test_windows_runtime import _portable_local_file
from test_windows_workspace_gpu import GPU_FLAGS, gpu, verify


def test_dflash_workspace_launch_binds_drafter_to_the_selected_device(gpu, tmp_path, monkeypatch):
    s = gpu
    monkeypatch.setattr('lmdash.windows_profile.hold_local_directory', _portable_local_file)
    folder = tmp_path / 'Glimmer λ'
    folder.mkdir()
    target, projector, draft = glimmer(folder)
    row = s.library.add(str(target))
    model_id = row['id']
    assert row['drafters'][0]['variant'] == 'dflash2'
    flags = ('--spec-type none,draft-mtp,draft-dflash,draft-dflash2', *DRAFT_FLAGS,
             '--mmproj', '--mmproj-device')
    gpu_probe = s.config.probe
    s.config.probe = lambda argv, cwd, timeout: (STARTER_VERSION if argv[-1] == '--version' else
                                                 '\n'.join((*FLAGS, *LOG_FLAGS, *flags)))
    ok(s.client.post('/api/setup/starter/engine', json={}))
    s.config.probe = gpu_probe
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
    for layers, device in [('0', 'none'), ('all', 'Vulkan0')]:
        if layers == 'all':
            s.gpu_flags = (*GPU_FLAGS, *flags)
            assert verify(s)['features']['dflash2']
        options = dict(context=2048, alias='Glimmer', gpu_layers=layers, dflash=str(draft),
                       draft_sampling='probabilistic', draft_max=7, projector=str(projector))
        saved = ok(s.client.post('/api/presets/' + model_id, json={'name':device, 'options':options}))['preset']
        request = dict(engine='llama.cpp', model_id=model_id, options=saved['options'])
        preview = ok(s.client.post('/api/preview', json=request))
        assert not held
        run = ok(s.client.post('/api/launch', json={**request, 'review_id':preview['review_id']}))
        argv = s.launches[-1][0]
        assert argv == preview['argv'] and set(held) == {str(target), str(projector), str(draft)}
        for flag, value in [('-md', str(draft)), ('--spec-type', 'draft-dflash2'),
                            ('--spec-draft-ngl', layers), ('--spec-draft-device', device),
                            ('--spec-draft-n-max', '7'), ('--spec-draft-sampling', 'probabilistic')]:
            assert argv.count(flag) == 1 and argv[argv.index(flag) + 1] == value
        ok(s.client.post('/api/stop', json={'expected_run_id':run['run_id']}))
        assert not held
    review = ok(s.client.post('/api/preview', json=request))
    draft.write_bytes(b'changed')
    assert s.client.post('/api/launch', json={**request, 'review_id':review['review_id']}).status_code in (409, 422)
    assert not held and len(s.launches) == 2


def test_glimmer_suggestion_requires_verified_gpu_with_full_recipe_support(gpu, tmp_path, monkeypatch):
    from test_dflash import TUNING
    from test_engine import FLAGS as OVERRIDES

    s = gpu
    monkeypatch.setattr('lmdash.windows_profile.hold_local_directory', _portable_local_file)
    target, _, _ = glimmer(tmp_path)
    model_id = s.library.add(str(target))['id']

    def target_row():
        return next(m for m in ok(s.client.get('/api/library'))['models'] if m['id'] == model_id)

    assert 'suggestion' not in target_row()
    s.gpu_flags = (*GPU_FLAGS, *DRAFT_FLAGS, '--spec-type none,draft-dflash2')
    verify(s)
    assert 'suggestion' not in target_row()
    s.gpu_flags += (*TUNING, *OVERRIDES, '--mmproj-device')
    verify(s)
    options = target_row()['suggestion']['options']
    argv = ok(s.client.post('/api/preview', json=dict(model_id=model_id, options=options)))['argv']
    assert 'draft-dflash2' in argv and '131072' in argv and argv.count('Vulkan0') == 3
