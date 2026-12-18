"""No Windows Maya runner is qualified. Don't alias Tintero or borrow Linux trust."""
from pathlib import Path

import pytest

from lmdash.windows_process import _command
from test_windows_cpu_starter import ok, setup
from test_windows_workspace_runs import start_cpu


def test_windows_maya_blocked_before_dispatch(setup):
    s = setup
    _, old = start_cpu(s)
    diagnostics = ok(s.client.get('/api/setup/status'))['diagnostics']
    assert 'Inkling 2 Mini' in diagnostics['blocked_engines']['maya']
    assert 'maya' not in ok(s.client.get('/api/library'))['engines']
    for engine in ('maya', 'tintero'):
        key = engine + ':inkling-2-mini'
        request = {'model_id': key, 'options': {'revision': 'fake', 'profile': 'dspark', 'vision': True}}
        assert s.client.post('/api/preview', json=request).status_code == 404
        assert s.client.post('/api/presets/' + key, json={'name': 'Fake', 'options': request['options']}).status_code == 404
        assert s.client.post('/api/launch', json={**request, 'review_id': 'a' * 64,
                             'expected_run_id': old['run_id']}).status_code == 404
    assert len(s.launches) == 1 and s.launches[0][2].alive()
    with pytest.raises(ValueError, match='working directory'):
        _command((r'C:\Maya\.venv\Scripts\python.exe', '-m', 'serve.server'), Path(r'C:\Maya'))


def test_maya_guarded_install_review_is_not_launch_authority(tmp_path):
    from contextlib import contextmanager
    import json
    from lmdash.windows_maya import inspect_maya_install as inspect

    root = tmp_path / 'Maya'
    files = ['.venv/Scripts/python.exe', 'serve/server.py', 'build/maya-ik2.exe', 'models/weights.gguf',
             'tokenizer/vocab.json', 'vision/encoder.exe', 'models/mmproj.gguf', 'models/mtp.safetensors']
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
    local = root / 'local'
    local.mkdir()
    plain = local / 'inkling-2-mini.json'
    draft = local / 'inkling-2-mini.dspark.json'
    cfg = dict(model_name='inkling-2-mini', exe=files[2], backend='hip', tokenizer='tokenizer',
               args=['--model', files[3], '--max-context', '32768'], reasoning_effort='minimal',
               env={'IK2_RESIDENT_ONLY': '1', 'IK2_KV': 'fp8'}, idle_unload_s=0, max_output_tokens=4096,
               vision={'exe': files[5], 'model': files[3], 'mmproj': files[6]})
    held = set()

    @contextmanager
    def guard(path):
        assert path.is_relative_to(root)
        if not path.is_file():
            raise FileNotFoundError
        held.add(path)
        try:
            yield path, (path.stat().st_size,)
        finally:
            held.remove(path)

    plain.write_text(json.dumps({**cfg, 'backend': None, 'args': [*cfg['args'], '--draft', files[-1]]}))
    with pytest.raises(ValueError, match='ROCm'), inspect(root, hold_file=guard):
        pytest.fail('accepted a generic upstream example')
    plain.write_text(json.dumps(cfg))
    draft.write_text(json.dumps({**cfg, 'args': [*cfg['args'], '--draft', files[-1]]}))
    with inspect(root, dspark=True, hold_file=guard) as profiles:
        assert held == {root / name for name in files} | {plain, draft}
        assert profiles['plain']['vision'] and profiles['dspark']['idle_unload_s'] == 0
        assert 'argv' not in profiles
    assert not held
    (root / files[-1]).unlink()
    with pytest.raises(FileNotFoundError), inspect(root, dspark=True, hold_file=guard):
        pytest.fail('drafting without weights')
    with inspect(root, hold_file=guard) as profiles:
        assert set(profiles) == {'plain'}
    plain.write_text(json.dumps({**cfg, 'exe': '../other.exe'}))
    with pytest.raises(ValueError, match='relative'), inspect(root, hold_file=guard):
        pytest.fail('escaped trusted root')
