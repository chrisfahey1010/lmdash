"""Strata Control contract with private files and disposable HTTP workers."""
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

from test_windows_cpu_starter import Worker, free_port, ok, setup
from test_windows_workspace_runs import start_cpu


def test_windows_prepared_profile_import_review_and_owned_readiness(setup, tmp_path):
    from lmdash import windows_runtime

    s = setup
    _, old = start_cpu(s)
    weights = s.library.models()[0]['path']
    root = tmp_path / 'Private control'
    root.mkdir()
    source = root / 'sample.json'
    engine = root / 'engine.exe'
    engine.write_bytes(b'fixture engine')
    cfg = {'exe': str(engine), 'model_name': 'flash', 'args': ['--native', weights, '--kv', 'fp16', '--max-context', '8192'],
           'env': {'STRATA_RESIDENT_PIN': '0'}, 'open_browser': True}
    cfg['args_written'] = list(cfg['args'])  # generated baseline, not an extra argument layer
    original = json.dumps(cfg).encode()
    source.write_bytes(original)
    state = SimpleNamespace(calls=[], version='0.2.30', revision='native-1', valid=True, held=0, launches=[])

    @contextmanager
    def trusted():
        state.held += 1
        try:
            yield 'verified-control-and-dependencies'
        finally:
            state.held -= 1

    @contextmanager
    def hold(path):
        assert state.held
        yield Path(path), sha256(Path(path).read_bytes()).hexdigest()

    @contextmanager
    def snapshot(folder, data):
        path = folder / ('strata-' + sha256(data).hexdigest() + '.json')
        if not path.exists():
            path.write_bytes(data)
        with hold(path) as current:
            if path.read_bytes() != data:
                raise ValueError('Changed fixture snapshot')
            yield current

    def probe(argv, cwd, timeout):
        assert state.held and cwd == root / 'python' and timeout <= 10
        assert argv[:4] == (str(cwd / 'python.exe'), '-B', '-s', str(root / 'strata.py'))
        args = argv[4:]
        assert args[0] in ('--version', 'profile', 'serve', 'doctor')
        state.calls.append(args)
        if state.version == 'missing':
            raise FileNotFoundError('private-path')
        if args == ('--version',):
            return f'strata {state.version} (build 0.1.79; python 3.12.15 at private)'
        assert args[-2:] == ('--output', 'json')
        if args[:2] == ('profile', 'list'):
            result = {'profiles': [{'id': 'flash', 'revision': state.revision, 'source_config': str(source)}]}
        elif args[0] == 'doctor':
            assert Path(args[2]) != source
            result = {'report': {'ok': state.valid}}
        else:
            assert args[0] == 'serve' and '--plan' in args and '--offline' in args
            native = args[2] == 'flash'
            path = source if native else Path(args[2])
            current = json.loads(path.read_bytes())
            result = {'plan': {'source_config': str(path), 'model_name': 'flash', 'profile': 'flash' if native else None,
                              'profile_revision': state.revision if native else None, 'engine_exe': str(engine),
                              'engine_argv': current['args'] + current.get('user_args', []),
                              'effective': {'host': '127.0.0.1', 'offline': True, 'parallel': 2, 'port': s.port}}}
        return json.dumps(dict(ok=True, schema_version=1, **result))

    def launch(argv, cwd):
        assert state.held and argv[4:6] == ('serve', '--profile') and '--offline' in argv and '--plan' not in argv
        worker = Worker(s.port)
        state.launches.append((list(argv), cwd, worker))
        return worker

    adapter = windows_runtime.WindowsStrata(root, tmp_path, hold_install=trusted, hold_file=hold, snapshot=snapshot,
                    probe=probe, launch=launch, approved={str(source): sha256(original).hexdigest()})
    s.config.strata = adapter
    s.runs.prepared = s.config.prepared_engines()
    s.backend.engines = windows_runtime.EngineCatalog(s.config, *s.runs.prepared)
    assert not ok(s.client.get('/api/library'))['engines']['strata']['available'] and not state.calls
    state.version = 'missing'
    failed = s.client.post('/api/setup/workspace/strata/verify', json={})
    assert failed.status_code == 422 and 'private-path' not in failed.text
    state.version = '0.2.31'
    with pytest.raises(ValueError, match='version'):
        adapter.verify()
    state.version = '0.2.30'
    ok(s.client.post('/api/setup/workspace/strata/verify', json={}))
    calls = list(state.calls)
    catalog = ok(s.client.get('/api/library'))
    assert state.calls == calls and len(catalog['model_entries']) == 1
    assert catalog['model_entries'][0]['targets']['strata'] == ['strata:flash']
    assert str(source) not in str(catalog) and 'STRATA_RESIDENT_PIN' not in str(catalog)
    revision = catalog['models'][-1]['revision']
    options = dict(revision=revision, context=16384, kv='int8', parallel=2, drafting='off', port=s.port,
                   vram_reserve_mib=0, conversation_cache_mib=256)
    req = dict(model_id='strata:flash', engine='strata', options=options)
    preview = ok(s.client.post('/api/preview', json=req))
    argv = preview['argv']
    private = Path(argv[6])
    data = private.read_bytes()
    assert sha256(data).hexdigest() in private.name and private.parent == tmp_path
    assert json.loads(data)['env'] == cfg['env'] and json.loads(data)['open_browser'] is False
    assert preview['settings']['context'] == 16384 and source.read_bytes() == original
    payload = dict(**req, expected_run_id=old['run_id'], review_id=preview['review_id'])
    ok(s.client.post('/api/setup/workspace/strata/verify', json={}))
    assert s.client.post('/api/launch', json=payload).status_code == 409
    payload['review_id'] = ok(s.client.post('/api/preview', json=req))['review_id']
    private.write_bytes(b'replaced')
    assert s.client.post('/api/launch', json=payload).status_code == 422 and private.read_bytes() == b'replaced'
    private.write_bytes(data)
    source.rename(root / 'moved.json')
    missing = s.client.post('/api/launch', json=payload)
    assert missing.status_code == 422 and str(root) not in missing.text
    (root / 'moved.json').rename(source)
    state.valid = False
    assert s.client.post('/api/launch', json=payload).status_code == 422
    state.valid = True
    state.revision = 'changed'
    assert s.client.post('/api/launch', json=payload).status_code in (422, 409)
    state.revision = 'native-1'
    assert s.launches[0][2].alive() and not state.launches and not state.held
    run = ok(s.client.post('/api/launch', json=payload))
    assert not s.launches[0][2].alive() and state.held and run['engine'] == 'strata'
    launched, cwd, worker = state.launches[0]
    assert launched == argv and str(cwd) == preview['working_directory']
    worker.metadata = {'/health': {'loaded': True, 'service': 'strata'},
                       '/v1/models': {'data': [{'id': 'flash', 'meta': {'n_ctx': 16384}}]},
                       '/metrics': {'engine': {'kv': 'int8'}}}
    worker.peer_owned = False
    assert ok(s.client.get('/api/status'))['run']['state'] == 'loading' and not worker.requests
    worker.peer_owned = True
    for record, field, bad in [(worker.metadata['/health'], 'loaded', False),
                               (worker.metadata['/v1/models']['data'][0], 'id', 'other'),
                               (worker.metadata['/v1/models']['data'][0]['meta'], 'n_ctx', 4096),
                               (worker.metadata['/metrics']['engine'], 'kv', 'fp16')]:
        good, record[field] = record[field], bad
        assert ok(s.client.get('/api/status'))['run']['state'] == 'loading'
        record[field] = good
    assert ok(s.client.get('/api/status'))['run']['state'] == 'ready'
    ok(s.client.post('/api/stop', json={'expected_run_id': run['run_id']}))
    assert not worker.alive() and not state.held and source.read_bytes() == original
    # No handoff: a parent exiting before its worker serves must settle the
    # entire Job. Never probe a replacement listening on the same port.
    s.port = free_port()  # Earlier HTTP connections can still be in TIME_WAIT.
    options['port'] = s.port
    payload = dict(**req, expected_run_id=None, review_id=ok(s.client.post('/api/preview', json=req))['review_id'])
    second = ok(s.client.post('/api/launch', json=payload))
    state.launches[-1][2].stop()
    unrelated = Worker(s.port)
    try:
        failed = ok(s.client.get('/api/status'))['run']
        assert failed['run_id'] == second['run_id'] and failed['state'] == 'failed'
        assert not failed['managed'] and not state.held and unrelated.accepts == 0 and unrelated.alive()
    finally:
        unrelated.stop()


