"""Source boot gate: real server and built assets; POSIX only substitutes filesystem guards."""

from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Event, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = sys.platform == 'win32'


@contextmanager
def _portable_profile(root):
    """A harness for API behavior only. Never used by the native test."""
    from lmdash.settings import FileSnapshot, ProfilePaths

    root = _portable_path(root)

    class Profile:
        paths = ProfilePaths(root / 'config.toml', root / 'data', root / 'state')
        log_dir = root / 'logs'

        def read_config(self):
            try:
                return FileSnapshot(self.paths.config_path.read_bytes(), ())
            except FileNotFoundError:
                return None

        def publish_config(self, raw, *, expected=None):
            assert expected is None
            with self.paths.config_path.open('xb') as file:
                file.write(raw)

        def check_catalog(self):
            pass


    root.mkdir(exist_ok=True)
    profile = Profile()
    for directory in (profile.paths.data, profile.paths.state, profile.log_dir):
        directory.mkdir(exist_ok=True)
    yield profile


@contextmanager
def _portable_local_file(path):
    yield _portable_path(path)


def _portable_path(path):
    from lmdash.settings import UnsafeProfile

    if '/./' in os.fspath(path):
        raise UnsafeProfile('Use the exact path, not a path alias.')
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Use an absolute local GGUF path.')
    return path


def guarded_cli():
    # Prohibit Linux runtime imports, discovery subprocesses, procfs and outbound
    # connections inside the real dashboard process, even for an explicit request.
    import builtins
    import runpy
    from types import ModuleType

    linux = {'fcntl', 'lmdash.setup', 'lmdash.setup_dashboard', 'lmdash.starter_assets',
             'lmdash.supervisor', 'lmdash.runs', 'lmdash.services', 'lmdash._listener_metadata',
             'lmdash.endpoints', 'lmdash.package_desktop'}
    original_import = builtins.__import__

    def checked_import(name, globals=None, locals=None, fromlist=(), level=0):
        package = (globals or {}).get('__package__', '')
        qualified = f'{package}.{name}' if level == 1 and name else package if level == 1 else name
        if qualified in linux or any(f'{qualified}.{part}' in linux for part in (fromlist or ())):
            raise AssertionError(f'Unexpected Linux import: {qualified} {fromlist}')
        return original_import(name, globals, locals, fromlist, level)

    def audit(event, args):
        if event == 'socket.connect' and NATIVE and args[1] in private_socket_pair:
            return
        if event in {'subprocess.Popen', 'os.system', 'socket.connect', 'socket.getaddrinfo'}:
            raise AssertionError(f'Unexpected subprocess or outbound network activity: {event}')
        if event in {'open', 'os.listdir', 'os.scandir'} and isinstance(args[0], (str, bytes)):
            path = os.fsdecode(args[0]).replace('\\', '/').lower()
            if path.startswith(('/proc/', '/sys/')) or path in ('/proc', '/sys'):
                raise AssertionError(f'Unexpected Linux filesystem access: {path}')
            if 'unscanned model folder' in path and event in {'os.listdir', 'os.scandir'}:
                raise AssertionError(f'Unrequested model directory scan: {path}')

    # CPython's socketpair fallback on Windows uses a private TCP loopback
    # connection for asyncio's wakeup pipe. Whitelist only the exact ephemeral
    # address successfully bound by a socket *inside* socketpair().
    private_socket_pair = set()
    original_socketpair = socket.socketpair
    original_bind = socket.socket.bind

    def socketpair(*args, **kwargs):
        def track_bind(sock, addr):
            original_bind(sock, addr)
            if addr == ('127.0.0.1', 0) or addr == ('localhost', 0):
                private_socket_pair.add(sock.getsockname())

        socket.socket.bind = track_bind
        try:
            return original_socketpair(*args, **kwargs)
        finally:
            socket.socket.bind = original_bind
            private_socket_pair.clear()

    if NATIVE:
        socket.socketpair = socketpair
    builtins.__import__ = checked_import
    sys.addaudithook(audit)
    if NATIVE:
        runpy.run_module('lmdash', run_name='__main__')
    else:
        profile = sys.modules['lmdash.windows_profile'] = ModuleType('lmdash.windows_profile')
        profile.open_profile = _portable_profile
        profile.open_local_gguf = _portable_local_file
        from lmdash.__main__ import dashboard_app
        from lmdash.windows_runtime import main

        main(dashboard_app)


