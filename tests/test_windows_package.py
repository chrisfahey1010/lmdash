"""Install and drive the exact Windows candidate, in a disposable runner login.

The PowerShell/pytest drivers are maintainer tooling. None is on the installed
app's environment PATH. The source fixtures do not stand in for the frozen app.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from threading import Barrier, Event, Thread
from time import monotonic, sleep

import pytest

from lmdash.windows_starter_assets import ENGINE, ENGINE_DIR, MODEL, _INSTALLED_ZIP_NAMES, _ZIP_MEMBERS
from test_windows_builder import builder
from test_windows_real_starter import assert_settled, listeners_on, poll, track_listener
from test_windows_real_workspace import import_request, real_completion, review_start, setup_asset, stop_and_track, wait_ready
from workspace_fixture_models import download_models
from test_windows_runtime import Dashboard, _gguf, _private_port

PORT = 7878
TRAY_CLASS = 'LMDash.Windows.Tray.v1'
GATE = r'Global\LMDash.Windows.PackageGate.v1'
HEALTH = {'app': 'lmdash', 'status': 'ok'}
pytestmark = pytest.mark.skipif(
    sys.platform != 'win32' or not os.environ.get('LMDASH_WINDOWS_SETUP'),
    reason='requires a disposable native Windows login and exact LMDASH_WINDOWS_SETUP installer',
)


def digest(path):
    with path.open('rb') as f:
        return file_digest(f, 'sha256').hexdigest()


def manifest_for(exe):
    assert re.fullmatch(r'lmdash-v[\w.-]+-windows11-x64-setup\.exe', exe.name)
    assert exe.with_suffix('.exe.sha256').read_text('ascii').strip() == f'{digest(exe)}  {exe.name}'
    raw = exe.with_suffix('.exe.manifest.json').read_bytes()
    manifest = json.loads(raw)
    assert re.fullmatch(r'[0-9a-f]{40}', manifest['source_revision'])
    assert f"lmdash-{manifest['tag']}-windows11-x64-setup.exe" == exe.name
    return raw, manifest


def api(dll, name, result, *args):
    fn = getattr(C.WinDLL(dll, use_last_error=True), name)
    fn.restype = result
    fn.argtypes = args
    return fn


def top_windows(pid):
    found = []
    callback = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    owner = api('user32', 'GetWindowThreadProcessId', W.DWORD, W.HWND, C.POINTER(W.DWORD))
    classname = api('user32', 'GetClassNameW', C.c_int, W.HWND, W.LPWSTR, C.c_int)

    @callback
    def visit(hwnd, _):
        actual = W.DWORD()
        if owner(hwnd, actual) and actual.value == pid:
            buf = C.create_unicode_buffer(256)
            classname(hwnd, buf, len(buf))
            found.append((hwnd, buf.value))
        return True

    assert api('user32', 'EnumWindows', W.BOOL, callback, W.LPARAM)(visit, 0)
    return found


def post_close(hwnd):
    assert api('user32', 'PostMessageW', W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)(hwnd, 0x10, 0, 0)


def close_alerts(pid):
    for hwnd, name in top_windows(pid):
        if name == '#32770':  # native MessageBox only; never close another process's UI
            post_close(hwnd)


def modules(pid, *roots):
    # The loader snapshot reported a lossy path for the Unicode starter.
    # Read the NT backing filename of each mapped image address instead.
    query = api('kernel32', 'QueryDosDeviceW', W.DWORD, W.LPCWSTR, W.LPWSTR, W.DWORD)
    buf = C.create_unicode_buffer(32768)
    devices = {}
    for drive in {root.drive.upper() for root in roots}:
        assert re.fullmatch(r'[A-Z]:', drive), ascii(drive)
        if not query(drive, buf, len(buf)):
            raise C.WinError(C.get_last_error())
        # The first entry is the active mapping; remaining ones are historical.
        devices[drive] = buf.value + '\\'

    open_process = api('kernel32', 'OpenProcess', W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
    enum_modules = api('kernel32', 'K32EnumProcessModulesEx', W.BOOL, W.HANDLE,
                       C.POINTER(W.HMODULE), W.DWORD, C.POINTER(W.DWORD), W.DWORD)
    mapped_name = api('kernel32', 'K32GetMappedFileNameW', W.DWORD, W.HANDLE, C.c_void_p, W.LPWSTR, W.DWORD)
    close = api('kernel32', 'CloseHandle', W.BOOL, W.HANDLE)
    handle = open_process(0x0410, False, pid)  # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
    if not handle:
        raise C.WinError(C.get_last_error())
    try:
        needed = W.DWORD()
        for capacity in (256, 1024, 4096):
            addresses = (W.HMODULE * capacity)()
            if not enum_modules(handle, addresses, C.sizeof(addresses), C.byref(needed), 3):  # LIST_MODULES_ALL
                raise C.WinError(C.get_last_error())
            if 0 < needed.value <= C.sizeof(addresses):
                break
        else:
            pytest.fail(f'Invalid mapped module inventory for PID {pid}: {needed.value} bytes')
        count, remainder = divmod(needed.value, C.sizeof(W.HMODULE))
        assert remainder == 0

        # Preserve all mappings, including duplicate basenames. Resolve aliases
        # before applying the allowlist, but keep the original name for diagnosis.
        result = []
        for address in addresses[:count]:
            length = mapped_name(handle, address, buf, len(buf))
            if not 0 < length < len(buf):
                raise C.WinError(C.get_last_error())
            native = buf.value
            matches = [Path(drive + '\\' + native[len(prefix):]) for drive, prefix in devices.items()
                       if native[:len(prefix)].casefold() == prefix.casefold()]
            assert len(matches) == 1, (ascii(native), devices)
            try:
                path = matches[0].resolve(strict=True)
            except OSError as exc:
                raise AssertionError(f'Could not open mapped image {ascii(native)} as {ascii(str(matches[0]))}') from exc
            result.append((path.name.lower(), path, native))
        return result
    finally:
        assert close(handle)


@contextmanager
def gate():
    create = api('kernel32', 'CreateMutexW', W.HANDLE, C.c_void_p, W.BOOL, W.LPCWSTR)
    handle = create(None, False, GATE)
    assert handle and C.get_last_error() != 183, 'Use a disposable Windows login without an active LMDash.'
    try:
        yield
    finally:
        assert api('kernel32', 'CloseHandle', W.BOOL, W.HANDLE)(handle)


def package_gate_free():
    open_mutex = api('kernel32', 'OpenMutexW', W.HANDLE, W.DWORD, W.BOOL, W.LPCWSTR)
    handle = open_mutex(0x100000, False, GATE)  # SYNCHRONIZE, existence only
    if not handle:
        assert C.get_last_error() == 2  # ERROR_FILE_NOT_FOUND
        return True
    assert api('kernel32', 'CloseHandle', W.BOOL, W.HANDLE)(handle)
    return False


@contextmanager
def foreign_dashboard_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(('127.0.0.1', PORT))
        sock.listen()
        sock.settimeout(.1)
        stop = Event()
        accepts = []

        def count():
            while not stop.is_set():
                try:
                    conn, _ = sock.accept()
                except TimeoutError:
                    continue
                accepts.append(True)
                conn.close()

        thread = Thread(target=count)
        thread.start()
        try:
            yield accepts
        finally:
            stop.set()
            thread.join(2)
            assert not thread.is_alive()


def registration():
    import winreg

    matches = []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall',
                       access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as entries:
        for i in range(winreg.QueryInfoKey(entries)[0]):
            with winreg.OpenKey(entries, winreg.EnumKey(entries, i)) as key:
                try:
                    name, _ = winreg.QueryValueEx(key, 'DisplayName')
                except FileNotFoundError:
                    continue
                if name == 'LMDash':
                    location, _ = winreg.QueryValueEx(key, 'InstallLocation')
                    cmd, _ = winreg.QueryValueEx(key, 'UninstallString')
                    matches.append((Path(location), Path(cmd.strip('"'))))
    assert len(matches) <= 1, matches
    return matches[0] if matches else None


class Rehearsal:
    def __init__(self, root):
        self.install = root / 'Programs With Spaces' / 'LMDash'
        local = root / 'Local App Data λ & 空'
        self.cwd = root / 'Unrelated working directory'
        local.mkdir()
        self.cwd.mkdir()
        self.profile = local / 'LMDash' / 'Profile'
        self.system = Path(os.environ['SystemRoot'])
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('PYTHON', 'VIRTUAL_ENV', 'UV_'))}
        self.env.update(LOCALAPPDATA=str(local), PATH=str(self.system / 'System32'))
        self.dash = Dashboard(PORT)
        self.exe = self.install / 'LMDash.exe'
        self.embedded = self.install / '_internal' / 'windows-build.json'
        # Use the genuine shortcut/Installed Apps registration in the disposable account.
        self.start_menu = Path(os.environ['APPDATA']) / 'Microsoft/Windows/Start Menu/Programs'

    def run_setup(self, executable, *, installing, succeeds=True, reason=None):
        if succeeds or reason is not None:
            # The Inno uninstaller stub can return while its temporary copy
            # exits. Do not mistake that live mutex for a version-floor denial.
            poll(package_gate_free, bool, 15)
        log = self.cwd / 'installer.log'
        args = ['/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', f'/LOG={log}']
        if installing:
            args.append(f'/DIR={self.install}')
        with subprocess.Popen([str(executable), *args], cwd=self.cwd, env=self.env) as child:
            deadline = monotonic() + 120
            try:
                while child.poll() is None and monotonic() < deadline:
                    # InitializeSetup may show an actionable busy dialog even in silent mode.
                    # Don't automate approval of any dialog; closing it must not perform a write.
                    if not succeeds:
                        close_alerts(child.pid)
                    sleep(.08)
                result = child.wait(timeout=1)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=10)
        assert (result == 0) == succeeds, (result, log.read_text(errors='replace')[-3000:] if log.exists() else '')
        if reason is not None:
            assert reason in log.read_text(errors='replace')

    def apply(self, installer, *, succeeds=True, reason=None):
        self.run_setup(installer, installing=True, succeeds=succeeds, reason=reason)

    def remove(self, *, succeeds=True, reason=None):
        actual = registration()
        assert actual and actual[0] == self.install and actual[1].parent == self.install
        self.run_setup(actual[1], installing=False, succeeds=succeeds, reason=reason)
        if succeeds:
            assert registration() is None
            assert not self.exe.exists()
            assert not any(self.start_menu.glob('**/LMDash.lnk'))

    def check_registered(self):
        actual = registration()
        assert actual and actual[0] == self.install and actual[1].parent == self.install and actual[1].is_file()
        shortcuts = list(self.start_menu.glob('**/LMDash.lnk'))
        assert len(shortcuts) == 1
        shell = self.system / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        code = ('$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LMDASH_TEST_LINK);'
                '[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); $s.TargetPath')
        target = subprocess.check_output([str(shell), '-NoProfile', '-NonInteractive', '-Command', code],
                                         env={**self.env, 'LMDASH_TEST_LINK': str(shortcuts[0])},
                                         encoding='utf-8', timeout=20).strip()
        assert Path(target) == self.exe

    def check_payload(self, expected):
        raw, manifest = expected
        assert self.embedded.read_bytes() == raw
        dist = self.install / '_internal' / 'web/dist'
        files = {f'web/dist/{p.relative_to(dist).as_posix()}': digest(p) for p in dist.rglob('*') if p.is_file()}
        expected_ui = {key: sha for key, sha in manifest['files'].items() if key.startswith('web/dist/')}
        assert files == expected_ui and len(files) == 4
        assert set(Path(p).suffix for p in files) == {'.js', '.css', '.svg', '.html'}
        if manifest['signing'] != 'unsigned':
            tool = builder()
            installed = registration()
            assert installed and installed[0] == self.install and installed[1].parent == self.install
            uninstaller = installed[1]
            publisher = manifest['signing']['publisher']
            signtool = Path(os.environ['LMDASH_SIGNTOOL'])
            tool.verify_signature(signtool, uninstaller, publisher)
            tool.verify_signature(signtool, self.exe, publisher)
            assert tool.executable_audit(self.install, publisher, uninstaller=uninstaller) == manifest['executables']
        return files

    def reject_linked_uninstall(self):
        target = self.cwd / 'Outside install'
        target.mkdir()
        canary = target / 'keep.txt'
        canary.write_bytes(b'not installed by LMDash')
        link = self.install / '_internal' / 'fixture-junction'
        cmd = self.system / 'System32/cmd.exe'
        subprocess.run([str(cmd), '/d', '/c', 'mklink', '/J', str(link), str(target)],
                       cwd=self.cwd, env=self.env, check=True, timeout=15)
        try:
            self.remove(succeeds=False, reason='LMDash program files contain a linked or unreadable folder.')
            assert canary.read_bytes() == b'not installed by LMDash'
            assert self.exe.is_file() and link.is_dir()
        finally:
            link.rmdir()  # Windows removes the junction, not its target.

    @contextmanager
    def launch(self):
        with subprocess.Popen([str(self.exe)], cwd=self.cwd, env=self.env) as child:
            try:
                yield child
            finally:
                if child.poll() is None:
                    for hwnd, name in top_windows(child.pid):
                        if name in {TRAY_CLASS, '#32770'}:
                            post_close(hwnd)
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:  # failure cleanup only, exact handle
                        child.kill()
                        child.wait(timeout=10)

    def reject_launch(self):
        with self.launch() as child:
            def close_until_done():
                close_alerts(child.pid)
                return child.poll()
            assert poll(close_until_done, lambda result: result is not None, 20) != 0

    def ready(self, child):
        def read():
            assert child.poll() is None, f'LMDash exited with {child.returncode}'
            rows = listeners_on(PORT)
            if not rows:
                return False
            assert len(rows) == 1 and rows[0].pid == child.pid and rows[0].local == ('127.0.0.1', PORT), rows
            try:
                return self.dash.json('/api/health') == HEALTH
            except OSError:  # listener exists before the event loop accepts
                return False
        poll(read, bool, 35)
        return self.dash

    def quit(self, child):
        def close_own_tray():
            close_alerts(child.pid)
            for hwnd, name in top_windows(child.pid):
                if name == TRAY_CLASS:
                    post_close(hwnd)
                    return True
            return False
        poll(close_own_tray, bool, 10)
        assert child.wait(timeout=30) == 0
        poll(lambda: listeners_on(PORT), lambda rows: not rows, 10)

    def check_served(self, files, child):
        for p, expected in files.items():
            route = '/' + p.removeprefix('web/dist/').removesuffix('index.html')
            status, headers, data = self.dash.request(route)
            assert status == 200 and sha256(data).hexdigest() == expected
            if route.endswith('.css'):
                assert headers.get_content_type() == 'text/css'
            if route.endswith('.js'):
                assert headers.get_content_type() in {'text/javascript', 'application/javascript'}
        dlls = modules(child.pid, self.install, self.system)
        for prefix in ('pydantic_core', '_sqlite3'):
            candidates = [path for name, path, _ in dlls if prefix in name and name.endswith('.pyd')]
            assert len(candidates) == 1 and candidates[0].is_relative_to(self.install / '_internal'), ascii(dlls)


def settle_upgrade_context(rehearsal):
    assert registration() is None
    assert not any(rehearsal.start_menu.glob('**/LMDash.lnk'))
    assert not listeners_on(PORT)
    return rehearsal


# Test-only installed CPU members from v0.1.5-beta.1. Never accept these for
# the upgraded app, even if an old cache still exists beside the new one.
_PREVIOUS_CPU = {
    'LICENSE-LLVM-OpenMP': 'fdad1758a9e1f9d5a81e18879b3406772115edc92c24bfa36b70c654f325e8e4',
    'ggml-base.dll': '20e4986ec6fd88eb61630433ff172e08885f8fecfbd0c1960a5d55c8854019e3',
    'ggml-cpu-alderlake.dll': 'f4bd2a5bd4c99669a5efcbc0edf5326c6f51cf556c3301ae5c8fc2994b913440',
    'ggml-cpu-cannonlake.dll': 'b6a69981682c6e9dfb5fefcfc3677b9e17c112c3c33fc9d59405daa618e63304',
    'ggml-cpu-cascadelake.dll': '488337fb896ac54ec8a74a5e8163b48d8ec4c8e082da4bbb62ebe52139d3b3d8',
    'ggml-cpu-cooperlake.dll': '7d30660f15d288d6da7c1d99ae8418c46f61d1d5036e0082aad6fbf4e461d2bb',
    'ggml-cpu-haswell.dll': '26dbcf80225fe3c56aa750501247cebdc99b791f323c33d0d8fcd2ed7c4bafcb',
    'ggml-cpu-icelake.dll': '0a35f7a655bb74ce2d64cbb64e6817b17f62964b060c6a503d3267b2133199bc',
    'ggml-cpu-ivybridge.dll': '2e83b2aa5ad108445a599fcdd46fafcb227a3d2d66743994434b0bcaacb5a714',
    'ggml-cpu-piledriver.dll': '851474816a574847b264e018de02410f5905359934c2fa2411f7ff3d7706620c',
    'ggml-cpu-sandybridge.dll': '86b1c9114249492b8d39a1a3d9f9717c8969334a4bd12c279b91248a553cb254',
    'ggml-cpu-sapphirerapids.dll': 'b049b5672c3c246bb320ec011c735981628a9369687cfd64a4628c5bad238b3b',
    'ggml-cpu-skylakex.dll': '183413744426f596c67fb206daf2cab17d666e22076e4a6b9a25d301de871d85',
    'ggml-cpu-sse42.dll': '5b2f04b3ab1e76b09d887c496eb61b09a0ee4fc77b28c0602e45411906946ccd',
    'ggml-cpu-x64.dll': '375434294cb7d22de0bf5da68fe67569fb5f8ca2c11e925850c8be3f52d052fe',
    'ggml-cpu-zen4.dll': 'dae5d12772f0213b6d70a3c4db032146b504dea32b1b35bbcc9dff769edf57f7',
    'ggml.dll': '92b081cfb031e2efe5cd2a8c71c872e8a92cb1d4a43619ad6614dc30ad357b80',
    'libomp.dll': 'a12116ba72d1d6820407cf30be23da04ce79d6bb8a71a5ee71759c5a1faa6f1c',
    'llama-common.dll': 'a0e0b993dede7c95eb1ca79cdcc2a003f2f79ff59fc129cb46ec5daac80fd057',
    'llama-server-impl.dll': 'c81c23738405831cacda737e64ce8f08870d4f44beb63e3aa9515b3ad2e4286e',
    'llama-server.exe': '38c5affb81c9a8f88f5538c7d11bc445e13bc46a2c6eda05694b8b31a8d45995',
    'llama.dll': '17b0063b06c4561f46929a809a60bf60c857783bb22f593528145cc1e1108d7d',
    'mtmd.dll': '558d7c41475cc6f54d6da41eea23876cd35cfd2e9d8f2b3e637b8c49c9928ed5',
}


def engine_inventory(directory, *, baseline=None):
    if baseline == 'b12359':
        assert directory.name == 'llama-b12359-win-cpu-x64'
        return _PREVIOUS_CPU
    assert baseline in (None, ENGINE.revision) and directory.name == ENGINE_DIR
    return {name: _ZIP_MEMBERS[name][1] for name in _INSTALLED_ZIP_NAMES}


def audit_engine_modules(port, directory, system, *, baseline=None):
    inventory = engine_inventory(directory, baseline=baseline)
    rows = listeners_on(port)
    assert len(rows) == 1 and rows[0].local == ('127.0.0.1', port), rows
    directory = directory.resolve(strict=True)
    system = system.resolve(strict=True)
    paths = modules(rows[0].pid, directory, system)
    assert listeners_on(port) == rows
    local = {name for name, path, _ in paths if path.parent == directory}
    expected = {'llama-server.exe', 'llama-server-impl.dll', 'ggml.dll', 'ggml-base.dll', 'llama.dll', 'libomp.dll', 'mtmd.dll'}
    assert expected <= local, (ascii(str(directory)), ascii(paths))
    assert any(name.startswith('ggml-cpu-') for name in local), ascii(paths)
    vc = {'msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'}
    for name, path, native in paths:
        diagnostic = ascii((str(path), native))
        if path.parent == directory:
            assert name in inventory and digest(path) == inventory[name], diagnostic
        else:
            assert path.is_relative_to(system / 'System32') or path.is_relative_to(system / 'WinSxS'), diagnostic
        if name in vc:
            assert path.parent == system / 'System32', diagnostic
    assert vc <= {name for name, _, _ in paths}, ascii(paths)
    print(f'Frozen child loaded {sorted(local)} from {ascii(str(directory))} and all three VC DLLs from System32.')


def assert_retained(rehearsal, snapshot):
    assert all(path.is_file() and digest(path) == value for path, value in snapshot.items())


def test_exact_install_upgrade_reinstall_uninstall_and_real_frozen_cpu(tmp_path):
    setup = Path(os.environ['LMDASH_WINDOWS_SETUP']).resolve(strict=True)
    expected = manifest_for(setup)
    previous = os.environ.get('LMDASH_WINDOWS_PREVIOUS_SETUP')
    old_setup = Path(previous).resolve(strict=True) if previous else None
    old = manifest_for(old_setup) if old_setup else None
    if old:
        assert old[1]['source_revision'] != expected[1]['source_revision'], 'Upgrade needs two committed builds.'
        assert digest(old_setup) != digest(setup)
        version = lambda item: tuple(map(int, item[1]['installer_version'].split('.')))
        assert version(old) < version(expected), 'The candidate must advance the installed Windows version floor.'
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        assert expected[1]['source_revision'] == os.environ['LMDASH_WINDOWS_EXPECTED_REVISION']
    lab = settle_upgrade_context(Rehearsal(tmp_path.resolve(strict=True)))
    first, first_expected = (old_setup, old) if old else (setup, expected)
    try:
        # Maintenance is atomic even when Inno doesn't see the app's second (Running) mutex.
        with gate():
            lab.apply(first, succeeds=False)
        assert not lab.exe.exists() and registration() is None and not lab.profile.exists()
        lab.apply(first)
        lab.check_registered()
        files = lab.check_payload(first_expected)
        assert not lab.profile.exists() and not listeners_on(PORT)
        with foreign_dashboard_listener() as accepts:
            lab.reject_launch()
            assert accepts == [] and not lab.profile.exists()
        with gate():
            lab.reject_launch()
            assert not lab.profile.exists() and not listeners_on(PORT)

        with lab.launch() as child:
            dash = lab.ready(child)
            lab.check_served(files, child)
            initial = dash.json('/api/setup/status')['starter']
            assert not initial['engine_downloaded'] and not initial['model_downloaded']
            assert not dash.json('/api/library')['models']
            lab.reject_launch()
            assert lab.ready(child) is dash
            lab.apply(setup, succeeds=False)
            lab.remove(succeeds=False)
            lab.check_payload(first_expected)
            assert lab.ready(child) is dash
            # A real HTTPS job starts, then Quit must cancel/settle it rather than
            # relying on process exit to abandon the temporary file. Observe the
            # actual native staging file before requesting shutdown.
            job = dash.json('/api/setup/starter/download', {'asset_ids': [initial['model']['id']]}, status=202)
            assert job['state'] == 'downloading', job
            store = lab.profile / 'data' / 'starter-assets'
            poll(lambda: list(store.glob('.lmdash-download-*')), bool, 45)
            lab.quit(child)
        assert not list(store.glob('.lmdash-download-*'))
        assert not (store / initial['model']['filename']).exists()
        assert 'Application shutdown complete' in (lab.profile / 'logs/dashboard.log').read_text(encoding='utf-8')

        with lab.launch() as child:
            dash = lab.ready(child)
            asset_ids = [initial[k]['id'] for k in ('engine', 'model')]
            job = dash.json('/api/setup/starter/download', {'asset_ids': asset_ids}, status=202)
            final = poll(lambda: dash.json('/api/setup/starter/job'),
                         lambda result: result['state'] in {'complete', 'failed', 'cancelled'}, 480)
            assert final['id'] == job['id'] and final['state'] == 'complete', final
            verified = dash.json('/api/setup/starter/engine', {}, timeout=40)
            assert verified['starter']['engine_verified']
            launch = dash.json('/api/setup/starter/model', {}, timeout=40)['starter']['launch']
            original_route = '/api/presets/' + launch['model_id']
            original_presets = dash.json(original_route)['presets']
            assert original_presets
            model = dash.json('/api/library/add', {'path': str(_gguf(tmp_path / 'Existing 空.gguf'))})['model']
            presets = f"/api/presets/{model['id']}"
            opts = {'alias': 'Upgrade fixture', 'context': 3072, 'gpu_layers': '0'}
            preset = dash.json(presets, {'name': 'Retained preset', 'options': opts})['preset']
            port = _private_port()
            request = {**launch, 'starter_port': port}
            preview = dash.json('/api/preview', request)
            directory = Path(preview['working_directory'])
            attempts = Barrier(2)

            def start():
                attempts.wait(timeout=5)
                return dash.request('/api/launch', request, timeout=45)

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = [pool.submit(start) for _ in range(2)]
                assert sorted(item.result()[0] for item in results) == [200, 409]
            run = poll(lambda: dash.json('/api/status')['run'], lambda r: r['state'] in {'ready', 'failed'}, 125)
            assert run['state'] == 'ready', run
            assert run['managed'] and run['port'] == port
            audit_engine_modules(port, directory, lab.system, baseline=initial['engine']['revision'] if old else None)
            proof = {'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation']}
            assert dash.json('/api/setup/starter/test', proof, timeout=30)['response'].strip()
            with track_listener(port) as tracked:
                assert dash.json('/api/stop', {'expected_run_id': run['run_id']}, timeout=20)['state'] == 'idle'
                assert_settled(port, tracked)
            quit_port = _private_port()
            dash.json('/api/launch', {**request, 'starter_port': quit_port}, timeout=45)
            with _wait_and_track(quit_port) as tracked:
                lab.quit(child)
                assert_settled(quit_port, tracked)

        config = lab.profile / 'config.toml'
        files = [config, store / initial['model']['filename'], *directory.iterdir()]
        retained = {path: digest(path) for path in files}
        assert config.is_file()
        # An exact reinstall is separate from a true previous-source upgrade.
        lab.apply(setup)
        lab.check_registered()
        new_ui = lab.check_payload(expected)
        assert_retained(lab, retained)
        if old:
            downgrade_denial = 'cannot replace the newer or different LMDash build'
            lab.apply(old_setup, succeeds=False, reason=downgrade_denial)
            lab.check_payload(expected)
            lab.check_registered()
            # Qualify the new executable too. A new starter pin requires
            # explicit approval; never treat the previous GGUF as a bad cache.
            with lab.launch() as child:
                dash = lab.ready(child)
                lab.check_served(new_ui, child)
                assert preset in dash.json(presets)['presets']
                current = dash.json('/api/setup/status')['starter']
                assert current['engine'] == ENGINE.public()
                if initial['engine']['revision'] != ENGINE.revision:
                    assert not current['engine_downloaded'] and not current['engine_verified']
                    assert current['launch'] is None and not (store / ENGINE_DIR).exists()
                    job = dash.json('/api/setup/starter/download', {'asset_ids': [ENGINE.id]}, status=202)
                    final = poll(lambda: dash.json('/api/setup/starter/job'),
                                 lambda result: result['state'] in {'complete', 'failed', 'cancelled'}, 480)
                    assert final['id'] == job['id'] and final['state'] == 'complete', final
                    assert final['received'] == final['total'] == ENGINE.size
                    assert_retained(lab, retained)
                    directory = store / ENGINE_DIR
                    retained.update({path: digest(path) for path in directory.iterdir()})
                starter = dash.json('/api/setup/starter/engine', {}, timeout=40)['starter']
                assert starter['engine_verified'] and starter['model'] == MODEL.public()
                if initial['model']['filename'] != MODEL.filename:
                    assert not starter['model_downloaded'] and starter['model_id'] is None and starter['launch'] is None
                    job = dash.json('/api/setup/starter/download', {'asset_ids': [MODEL.id]}, status=202)
                    final = poll(lambda: dash.json('/api/setup/starter/job'),
                                 lambda result: result['state'] in {'complete', 'failed', 'cancelled'}, 480)
                    assert final['id'] == job['id'] and final['state'] == 'complete', final
                    assert final['received'] == final['total'] == MODEL.size
                    starter = dash.json('/api/setup/starter/model', {}, timeout=40)['starter']
                    assert starter['model_id'] != launch['model_id']
                    retained[store / MODEL.filename] = MODEL.sha256
                    assert_retained(lab, retained)
                else:
                    assert starter['model_id'] == launch['model_id']
                assert dash.json(original_route)['presets'] == original_presets
                launch = starter['launch']
                new_port = _private_port()
                dash.json('/api/launch', {**launch, 'starter_port': new_port}, timeout=45)
                run = poll(lambda: dash.json('/api/status')['run'], lambda r: r['state'] in {'ready', 'failed'}, 125)
                assert run['state'] == 'ready', run
                audit_engine_modules(new_port, directory, lab.system)
                proof = {'expected_run_id': run['run_id'], 'expected_invocation_id': run['starter_invocation']}
                assert dash.json('/api/setup/starter/test', proof, timeout=30)['response'].strip()
                with track_listener(new_port) as tracked:
                    lab.quit(child)
                    assert_settled(new_port, tracked)
        lab.apply(setup)
        lab.check_payload(expected)
        imported = download_models(tmp_path / 'Installed workspace λ models')
        with lab.launch() as child:
            dash = lab.ready(child)
            # Discover a separate local build with the installed app, then review
            # and reuse the matching cache without executing from the source.
            source = shutil.copytree(directory, tmp_path / 'Existing llama.cpp')
            binary = source / 'llama-server.exe'
            [found] = dash.json('/api/setup/llama/find', {'path': str(binary)})['candidates']
            assert Path(found['path']) == binary and 'cpu' in found['backends'] and 'issue' not in found
            local = {'path': found['directory'], 'backend': 'cpu'}
            route = '/api/setup/workspace/local'
            review = dash.json(route, local, timeout=45)
            assert binary.name in review['files']
            assert dash.json(route, {**local, 'review_id': review['review_id']}, timeout=45) == review
            print('Frozen app discovered and reviewed an existing llama.cpp folder.')
            assert setup_asset(dash)['state'] == 'verified'
            workspace = import_request(dash, imported[0], alias='Installed CPU', port=_private_port())
            workspace['options'].update(temperature=0, top_k=22, cache_k='f16')
            workspace_presets = f"/api/presets/{workspace['model_id']}"
            gpu_options = {**workspace['options'], 'gpu_layers': 'all'}
            saved_gpu = dash.json(workspace_presets, {'name': 'Retained Vulkan preset', 'options': gpu_options})['preset']
            before, started = review_start(dash, workspace)
            running = wait_ready(dash, workspace['options']['port'])
            assert running['run_id'] == started['run_id'] and running['mode'] == 'cpu'
            assert running['configuration']['options']['top_k'] == 22 and '--temp' in before['argv']
            audit_engine_modules(running['port'], Path(before['working_directory']), lab.system)
            real_completion(dash, running)
            next_model = import_request(dash, imported[1], alias='Installed CPU second', port=_private_port())
            with track_listener(running['port']) as tracked:
                _, switched = review_start(dash, next_model, running['run_id'])
                assert_settled(running['port'], tracked)
            running = wait_ready(dash, next_model['options']['port'])
            assert running['run_id'] == switched['run_id'] and running['mode'] == 'cpu'
            audit_engine_modules(running['port'], Path(before['working_directory']), lab.system)
            real_completion(dash, running)
            stop_and_track(dash, running)
            if os.environ.get('LMDASH_WINDOWS_EXPECT_NO_VULKAN_DEVICE') == '1':
                gpu = setup_asset(dash, gpu=True)
                assert gpu['state'] in ('no_device', 'failed') and gpu['selected'] is None and gpu['detail'], gpu
                dash.json('/api/preview', {**workspace, 'options': gpu_options}, status=409)
            quit_port = _private_port()
            review_start(dash, {**next_model, 'options': {**next_model['options'], 'port': quit_port}})
            wait_ready(dash, quit_port)
            with track_listener(quit_port) as tracked:
                lab.quit(child)
                assert_settled(quit_port, tracked)
        lab.reject_linked_uninstall()
        lab.remove()
        assert_retained(lab, retained)
        if old:
            # Uninstall must not erase the downgrade floor that protects the
            # retained profile. Check the exact denial after PackageGate frees.
            lab.apply(old_setup, succeeds=False, reason=downgrade_denial)
            assert registration() is None and not lab.exe.exists()
            assert_retained(lab, retained)
        lab.apply(setup)
        lab.check_registered()
        with lab.launch() as child:
            dash = lab.ready(child)
            assert dash.json('/api/status')['run']['state'] == 'idle'
            assert preset in dash.json(presets)['presets']
            assert saved_gpu in dash.json(workspace_presets)['presets']
            assert dash.json(original_route)['presets'] == original_presets
            assert any(m['id'] == original_presets[0]['model_id'] and m['available'] for m in dash.json('/api/library')['models'])
            starter = dash.json('/api/setup/status')['starter']
            assert starter['engine_downloaded'] and starter['model_downloaded'] and starter['model_id'] == launch['model_id']
            lab.quit(child)
        print('Exact setup: app-only install, package interlock, isolated runtime, real inference, Quit, reinstall and retained profile.')
        print('Exact setup: two imported CPU workspace completions, native DLL audits, Stop/Quit and Vulkan preset retention.')
        if old:
            print(f"Two-source upgrade, preset retention and downgrade refusal before/after uninstall: "
                  f"{old[1]['source_revision']} -> {expected[1]['source_revision']}")
        else:
            print('Two-source upgrade not exercised: no prior installer was provided.')
    finally:
        current = registration()
        if current and current[0] == lab.install:
            lab.remove()


def test_fresh_candidate_profile_and_served_ui(tmp_path):
    # Run after the two-source upgrade: a fresh profile and installation path,
    # not a fresh Windows account. Never reset the persistent downgrade floor.
    setup = Path(os.environ['LMDASH_WINDOWS_SETUP']).resolve(strict=True)
    expected = manifest_for(setup)
    lab = settle_upgrade_context(Rehearsal(tmp_path.resolve(strict=True)))
    try:
        lab.apply(setup)
        lab.check_registered()
        ui = lab.check_payload(expected)
        assert not lab.profile.exists()
        with lab.launch() as child:
            dash = lab.ready(child)
            lab.check_served(ui, child)
            assert not dash.json('/api/library')['models']
            assert dash.json('/api/status')['run']['state'] == 'idle'
            assert dash.json('/api/setup/status')['workspace']['cpu']['state'] == 'missing'
            model = dash.json('/api/library/add', {'path': str(_gguf(tmp_path / 'Fresh λ.gguf'))})['model']
            route = '/api/presets/' + model['id']
            options = dict(alias='Fresh λ', context=2048, gpu_layers='3', temperature=0, top_k=22)
            saved = dash.json(route, {'name': 'Fresh custom', 'options': options})['preset']
            assert all(saved['options'][key] == value for key, value in options.items())
            lab.quit(child)
        with lab.launch() as child:
            dash = lab.ready(child)
            assert saved in dash.json(route)['presets']
            assert dash.json('/api/status')['run']['state'] == 'idle'
            lab.quit(child)
    finally:
        current = registration()
        if current and current[0] == lab.install:
            lab.remove()


@contextmanager
def _wait_and_track(port):
    poll(lambda: listeners_on(port), bool, 125)
    with track_listener(port) as process:
        yield process