def test_no_unqualified_strata_or_browser_runner(setup):
    s = setup
    info = ok(s.client.get('/api/setup/status'))
    assert 'Strata' in info['diagnostics']['blocked_engines']['strata']
    assert 'strata' not in ok(s.client.get('/api/library'))['engines']
    path = '/api/setup/workspace/strata/verify'
    assert s.client.post(path, json={}).status_code == 409
    assert s.client.post(path, json={'root': 'C:/private'}).status_code == 422
    assert s.client.post('/api/preview', json={'model_id': 'strata:flash', 'options': {}}).status_code == 404
    assert not s.launches


@pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows NTFS')
def test_native_strata_private_snapshot(tmp_path):
    from test_windows_profile import _system
    from lmdash.settings import UnsafeProfile
    from lmdash.windows_profile import hold_strata_config, open_profile

    with open_profile(tmp_path / 'profile') as profile:
        with hold_strata_config(profile.paths.state, b'{}') as (path, identity):
            with pytest.raises(OSError):
                path.write_bytes(b'[]')
        with hold_strata_config(profile.paths.state, b'{}') as current:
            assert current == (path, identity)
        path.write_bytes(b'[]')
        with pytest.raises(ValueError, match='changed'), hold_strata_config(profile.paths.state, b'{}'):
            pytest.fail('used changed snapshot')
        path.write_bytes(b'{}')
        _system('icacls.exe', path, '/grant', '*S-1-1-0:F')
        with pytest.raises(UnsafeProfile), hold_strata_config(profile.paths.state, b'{}'):
            pytest.fail('reused an exposed snapshot')