def _private_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@contextmanager
def _foreign_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        sock.settimeout(.05)
        accepted = []
        done = Event()

        def count():
            while not done.is_set():
                try:
                    peer, _ = sock.accept()
                except TimeoutError:
                    continue
                accepted.append(True)
                peer.close()

        thread = Thread(target=count)
        thread.start()
        try:
            yield sock.getsockname()[1], accepted
        finally:
            done.set()
            thread.join()


class Dashboard:
    def __init__(self, port):
        self.port = port
        self.origin = f'http://127.0.0.1:{port}'
        self.opener = build_opener(ProxyHandler({}))

    def request(self, path, body=None, *, headers=None):
        header = ({'Content-Type': 'application/json', 'X-LMDash-Request': '1'}
                  if body is not None else {})
        header.update(headers or {})
        request = Request(self.origin + path,
                          data=None if body is None else json.dumps(body).encode(), headers=header)
        try:
            response = self.opener.open(request, timeout=2)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def json(self, path, body=None, *, status=200, headers=None):
        code, info, raw = self.request(path, body, headers=headers)
        assert code == status, (path, code, raw)
        assert info.get_content_type() == 'application/json', (path, raw)
        return json.loads(raw)


def _command(profile, port):
    return [sys.executable, '-c', "import runpy, sys; runpy.run_path(sys.argv.pop(1))['guarded_cli']()",
            str(Path(__file__).resolve()), 'serve', '--profile', str(profile), '--port', str(port)]


def _environment():
    return {key: value for key, value in os.environ.items() if key not in {'PYTHONPATH', 'PYTHONHOME'}}


@contextmanager
def _dashboard(profile, port):
    build = ROOT / 'web/dist/index.html'
    if not build.is_file():
        if NATIVE:
            pytest.fail('Build the production Vite UI before running the Windows gate.')
        pytest.skip('Build the production Vite UI to exercise the Windows source boot API on Ubuntu.')
    log = profile.parent / 'source-smoke.log'
    with log.open('wb') as output, subprocess.Popen(_command(profile, port), cwd=ROOT, env=_environment(),
                                                   stdout=output, stderr=subprocess.STDOUT) as process:
        dashboard = Dashboard(port)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    assert dashboard.json('/api/health') == {'app': 'lmdash', 'status': 'ok'}
                    break
                except URLError:
                    time.sleep(.05)
            else:
                pytest.fail(f'Dashboard did not boot (exit={process.poll()}):\n{log.read_text(errors="replace")}')
            yield dashboard
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)


