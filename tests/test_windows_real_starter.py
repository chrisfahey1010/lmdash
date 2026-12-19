"""Native, opt-in acceptance gate: make a real response through the dashboard."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import URLError

import pytest

from lmdash.engine import STARTER_VERSION
from lmdash.windows_process import _overlapping_listeners, _tcp_table
from test_windows_process import _ExitTracker
from test_windows_runtime import Dashboard, ROOT, _environment, _foreign_listener, _private_port

pytestmark = pytest.mark.skipif(
    sys.platform != 'win32' or os.environ.get('LMDASH_WINDOWS_REAL_STARTER') != '1',
    reason='requires an opt-in native Windows x64 run with pinned engine/model downloads',
)

# Exercise the ordinary ASGI shutdown path without assuming the CI process has
# a console. The crash test kills the dashboard without using this trigger.
_SOURCE_WITH_SHUTDOWN_TRIGGER = '''
import runpy, sys
from threading import Thread
import uvicorn

original = uvicorn.Server.run
def run(server, *args, **kwargs):
    def request_shutdown():
        if sys.stdin.buffer.read(1) == b'q':
            server.should_exit = True
    Thread(target=request_shutdown, daemon=True).start()
    return original(server, *args, **kwargs)
uvicorn.Server.run = run
runpy.run_module('lmdash', run_name='__main__')
'''


@contextmanager
def source_dashboard(profile, port, *, trace=None):
    assert (ROOT / 'web/dist/index.html').is_file(), 'Build the production UI first.'
    log = profile.parent / 'real-windows-runner.log'
    bootstrap = _SOURCE_WITH_SHUTDOWN_TRIGGER
    if trace is not None:
        helper = ROOT / 'tests/windows_submission.py'
        bootstrap = ("import runpy, pathlib; from lmdash.windows_process import _api; "
                     f"runpy.run_path({str(helper)!r})['trace_submissions'](_api(), pathlib.Path({str(trace)!r}))\n"
                     + bootstrap)
    with log.open('wb') as output, subprocess.Popen(
        [sys.executable, '-c', bootstrap, 'serve', '--profile', str(profile), '--port', str(port)],
        cwd=ROOT, env=_environment(), stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
    ) as process:
        dash = Dashboard(port)
        try:
            deadline = monotonic() + 20
            while monotonic() < deadline and process.poll() is None:
                try:
                    assert dash.json('/api/health') == {'app': 'lmdash', 'status': 'ok'}
                    break
                except URLError:
                    sleep(.1)
            else:
                pytest.fail(f'Windows dashboard did not start: {log.read_text(errors="replace")}')
            yield dash, process
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=15)


def poll(read, is_done, seconds):
    deadline = monotonic() + seconds
    while True:
        value = read()
        if is_done(value):
            return value
        if monotonic() >= deadline:
            pytest.fail(f'Timed out waiting for Windows gate. Last response: {value!r}')
        sleep(.25)


def listeners_on(port):
    return tuple(row for family in (socket.AF_INET, socket.AF_INET6)
                 for row in _overlapping_listeners(_tcp_table(family), family, port))


def track_listener(port):
    rows = listeners_on(port)
    assert len(rows) == 1 and rows[0].local == ('127.0.0.1', port), rows
    return _ExitTracker(rows[0].pid)


def assert_settled(port, process):
    assert process.dead(10000), 'The model listener process did not exit.'
    # The listener's absence is a metadata check, not a connect timeout or
    # an assertion about TIME_WAIT and immediate exclusive port reuse.
    poll(lambda: listeners_on(port), lambda rows: not rows, 10)


def ready(dash, request):
    started = dash.json('/api/launch', request, timeout=40)
    run = poll(lambda: dash.json('/api/status')['run'], lambda r: r['state'] in ('ready', 'failed'), 125)
    assert run['state'] == 'ready', run
    assert run['run_id'] == started['run_id'] and run['starter_invocation'] == started['starter_invocation']
    assert run['port'] == request['starter_port'] and run['managed'] and run['starter']
    return run


def test_native_pinned_cpu_download_response_stop_shutdown_and_crash(tmp_path):
    # The profile and resulting GGUF path exercise spaces, Unicode outside the
    # usual ANSI code page, and shell metacharacters without any shell use.
    profile = tmp_path / 'LMDash Profil λ & 空'
    with _foreign_listener() as (foreign_port, accepted), source_dashboard(profile, _private_port()) as (dash, process):
        initial = dash.json('/api/setup/status')['starter']
        assert not initial['engine_downloaded'] and not initial['model_downloaded']
        asset_ids = [initial[k]['id'] for k in ('engine', 'model')]
        job = dash.json('/api/setup/starter/download', {'asset_ids': asset_ids}, status=202)
        final = poll(lambda: dash.json('/api/setup/starter/job'),
                     lambda j: j['state'] in ('complete', 'failed', 'cancelled'), 480)
        assert final['id'] == job['id'] and final['state'] == 'complete', final
        assert final['received'] == final['total'] == sum(initial[k]['size'] for k in ('engine', 'model'))
        verified = dash.json('/api/setup/starter/engine', {}, timeout=40)
        assert verified['starter']['engine_verified'] and verified['engine']['version'] == STARTER_VERSION
        launch = dash.json('/api/setup/starter/model', {}, timeout=25)['starter']['launch']
        assert launch is not None
        port = _private_port()
        # The fixed recipe rejects overrides. The verified workspace may opt
        # into drafting with this same GGUF; a preview isn't proof of drafting.
        dash.json('/api/preview', {**launch, 'options': {'mtp': True}}, status=422)
        [preset] = dash.json('/api/presets/' + launch['model_id'])['presets']
        options = preset['options']
        assert options['reasoning'] == 'off' and options['mtp'] is False
        workspace = dash.json('/api/preview', {'model_id': launch['model_id'], 'engine': 'llama.cpp',
                              'options': {**options, 'port': port, 'mtp': True}})['argv']
        assert workspace[workspace.index('--spec-type') + 1] == 'draft-mtp'
        assert workspace[workspace.index('--spec-draft-n-max') + 1] == str(options['draft_max'])
        request = {**launch, 'starter_port': port}
        preview = dash.json('/api/preview', request)
        argv = preview['argv']
        assert preview['command_format'] == 'argv' and 'command' not in preview
        assert '--spec-type' not in argv and '--spec-draft-n-max' not in argv
        assert Path(argv[0]).parent == Path(preview['working_directory'])
        expected = {'--host': '127.0.0.1', '--port': str(port), '--reasoning': 'off',
                    '--alias': initial['model']['filename'].removesuffix('.gguf')}
        assert {flag: argv[argv.index(flag) + 1] for flag in expected} == expected
        for option in (('--offline',), ('--no-op-offload',), ('--no-mmproj',), ('--no-kv-offload', '-nkvo')):
            assert any(flag in argv for flag in option), option
        layers = next(flag for flag in ('-ngl', '--gpu-layers', '--n-gpu-layers') if flag in argv)
        device = next(flag for flag in ('--device', '-dev') if flag in argv)
        model = Path(argv[argv.index('-m' if '-m' in argv else '--model') + 1])
        assert argv[argv.index(layers) + 1] == '0' and argv[argv.index(device) + 1] == 'none'
        assert model.is_relative_to(profile) and model.name == initial['model']['filename']
        dash.json('/api/launch', {**request, 'starter_port': foreign_port}, status=409)
        assert accepted == []
        run = ready(dash, request)
        proof = {'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation']}
        dash.json('/api/setup/starter/test', {**proof, 'expected_run_id': 'a' * 32}, status=409)
        # A socket health reply is not inference. Require a real, bounded chat
        # completion and keep its text out of CI logs.
        code, _, body = dash.request('/api/setup/starter/test', proof, timeout=25)
        assert code == 200, body
        text = json.loads(body)['response']
        assert isinstance(text, str) and text.strip()
        dash.json('/api/stop', {'expected_run_id': 'a' * 32}, status=409)
        with track_listener(port) as model_process:
            stopped = dash.json('/api/stop', {'expected_run_id': run['run_id']}, timeout=10)
            assert stopped['state'] == 'idle' and not stopped['managed']
            assert_settled(port, model_process)
        assert accepted == []
        print(f'Windows starter {verified["engine"]["version"]}: real completion, exact Stop, and port release.')

        quit_port = _private_port()
        ready(dash, {**request, 'starter_port': quit_port})
        with track_listener(quit_port) as model_process:
            assert process.stdin is not None
            process.stdin.write(b'q')
            process.stdin.flush()
            assert process.wait(timeout=15) == 0
            assert_settled(quit_port, model_process)
        assert 'Application shutdown complete' in (profile / 'logs' / 'dashboard.log').read_text(encoding='utf-8')

    with _foreign_listener() as (foreign_port, accepted), source_dashboard(profile, _private_port()) as (dash, process):
        status = dash.json('/api/setup/status')['starter']
        assert status['model_id'] == launch['model_id'] and not status['engine_verified']
        launch = dash.json('/api/setup/starter/engine', {}, timeout=40)['starter']['launch']
        crash_port = _private_port()
        run = ready(dash, {**launch, 'starter_port': crash_port})
        with track_listener(crash_port) as model_process:
            process.kill()
            process.wait(timeout=15)
            assert_settled(crash_port, model_process)
        assert accepted == []
        print('Windows source shutdown and forced exit released the owned inference ports.')

    with source_dashboard(profile, _private_port()) as (dash, _):
        assert dash.json('/api/status')['run']['state'] == 'idle'
        dash.json('/api/stop', {'expected_run_id': run['run_id']}, status=409)
