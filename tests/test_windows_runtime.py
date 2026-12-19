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
            assert expected == self.read_config()
            with self.paths.config_path.open('xb' if expected is None else 'wb') as file:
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
    linux = {'fcntl', 'lmdash.setup', 'lmdash.setup_dashboard',
             'lmdash.supervisor', 'lmdash.runs', 'lmdash.services', 'lmdash._listener_metadata',
             'lmdash.package_desktop'}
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
        from lmdash import windows_profile as profile
        profile.open_profile = _portable_profile
        profile.open_local_gguf = _portable_local_file
        profile.hold_local_directory = _portable_local_file
        profile.validate_profile_path = _portable_path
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

    def request(self, path, body=None, *, headers=None, timeout=2):
        header = ({'Content-Type': 'application/json', 'X-LMDash-Request': '1'}
                  if body is not None else {})
        header.update(headers or {})
        request = Request(self.origin + path,
                          data=None if body is None else json.dumps(body).encode(), headers=header)
        try:
            response = self.opener.open(request, timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def json(self, path, body=None, *, status=200, headers=None, timeout=2):
        code, info, raw = self.request(path, body, headers=headers, timeout=timeout)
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
        # A deliberately selected but unidentified listener must receive no traffic.
        state = dashboard.json('/api/status')
        setup = dashboard.json('/api/setup/status')
        assert state['capabilities'] == setup['capabilities']
        assert setup['capabilities']['platform'] == 'windows'
        for key in ('starter', 'presets', 'model_launch', 'scan', 'telemetry', 'observe', 'integrations'):
            assert setup['capabilities'][key] == {'available': True, 'reason': None, 'detail': None}
        assert not state['services'] and state['run']['state'] == 'idle'
        assert not setup['legacy'] and setup['engine']['state'] == 'not_configured'
        assert not setup['starter']['engine_downloaded'] and not setup['starter']['model_downloaded']
        assert setup['workspace']['cpu']['state'] == 'missing'
        assert dashboard.json('/api/setup/starter/job') is None
        assert dashboard.json('/api/library')['models'] == []
        assert dashboard.json('/api/setup/test-connection', {'port': foreign})['reason'] == 'unidentified_listener'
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
    models = tmp_path / 'Selected Model Folder'
    models.mkdir()
    model_path = _gguf(models / 'Text model λ 空.gguf')
    nested = models / 'Unscanned Model Folder'
    nested.mkdir()
    _gguf(nested / 'Do not auto-scan.gguf')
    _gguf(models / 'Sibling, not imported.gguf')
    port = _private_port()
    options = {'alias': 'Fixture λ', 'context': 3072, 'gpu_layers': '12', 'port': 8221, 'temperature': 0,
               'reasoning': 'auto', 'reasoning_budget': 0, 'cache_k': 'q8_0', 'top_k': 31}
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
        invalid = ({'context': True}, {'gpu_layers': '01'}, {'port': port}, {'mtp': True})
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
        dash.json('/api/setup/connect', {'port': foreign}, status=409)
        assert dash.json('/api/setup/integrations/comfyui/test', {'port': foreign})['reason'] == 'unidentified_listener'
        dash.json('/api/setup/integrations/comfyui/connect', {'port': foreign}, status=409)
        assert dash.json('/api/services/comfyui/start', {}, status=409)['reason'] == 'observe_only'
        original = (profile / 'config.toml').read_bytes()
        assert dash.json('/api/setup/engine', {'candidate_id': 'configured'}, status=409)['reason'] == 'linux_only'
        assert dash.json('/api/library/not-present/strata-check', {}, status=409)['reason'] == 'linux_only'
        assert dash.json('/api/logs') == {'lines': []}
        dash.json('/api/restore', {'expected_run_id': identity}, status=409)
        dash.json('/api/stop', {'expected_run_id': identity}, status=409)
        dash.json('/api/setup/starter/test', {'expected_run_id': identity, 'expected_invocation_id': identity}, status=409)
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


def test_windows_folder_setting_is_snapshot_bound_and_preserves_toml(tmp_path, monkeypatch):
    from lmdash import windows_runtime as win, windows_profile as native
    if not NATIVE:
        monkeypatch.setattr(native, 'validate_profile_path', _portable_path)
    with (native.open_profile if NATIVE else _portable_profile)(tmp_path / 'profile') as profile:
        original = b'version = 1  # keep\r\ninference_port = 8224\r\n'
        profile.publish_config(original)
        config = win.WindowsConfig(profile, 7878)
        stale = win.WindowsConfig(profile, 7878)
        root = str(tmp_path / 'Models λ')
        config.update(model_root=root)
        saved = profile.read_config()
        assert saved.raw.endswith(original)
        assert win.WindowsConfig(profile, 7878).settings.root == Path(root)
        config.update(model_root=root)
        assert profile.read_config() == saved
        with pytest.raises(RuntimeError):
            stale.update(model_root=str(tmp_path))
        with pytest.raises((ValueError, OSError)):
            config.update(model_root='relative')
        assert profile.read_config() == saved


def test_windows_folder_review_scan_and_reopen(tmp_path):
    profile, folder = tmp_path / 'Profile', tmp_path / 'Models 空'
    folder.mkdir()
    first = _gguf(folder / 'same.gguf')
    (folder / 'nested').mkdir()
    _gguf(folder / 'nested' / first.name)
    (folder / 'invalid.gguf').write_bytes(b'not gguf')
    with _dashboard(profile, _private_port()) as dash:
        assert dash.json('/api/status')['capabilities']['scan']['available']
        dash.json('/api/library/scan', {}, status=422)
        request = {'path': str(folder)}
        review = dash.json('/api/setup/folder', request)
        assert not dash.json('/api/library')['root']
        dash.json('/api/setup/folder', {**request, 'review_id': '0' * 64}, status=409)
        dash.json('/api/setup/folder', {**request, 'review_id': review['review_id']})
        assert not dash.json('/api/library')['models']
        result = dash.json('/api/library/scan', {})['result']
        assert result['scanned'] == 2 and len(result['errors']) == 1
        model = next(m for m in dash.json('/api/library')['models'] if m['path'] == str(first))
        presets = '/api/presets/' + model['id']
        saved = dash.json(presets, {'name': 'Keep', 'options': {'alias': 'Keep', 'context': 2048, 'gpu_layers': '0'}})['preset']
        dash.json('/api/library/remove', {'model_ids': [model['id']]})
    with _dashboard(profile, _private_port()) as dash:
        assert dash.json('/api/library')['root'] == str(folder)
        assert dash.json('/api/library/scan', {})['result']['scanned'] == 1
        assert dash.json('/api/library/add', {'path': str(first)})['model']['id'] == model['id']
        assert saved in dash.json(presets)['presets']


def test_windows_doctor_and_setup_share_folder_review(tmp_path):
    profile = tmp_path / 'doctor'
    def invoke(command, *args):
        argv = _command(profile, 7878)
        argv[argv.index('serve')] = command
        result = subprocess.run([*argv, *args], cwd=ROOT, env=_environment(), capture_output=True, timeout=10)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    assert invoke('doctor')['cpu'] == 'missing'
    args = ['--model-root', str(tmp_path)]
    preview = invoke('setup', *args)
    assert not invoke('doctor')['folder_configured']
    invoke('setup', *args, '--apply', preview['review_id'])
    current = invoke('doctor')
    assert current['folder_configured'] and current['model_root'] == str(tmp_path)
    assert current['dashboard_port'] == 7878 and current['connections'] == {}
    assert 'Scan folder' in current['next']


@pytest.mark.skipif(os.environ.get('LMDASH_BROWSER_SMOKE') != '1', reason='Opt in to production Chromium smoke')
def test_windows_setup_real_browser_and_unknown_listener(tmp_path):
    profile, folder = tmp_path / 'Clean profile', tmp_path / 'Models λ'
    folder.mkdir()
    file = _gguf(folder / 'Fixture.gguf')
    with _foreign_listener() as (foreign, accepted), _dashboard(profile, _private_port()) as dash:
        subprocess.run(['node', str(ROOT / 'web/tests/actual-windows-setup.mjs'), dash.origin,
                        str(folder), str(foreign)], cwd=ROOT, check=True, timeout=60)
        assert not accepted
    with _dashboard(profile, _private_port()) as dash:
        catalog = dash.json('/api/library')
        assert catalog['root'] == str(folder) and [m['path'] for m in catalog['models']] == [str(file)]
        assert dash.json('/api/status')['observation'] is None


def test_windows_scan_inspects_sibling_candidates_once_per_folder(tmp_path, monkeypatch):
    from lmdash.library import Library
    from lmdash import windows_profile as fs
    from test_library import gguf
    folder = tmp_path / 'Models'
    for index in range(12):
        gguf(folder / f'Sample-{index}.gguf')
    projector = gguf(folder / 'Sample-3-mmproj.gguf', arch='clip')
    monkeypatch.setattr(fs, 'hold_local_directory', _portable_local_file)
    visits = []
    def guard(path):
        visits.append(path)
        return _portable_local_file(path)
    library = Library(tmp_path / 'catalog', folder, basic=True, open_local_file=guard)
    assert library.scan() == {'scanned': 12, 'errors': []}
    assert visits.count(projector) <= 2
    assert {m['name'] for m in library.models() if m['projectors']} == {'Sample-3'}


@pytest.mark.parametrize('backend', ['cpu', 'vulkan'])
def test_local_engine_route_binds_backend_and_files_without_execution(tmp_path, monkeypatch, backend):
    from hashlib import sha256
    from test_windows_observation import client_for
    from lmdash import windows_profile as fs
    folder = tmp_path / 'Extracted'
    folder.mkdir()
    (folder / 'llama-server.exe').write_bytes(b'fixture')
    monkeypatch.setattr(fs, 'hold_local_directory', _portable_local_file)
    monkeypatch.setattr(fs, 'hold_local_file', _portable_local_file)
    with _portable_profile(tmp_path / 'Profile') as profile, client_for(profile) as (client, app):
        app.setup.probe = lambda *a, **kw: pytest.fail('must not run engine during import')
        assets = app.setup.gpu if backend == 'vulkan' else app.setup.assets
        monkeypatch.setattr(assets, '_engine_files', lambda: {'llama-server.exe': (7, sha256(b'fixture').hexdigest())})
        path = '/api/setup/workspace/local'
        request = {'backend': backend, 'path': str(folder)}
        review = client.post(path, json=request).json()
        assert backend in review['build'] and review['files'] == ['llama-server.exe']
        assert client.post(path, json={**request, 'review_id': '0' * 64}).status_code == 409
        (folder / 'llama-server.exe').write_bytes(b'changed')
        assert client.post(path, json={**request, 'review_id': review['review_id']}).status_code == 422
        assert not assets.root.exists()


def test_windows_scan_deadline_before_publishing_last_checkpoint(tmp_path, monkeypatch):
    from lmdash import library, windows_profile as fs
    from test_library import gguf
    folder = tmp_path / 'Models'
    gguf(folder / 'single.gguf')
    monkeypatch.setattr(fs, 'hold_local_directory', _portable_local_file)
    clock = [0]
    monkeypatch.setattr(library, 'monotonic', lambda: clock[0])
    catalog = library.Library(tmp_path / 'catalog', folder, basic=True, open_local_file=_portable_local_file)
    inspect = catalog._file_operation

    def delayed(*args):
        result = inspect(*args)
        clock[0] += 21
        return result

    with monkeypatch.context() as patch:
        patch.setattr(catalog, '_file_operation', delayed)
        result = catalog.scan()
    assert result['scanned'] == 0 and 'limit' in result['errors'][0]
    assert not catalog.has_records()
    assert catalog.scan() == {'scanned': 1, 'errors': []}


def test_interrupted_windows_config_publish_requires_reopen(tmp_path, monkeypatch):
    from lmdash.windows_runtime import WindowsConfig
    with _portable_profile(tmp_path / 'interrupted') as profile:
        config = WindowsConfig(profile, 7878)
        publish = profile.publish_config

        def interrupted(*args, **kwargs):
            publish(*args, **kwargs)
            raise OSError('interrupted after rename')

        with monkeypatch.context() as patch:
            patch.setattr(profile, 'publish_config', interrupted)
            with pytest.raises(OSError, match='interrupted'):
                config.update(observe_llm_port=18381)
        saved = profile.read_config()
        with pytest.raises(RuntimeError, match='Restart'):
            config.update(kokoro_port=18382)
        reopened = WindowsConfig(profile, 7878)
        assert reopened.settings.observe_llm_port == 18381
        reopened.update(observe_llm_port=18381)
        assert profile.read_config() == saved

def test_find_existing_windows_llama_no_model_or_execution(tmp_path, monkeypatch):
    from test_windows_observation import client_for
    from lmdash import windows_profile as fs
    from hashlib import sha256

    folder = tmp_path / 'Local apps' / 'llama.cpp'
    folder.mkdir(parents=True)
    binary = folder / 'llama-server.exe'
    binary.write_bytes(b'match')
    monkeypatch.setenv('PATH', str(folder))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(fs, 'hold_local_directory', _portable_local_file)
    monkeypatch.setattr(fs, 'hold_local_file', _portable_local_file)
    with _portable_profile(tmp_path / 'Profile') as profile, client_for(profile) as (client, app):
        app.setup.probe = lambda *a, **kw: pytest.fail('discovery must not execute anything')
        monkeypatch.setattr(app.setup.assets, '_engine_files', lambda: {
            binary.name: (5, sha256(b'match').hexdigest()), 'ggml.dll': (3, sha256(b'dll').hexdigest())})
        find = '/api/setup/llama/find'
        for request in ({}, {'path': f'"{binary}"'}, {'path': str(folder)}):
            response = client.post(find, json=request)
            assert response.is_success, response.text
            [candidate] = response.json()['candidates']
            assert candidate == {'path': str(binary), 'directory': str(folder), 'backends': ['cpu']}
        (folder / 'ggml-vulkan.dll').touch()
        assert client.post(find, json={}).json()['candidates'][0]['backends'] == ['cpu', 'vulkan']
        assert client.post('/api/setup/workspace/local', json={'path': str(folder), 'backend': 'cpu'}).status_code == 422
        binary.write_bytes(b'other')
        assert 'issue' in client.post(find, json={}).json()['candidates'][0]
        assert not app.setup.assets.root.exists()