class _Index(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.assets = {}
        self.feed(html.decode())

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'script' and values.get('type') == 'module':
            self.assets[values['src']] = 'js'
        if tag == 'link' and values.get('rel') == 'stylesheet':
            self.assets[values['href']] = 'css'


def test_boot_serves_built_ui_and_windows_status_without_probing(tmp_path):
    profile = tmp_path / 'LMDash Profil é 空'
    with _foreign_listener() as (foreign, accepted), _dashboard(profile, _private_port()) as dashboard:
        # Even a manual probe request to a listening port is unsupported.
        state = dashboard.json('/api/status')
        setup = dashboard.json('/api/setup/status')
        assert state['capabilities'] == setup['capabilities']
        assert setup['capabilities']['platform'] == 'windows'
        for key in ('model_launch', 'starter', 'observe', 'integrations', 'scan', 'telemetry'):
            feature = setup['capabilities'][key]
            assert feature['available'] is False and feature['reason'] == 'windows_boot_only' and feature['detail']
        assert setup['capabilities']['presets'] == {'available': True, 'reason': None, 'detail': None}
        assert not state['services'] and state['run']['state'] == 'idle'
        assert not setup['legacy'] and setup['engine']['state'] == 'unsupported'
        assert dashboard.json('/api/library')['models'] == []
        assert dashboard.json('/api/setup/test-connection', {'port': foreign}, status=409)['reason'] == 'windows_boot_only'
        code, headers, index = dashboard.request('/')
        assert code == 200 and headers.get_content_type() == 'text/html'
        dist = ROOT / 'web/dist'
        assert index == (dist / 'index.html').read_bytes()
        assets = _Index(index).assets
        assert set(assets.values()) == {'js', 'css'}
        for path, extension in assets.items():
            code, headers, body = dashboard.request(path)
            assert code == 200 and headers.get_content_type() != 'text/html' and path.endswith('.' + extension)
            assert body == (dist / path.lstrip('/')).read_bytes()
        log = profile / 'logs' / 'dashboard.log'
        assert 'Application startup complete' in log.read_text(encoding='utf-8')
    assert accepted == []


def _gguf(path):
    def text(value):
        return len(value).to_bytes(8, 'little') + value

    # Valid, synthetic GGUF metadata. No tensors or inference claims.
    path.write_bytes(b'GGUF\x03\0\0\0' + bytes(8) + (1).to_bytes(8, 'little')
                     + text(b'general.architecture') + (8).to_bytes(4, 'little') + text(b'llama'))
    return path


def test_catalog_and_basic_preset_persist_without_an_engine(tmp_path):
    profile = tmp_path / 'LMDash Profil é 空'
    models = tmp_path / 'Unscanned Model Folder'
    models.mkdir()
    model_path = _gguf(models / 'Text model λ 空.gguf')
    _gguf(models / 'Do not auto-scan.gguf')
    port = _private_port()
    options = {'alias': 'Fixture λ', 'context': 3072, 'gpu_layers': '0', 'port': 8221}
    with _dashboard(profile, port) as dashboard:
        assert dashboard.json('/api/library')['models'] == []  # no automatic scan
        literal = f'{model_path.parent}{os.sep}.{os.sep}{model_path.name}'
        dashboard.json('/api/library/add', {'path': literal}, status=422)
        assert dashboard.json('/api/library')['models'] == []
        model = dashboard.json('/api/library/add', {'path': str(model_path)})['model']
        assert model['available'] and Path(model['path']) == model_path
        path = f"/api/presets/{model['id']}"
        preset = dashboard.json(path, {'name': 'Private 空', 'options': options})['preset']
        assert {k: preset['options'][k] for k in options} == options
        assert dashboard.json('/api/setup/recheck', {})['model']['state'] == 'available'
        invalid = ({'context': True}, {'gpu_layers': 'all'}, {'port': port}, {'mtp': True})
        for override in invalid:
            dashboard.json(path, {'name': 'Invalid', 'options': {**options, **override}}, status=422)
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(dashboard.json, path, {'name': f'Parallel {i}', 'options': options})
                       for i in range(4)]
            ids = {future.result()['preset']['id'] for future in futures}
            assert len(ids) == len(futures)
        updated = dashboard.json(f'{path}/{preset["id"]}', {'options': {**options, 'context': 4096}})['preset']
    with _dashboard(profile, _private_port()) as dashboard:
        assert [item['id'] for item in dashboard.json('/api/library')['models']] == [model['id']]
        presets = {item['id']: item for item in dashboard.json(path)['presets']}
        assert presets[updated['id']] == updated and updated['options']['context'] == 4096
        assert ids.issubset(presets) and all(item['name'] != 'Invalid' for item in presets.values())


