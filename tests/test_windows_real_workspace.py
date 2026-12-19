"""Native source workspace CPU gate (not an installer or physical-GPU gate)."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from lmdash.endpoints import ListenerKind, LoopbackEndpoint, _probe_json
from lmdash.windows_process import _ESTABLISHED, _tcp_table, port_available
from test_windows_real_starter import assert_settled, listeners_on, poll, source_dashboard, track_listener
from test_windows_runtime import ROOT, _environment, _foreign_listener, _gguf, _private_port
from workspace_fixture_models import CONTEXT, MAX_TOKENS, PROMPT, download_models
from windows_submission import assert_submitted


def setup_asset(dash, *, gpu=False):
    status = dash.json('/api/setup/status')['workspace']['gpu' if gpu else 'cpu']
    if status['state'] == 'missing':
        prefix = '/api/setup/workspace/gpu' if gpu else '/api/setup/starter'
        body = {} if gpu else {'asset_ids': [status['asset']['id']]}
        started = dash.json(prefix + '/download', body, status=202)
        done = poll(lambda: dash.json(prefix + '/job'),
                    lambda job: job and job['state'] in ('cancelled', 'complete', 'failed'), 480)
        assert done['id'] == started['id'] and done['state'] == 'complete', done
        assert done['total'] == done['received'] == status['asset']['size']
    path = '/api/setup/workspace/gpu/verify' if gpu else '/api/setup/starter/engine'
    return dash.json(path, {}, timeout=50)['workspace']['gpu' if gpu else 'cpu']


def import_request(dash, path: Path, *, alias: str, port: int, layers: str = '0'):
    model = dash.json('/api/library/add', {'path': str(path)})['model']
    assert model['available'] and model['path'] == str(path)
    return {'model_id': model['id'], 'engine': 'llama.cpp',
            'options': {'alias': alias, 'context': CONTEXT, 'port': port, 'gpu_layers': layers}}


def browser_workspace(dash, path, port, action):
    result = subprocess.run(['node', str(ROOT / 'web/tests/actual-windows-workspace.mjs'), dash.origin,
                             str(path), str(port), action], cwd=ROOT, env=_environment(), check=True,
                            stdout=subprocess.PIPE, encoding='utf-8', timeout=120)
    return json.loads(result.stdout)


def assert_save_without_switch(dash, first, saved, receipt):
    config = first['configuration']
    assert config['preset_id'] == saved['id']
    assert config['options'] == receipt['options'] == {**saved['options'], 'top_k': 22}
    presets = dash.json('/api/presets/' + config['model_id'])['presets']
    assert next(p for p in presets if p['id'] == config['preset_id'])['options'] == config['options']
    assert config['options']['temperature'] == 0 and config['options']['top_k'] == 22
    route = '/api/presets/' + config['model_id']
    changed = {**config['options'], 'top_p': 0.7}
    updated = dash.json(route + '/' + saved['id'], {'options': changed})['preset']
    assert updated == {**saved, 'options': changed} and updated in dash.json(route)['presets']
    active = dash.json('/api/status')['run']
    assert active['run_id'] == first['run_id'] and active['configuration'] == config


def review_start(dash, requested, current=None):
    preview = dash.json('/api/preview', requested)
    assert preview['command_format'] == 'argv' and 'command' not in preview
    assert Path(preview['argv'][0]).parent == Path(preview['working_directory'])
    assert len(preview['review_id']) == 64
    run = dash.json('/api/launch', {**requested, 'review_id': preview['review_id'], 'expected_run_id': current}, timeout=50)
    return preview, run


def wait_ready(dash, port):
    run = poll(lambda: dash.json('/api/status')['run'], lambda r: r['state'] in ('ready', 'failed'), 125)
    assert run['state'] == 'ready', run
    assert run['managed'] and not run.get('starter') and run['port'] == port
    return run


def real_completion(dash, run):
    port, token = run['port'], run['run_id']
    (listener,) = listeners_on(port)
    assert listener.local == ('127.0.0.1', port)
    payload = json.dumps({'model': run['name'], 'messages': [{'role': 'user', 'content': PROMPT}],
                          'max_tokens': MAX_TOKENS, 'temperature': 0, 'stream': False}).encode('ascii')

    def connected(peer):
        matches = [row for row in _tcp_table(socket.AF_INET)
                   if row.local == peer.getpeername() and row.remote == peer.getsockname() and row.state == _ESTABLISHED]
        assert len(matches) == 1 and matches[0].pid == listener.pid
        assert listeners_on(port) == (listener,)

    def content(body):
        message = json.loads(body)['choices'][0]['message']['content']
        assert isinstance(message, str) and message.strip() and len(message) < 1024
        return message

    with track_listener(port) as process:
        error, models = _probe_json(LoopbackEndpoint(port), ListenerKind.RUNNING_SERVER, '/v1/models',
                                    lambda body: json.loads(body)['data'], timeout=10, connected=connected)
        assert error is None and any(row['id'] == run['name'] for row in models)
        error, text = _probe_json(LoopbackEndpoint(port), ListenerKind.RUNNING_SERVER, '/v1/chat/completions',
                                  content, timeout=35, post=payload, connected=connected)
        assert error is None and text and not process.dead(0)
        assert listeners_on(port) == (listener,) and dash.json('/api/status')['run']['run_id'] == token


def stop_and_track(dash, run):
    with track_listener(run['port']) as tracked:
        assert dash.json('/api/stop', {'expected_run_id': run['run_id']}, timeout=20)['state'] == 'idle'
        assert_settled(run['port'], tracked)


@pytest.mark.skipif(os.environ.get('LMDASH_WINDOWS_REAL_WORKSPACE') != '1', reason='native Windows workspace gate is opt-in')
def test_native_imported_cpu_workspace_browser_switch_restore_stop(tmp_path):
    assert sys.platform == 'win32', 'LMDASH_WINDOWS_REAL_WORKSPACE requires native Windows.'
    paths = download_models(tmp_path / 'Pinned workspaces λ & 空')
    profile = tmp_path / 'Fresh Windows profile λ'
    first_port = _private_port()
    trace = tmp_path / 'native-submissions.jsonl'
    with source_dashboard(profile, _private_port(), trace=trace) as (dash, process):
        assert setup_asset(dash)['state'] == 'verified'
        assert dash.json('/api/setup/status')['starter']['model_id'] is None
        saved = browser_workspace(dash, paths[0], first_port, '--save')
        assert not trace.exists() and dash.json('/api/status')['run']['state'] == 'idle'
        process.stdin.write(b'q')
        process.stdin.flush()
        assert process.wait(timeout=15) == 0

    with _foreign_listener() as (foreign_port, accepted), source_dashboard(
            profile, _private_port(), trace=trace) as (dash, _):
        assert dash.json('/api/setup/status')['workspace']['cpu']['state'] == 'unchecked'
        assert setup_asset(dash)['state'] == 'verified'
        assert saved in dash.json('/api/presets/' + saved['model_id'])['presets']
        # SmolLM2, not the MTP-capable guided Qwen, is the no-tensor negative.
        rejected = dash.json('/api/preview', {'model_id': saved['model_id'], 'engine': 'llama.cpp',
                             'options': {**saved['options'], 'mtp': True}}, status=422)
        assert 'MTP' in rejected['detail']
        receipt = browser_workspace(dash, paths[0], first_port, saved['id'])
        first = wait_ready(dash, first_port)
        assert first['mode'] == 'cpu' and first['run_id'] == receipt['run_id']
        assert_submitted(trace, receipt, listeners_on(first_port)[0].pid)
        real_completion(dash, first)
        with track_listener(first_port) as original:
            assert_save_without_switch(dash, first, saved, receipt)
            assert not original.dead(0) and len(trace.read_text(encoding='utf-8').splitlines()) == 1
        second_port = _private_port()
        second_request = import_request(dash, paths[1], alias='Second workspace', port=foreign_port)
        denied = dash.json('/api/preview', second_request)
        dash.json('/api/launch', {**second_request, 'review_id': denied['review_id'], 'expected_run_id': first['run_id']}, status=409)
        assert accepted == [] and dash.json('/api/status')['run']['run_id'] == first['run_id']
        second_request['options'].update(port=second_port, top_k=19, temperature=0.2)
        with track_listener(first_port) as tracked_first:
            reviewed, started = review_start(dash, second_request, first['run_id'])
            assert_settled(first_port, tracked_first)
        second = wait_ready(dash, second_port)
        assert second['run_id'] == started['run_id'] and second['mode'] == 'cpu'
        assert_submitted(trace, reviewed, listeners_on(second_port)[0].pid)
        real_completion(dash, second)

        # Valid import metadata, no tensors. The exact engine must reject this
        # replacement without requiring OOM, driver trouble, or a fake worker.
        bad = import_request(dash, _gguf(tmp_path / 'No tensors λ.gguf'), alias='Deterministic failure', port=_private_port())
        with track_listener(second_port) as tracked_second:
            _, replacement = review_start(dash, bad, second['run_id'])
            assert_settled(second_port, tracked_second)
        failed = poll(lambda: dash.json('/api/status')['run'], lambda r: r['state'] == 'failed', 125)
        assert failed['run_id'] == replacement['run_id'] and not failed['managed']
        assert failed['previous']['port'] == second_port and failed['previous']['name'] == second['name']
        # Windows can retain TIME_WAIT after a completed request. Do not
        # bypass the bind check or contact anything while waiting for release.
        poll(lambda: port_available(second_port), bool, 270)
        subprocess.run(['node', str(ROOT / 'web/tests/actual-windows-workspace.mjs'), dash.origin,
                        '--restore', str(second_port), failed['run_id']], cwd=ROOT, env=_environment(), check=True, timeout=120)
        current = wait_ready(dash, second_port)
        assert current['run_id'] not in (second['run_id'], failed['run_id']) and current['mode'] == 'cpu'
        assert current['configuration'] == second['configuration']
        assert_submitted(trace, reviewed, listeners_on(second_port)[0].pid)
        real_completion(dash, current)
        stop_and_track(dash, current)
        assert accepted == []
    print('Native workspace source: production UI, two real imported-model CPU completions, rejected foreign port, Switch/Restore and Stop.')


@pytest.mark.skipif(os.environ.get('LMDASH_WINDOWS_REAL_SPLIT') != '1', reason='offline native split gate is opt-in')
def test_native_offline_cpu_import_split_completion_and_stop(tmp_path):
    """Use a reviewed lab shard set and extracted CPU package. Never download or modify either."""
    from contextlib import ExitStack
    from hashlib import file_digest
    from lmdash.library import _parts
    from lmdash.windows_profile import hold_local_file

    assert sys.platform == 'win32'
    hashes = os.environ['LMDASH_WINDOWS_SPLIT_SHA256'].split(',')
    with ExitStack() as held:
        last = held.enter_context(hold_local_file(os.environ['LMDASH_WINDOWS_SPLIT_LAST']))
        parts = _parts(last)[1]
        assert len(parts) == len(hashes) > 1 and last == parts[-1]
        for part, digest in zip(parts, hashes, strict=True):
            file = held.enter_context(hold_local_file(part))
            with file.open('rb') as stream:
                assert file_digest(stream, 'sha256').hexdigest() == digest
        dash, _ = held.enter_context(source_dashboard(tmp_path / 'Split profile', _private_port()))
        route = '/api/setup/workspace/local'
        source = {'path': os.environ['LMDASH_WINDOWS_CPU_FOLDER'], 'backend': 'cpu'}
        plan = dash.json(route, source, timeout=45)
        assert dash.json(route, {**source, 'review_id': plan['review_id']}, timeout=45) == plan
        assert dash.json('/api/setup/status')['workspace']['cpu']['state'] == 'unchecked'
        assert dash.json('/api/setup/starter/engine', {}, timeout=50)['workspace']['cpu']['state'] == 'verified'
        model = dash.json('/api/library/add', {'path': str(last)}, timeout=60)['model']
        assert model['available'] and model['path'] == str(parts[0])
        assert len(dash.json('/api/library')['models']) == 1
        port = _private_port()
        request = {'model_id': model['id'], 'engine': 'llama.cpp', 'options': {
            'alias': 'Split review', 'context': CONTEXT, 'port': port, 'gpu_layers': '0'}}
        preview, started = review_start(dash, request)
        assert str(parts[0]) in preview['argv'] and str(last) not in preview['argv']
        ready = wait_ready(dash, port)
        assert ready['run_id'] == started['run_id']
        real_completion(dash, ready)
        stop_and_track(dash, ready)