def test_unsupported_api_never_dispatches_or_probes(tmp_path):
    profile = tmp_path / 'Empty profile'
    with _foreign_listener() as (foreign, accepted), _dashboard(profile, _private_port()) as dash:
        identity = '0' * 32
        # Valid bodies for each otherwise operational Linux route.
        blocked = {
            'model_launch': [('/preview', {'model_id': identity, 'options': {}}),
                             ('/launch', {'model_id': identity, 'options': {}, 'expected_run_id': identity}),
                             ('/restore', {'expected_run_id': identity}), ('/stop', {'expected_run_id': identity}),
                             ('/library/not-present/strata-check', {}), ('/logs', None),
                             ('/setup/engine', {'candidate_id': 'configured'})],
            'starter': [('/setup/starter/job', None), ('/setup/starter/download', {'asset_ids': ['llama-cpu']}),
                        ('/setup/starter/cancel', {'job_id': identity}), ('/setup/starter/engine', {}),
                        ('/setup/starter/model', {}), ('/setup/starter/recovery', {'asset_id': 'llama-cpu'}),
                        ('/setup/starter/test', {'expected_run_id': identity, 'expected_invocation_id': identity})],
            'observe': [('/setup/test-connection', {'port': foreign}), ('/setup/connect', {'port': foreign})],
            'integrations': [('/setup/integrations/comfyui/test', {'port': foreign}),
                             ('/setup/integrations/comfyui/connect', {'port': foreign}), ('/services/comfyui/start', {})],
            'scan': [('/library/scan', {})],
        }
        caps = dash.json('/api/status')['capabilities']
        original = (profile / 'config.toml').read_bytes()
        for feature, routes in blocked.items():
            issue = {key: caps[feature][key] for key in ('detail', 'reason')}
            for path, body in routes:
                assert dash.json('/api' + path, body, status=409) == issue
        assert not dash.json('/api/library')['models']
        assert not list((profile / 'state').iterdir())
        assert (profile / 'config.toml').read_bytes() == original
    assert accepted == []


def test_windows_retains_local_request_checks(tmp_path):
    with _dashboard(tmp_path / 'profile', _private_port()) as dash:
        dash.json('/api/health', status=403, headers={'Host': 'not-local.test'})
        dash.json('/api/setup/recheck', {}, status=403, headers={'Origin': 'https://not-local.test'})
        dash.json('/api/setup/recheck', {}, status=403, headers={'X-LMDash-Request': '0'})
        dash.json('/api/setup/recheck', {}, status=415, headers={'Content-Type': 'text/plain'})
        dash.json('/api/setup/recheck', {'too_large': 'x' * (64 * 1024)}, status=413)
        dash.json('/api/setup/recheck', {}, headers={'Origin': dash.origin})


def test_config_uses_only_explicit_windows_settings(tmp_path):
    profile = tmp_path / 'Settings profile'
    if NATIVE:
        from lmdash.windows_profile import open_profile
    else:
        open_profile = _portable_profile
    with open_profile(profile) as opened:
        opened.publish_config(b'version = 1\ninference_port = 8224\n')
    with _dashboard(profile, _private_port()) as dash:
        data = dash.json('/api/library')
        assert data['root'] is None and data['engine']['default_port'] == 8224


def test_busy_dashboard_port_is_not_probed_and_does_not_create_profile(tmp_path):
    profile = tmp_path / 'Would be new'
    with _foreign_listener() as (port, accepted):
        result = subprocess.run(_command(profile, port), cwd=ROOT, env=_environment(),
                                capture_output=True, text=True, timeout=15)
        assert result.returncode == 1 and f'Cannot bind 127.0.0.1:{port}' in result.stderr
        assert accepted == [] and not profile.exists()


def test_cli_rejects_literal_profile_alias_without_creating_profile(tmp_path):
    profile = tmp_path / 'Would be new'
    alias = f'{profile.parent}{os.sep}.{os.sep}{profile.name}'
    result = subprocess.run(_command(alias, _private_port()), cwd=ROOT, env=_environment(),
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 1 and 'path' in result.stderr.lower(), result.stderr
    assert not profile.exists()
