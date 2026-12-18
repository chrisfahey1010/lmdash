"""Portable launcher checks; real shell/install verification is separate."""
from contextlib import contextmanager, nullcontext
import importlib.util
import os
from pathlib import Path
import socket
import sys
from threading import Event, Thread
from types import SimpleNamespace

import pytest


ENTRY = Path(__file__).resolve().parents[1] / 'packaging/windows/launcher.py'


@pytest.fixture
def launcher():
    spec = importlib.util.spec_from_file_location('lmdash_installed_launcher', ENTRY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fixed_loopback_bind_excludes_other_binders_and_does_not_accept(launcher, monkeypatch):
    assert (launcher.HOST, launcher.PORT) == ('127.0.0.1', 7878)
    # Never use the real app port on the development machine. SO_REUSEADDR=0
    # on Linux is sufficient to verify this handoff; Winsock uses its native flag.
    monkeypatch.setattr(launcher, 'PORT', 0)
    if not hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
        monkeypatch.setattr(socket, 'SO_EXCLUSIVEADDRUSE', socket.SO_REUSEADDR, raising=False)
        monkeypatch.setattr(launcher, '_EXCLUSIVE', 0)
    with launcher.reserve_listener() as reserved, socket.socket() as other:
        assert reserved.getsockname()[0] == '127.0.0.1'
        assert not reserved.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        with pytest.raises(OSError):
            other.bind(reserved.getsockname())


def test_bundle_ui_is_independent_of_cwd(launcher, tmp_path, monkeypatch):
    bundle = tmp_path / 'Installed app 雪' / '_internal'
    ui = bundle / 'web/dist'
    ui.mkdir(parents=True)
    (ui / 'index.html').write_text('installed', encoding='utf-8')
    monkeypatch.setattr(sys, '_MEIPASS', str(bundle), raising=False)
    monkeypatch.chdir(tmp_path)
    assert launcher.bundle_ui() == ui
    (ui / 'index.html').unlink()
    with pytest.raises(launcher.LauncherError, match='reinstall'):
        launcher.bundle_ui()


def test_package_gate_prevents_startup_without_opening_or_probing_a_socket(launcher):
    class Occupied:
        @contextmanager
        def unique(self, name):
            assert name == r'Global\LMDash.Windows.PackageGate.v1'
            yield False

    def unexpected():
        pytest.fail('busy instance advanced past the package gate')

    with pytest.raises(launcher.LauncherError, match='running'):
        launcher.launch(Occupied(), unexpected, unexpected, unexpected, unexpected)


def test_mutexes_are_held_until_the_server_thread_and_listener_have_settled(launcher):
    events = []
    stopping_seen = Event()

    class Desktop:
        @contextmanager
        def unique(self, name):
            events.append(name)
            yield True
            assert stopping_seen.is_set() and 'socket-close' in events

        def run(self, poll, stop, open_page):
            assert not poll()
            open_page()
            stop()

        def browser(self):
            pytest.fail('browser must not open before readiness')

    @contextmanager
    def reserve():
        events.append('bind')
        yield 'reserved socket'
        events.append('socket-close')

    def serve(_profile, ui, listener, _ready, stopping):
        assert ui == 'bundle UI' and listener == 'reserved socket'
        assert stopping.wait(3)
        stopping_seen.set()

    launcher.launch(Desktop(), reserve, lambda: 'bundle UI',
                    lambda: nullcontext(SimpleNamespace(log_launcher_event=lambda _: None)),
                    serve)
    assert events == [r'Global\LMDash.Windows.PackageGate.v1', r'Global\LMDash.Windows.Running.v1', 'bind', 'socket-close']


def test_collision_never_opens_a_profile_or_browser(launcher):
    @contextmanager
    def unique(_name):
        yield True

    def unavailable():
        raise launcher.LauncherError('127.0.0.1:7878 is already in use')

    def unexpected(*_args):
        pytest.fail('port collision advanced past bind')

    with pytest.raises(launcher.LauncherError, match='7878'):
        launcher.launch(SimpleNamespace(unique=unique), unavailable, unexpected, unexpected, unexpected)


def test_browser_failure_notifies_without_stopping_dashboard(launcher):
    ready_signalled = Event()
    logs, notices = [], []

    def serve(_listener, ready, stopping):
        ready.set()
        ready_signalled.set()
        assert stopping.wait(3)

    def drive(poll, stop, _open_page):
        assert ready_signalled.wait(3)
        assert not poll()
        stop()

    def fail_browser():
        raise OSError('PRIVATE-LAUNCH-ARGUMENT')

    desktop = SimpleNamespace(run=drive, browser=fail_browser, notify=notices.append)
    launcher.run_session(desktop, object(), serve, logs.append)
    assert logs == ['dashboard_ready', 'browser_failed', 'dashboard_stopped']
    assert len(notices) == 1 and '127.0.0.1:7878' in notices[0] and 'dashboard.log' in notices[0]
    assert 'PRIVATE-LAUNCH-ARGUMENT' not in notices[0]


def test_exact_socket_is_served_only_after_lifespan_startup(launcher):
    import http.client

    from fastapi import FastAPI

    entered, release, ready, stopping, admission_closed, completed = (Event() for _ in range(6))

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app):
        entered.set()
        from asyncio import to_thread
        assert await to_thread(release.wait, 5)
        yield
        assert admission_closed.is_set()
        completed.set()

    app = FastAPI(lifespan=lifespan)

    @app.get('/from-this-process')
    async def identity():
        return {'pid': os.getpid()}

    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        ip, port = listener.getsockname()
        thread = Thread(target=launcher.serve_socket,
                        args=(app, listener, ready, stopping, admission_closed.set))
        thread.start()
        try:
            assert entered.wait(5) and not ready.is_set()
            assert not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            release.set()
            assert ready.wait(5) and listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            client = http.client.HTTPConnection(ip, port, timeout=5)
            try:
                client.request('GET', '/from-this-process')
                response = client.getresponse()
                assert response.status == 200 and response.read() == f'{{"pid":{os.getpid()}}}'.encode()
            finally:
                client.close()
        finally:
            release.set()
            stopping.set()
            thread.join(8)
        assert not thread.is_alive() and completed.is_set() and listener.fileno() == -1


def test_wm_close_and_tray_quit_use_the_same_shutdown_callback():
    from lmdash import windows_tray

    actions = []
    for message, command in [(windows_tray.WM_CLOSE, 0), (windows_tray.WM_COMMAND, windows_tray.QUIT_ID)]:
        assert windows_tray._tray_action(message, command, lambda: actions.append('quit'),
                                         lambda: actions.append('open'))
    assert actions == ['quit', 'quit']


def test_win32_keeps_accepted_mutex_until_process_teardown(monkeypatch):
    from lmdash import windows_tray

    # Python's frozen mappings can still be in use after joining the tray and
    # server. Only a rejected duplicate handle should be closed in Python.
    errors = iter([0, 183])
    handles = iter([10, 11])
    closed = []
    monkeypatch.setattr(windows_tray.C, 'set_last_error', lambda _code: None, raising=False)
    monkeypatch.setattr(windows_tray.C, 'get_last_error', lambda: next(errors), raising=False)
    native = SimpleNamespace(CreateMutexW=lambda _attrs, _owner, _name: next(handles), CloseHandle=closed.append)

    with windows_tray.WindowsTray.unique(native, r'Global\fixture') as accepted:
        assert accepted
    with windows_tray.WindowsTray.unique(native, r'Global\fixture') as accepted:
        assert not accepted
    assert closed == [11]


def test_frozen_launch_must_prepare_before_threads_and_rechecks_search_state(tmp_path, monkeypatch):
    from lmdash import windows_process as win

    events = []
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    monkeypatch.setattr(win, '_frozen_dll_cookie', None, raising=False)
    monkeypatch.setattr(win.os, 'add_dll_directory', lambda p: events.append(('process-only', p)) or object(), raising=False)
    monkeypatch.setattr(win.threading, 'active_count', lambda: 2)

    # Fake only the Win32 boundary, including a later unsafe override.
    def reset(path):
        events.append(('reset', path))
        return True

    def override(_length, _buf):
        return 128

    monkeypatch.setattr(win, '_api', lambda: SimpleNamespace(SetDllDirectoryW=reset, GetDllDirectoryW=override,
                         GetErrorMode=lambda: 0x100, SetErrorMode=lambda value: events.append(('error-mode', value))))
    monkeypatch.setattr(win.C, 'set_last_error', lambda _code: None, raising=False)

    assert not win.engine_launch_supported()
    with pytest.raises(OSError, match='before starting threads'):
        win.prepare_frozen_launcher()
    assert not events
    monkeypatch.setattr(win.threading, 'active_count', lambda: 1)
    win.prepare_frozen_launcher()
    assert events[0:2] == [('reset', None), ('process-only', str(tmp_path))]
    assert win.engine_launch_supported()
    with pytest.raises(OSError, match='already'):
        win.prepare_frozen_launcher()
    assert events.count(('reset', None)) == 1
    with pytest.raises(OSError, match='DLL search override'):
        win._Win32.child_environment(win._api())


def test_native_missing_runtime_exit_is_specific_and_actionable(tmp_path):
    from lmdash import windows_process as win
    from lmdash.windows_runtime import WindowsSetup

    @contextmanager
    def holding():
        yield ('asset',)

    assets = SimpleNamespace(engine_path=tmp_path / 'llama-server.exe', hold_engine=holding)

    def probe(*_a, **_kw):
        win._check_probe_exit(0xC0000135)

    with pytest.raises(RuntimeError, match=r'Microsoft Visual C\+\+ .*x64 Redistributable'):
        WindowsSetup(None, assets, 8080, probe=probe).use_starter_engine()
    with pytest.raises(OSError, match='exit code 1') as fail:
        win._check_probe_exit(1)
    assert not isinstance(fail.value, win.EngineDependencyError)


def test_quit_cancels_download_worker_and_joins_cleanup(tmp_path):
    from lmdash import windows_starter_assets as starter

    entering, cancelled, finishing = (Event() for _ in range(3))

    class Assets(starter.WindowsStarterAssets):
        @staticmethod
        def supported():
            return True

        @contextmanager
        def _job_root(self):
            yield None
            finishing.set()

        def _install(self, _root, _asset, budget):
            entering.set()
            assert budget.cancelled.wait(5)
            cancelled.set()

    assets = Assets(tmp_path)
    assets.start([starter.ENGINE.id])
    assert entering.wait(5)
    assets.close()
    assert cancelled.is_set() and finishing.is_set() and assets.job()['state'] == 'cancelled'
    with pytest.raises(RuntimeError, match='quitting'):
        assets.start([starter.MODEL.id])


def test_quit_refuses_start_waiting_on_asset_verification(tmp_path):
    from lmdash.adapters import LLAMA_CPP
    from lmdash.windows_runtime import WindowsRuns

    verifying, release, completed = (Event() for _ in range(3))
    errors = []

    @contextmanager
    def hold_pair():
        verifying.set()
        assert release.wait(5)
        yield

    def must_not_launch(*_args):
        pytest.fail('A launcher started after Quit closed admission')

    binary = tmp_path / 'llama-server.exe'
    runs = WindowsRuns(SimpleNamespace(engine_path=binary, hold_pair=hold_pair),
                       launch=must_not_launch, port_available=lambda _: True)

    def start():
        try:
            runs.launch((str(binary),), 'fixture', 8080, None, engine=LLAMA_CPP, identity=None,
                        configuration={'starter': True}, cwd=binary.parent, before_claim=lambda: None)
        except RuntimeError as exc:
            errors.append(str(exc))
        finally:
            completed.set()

    t = Thread(target=start)
    t.start()
    try:
        assert verifying.wait(5)
        runs.begin_shutdown()
    finally:
        release.set()
        t.join(6)
    runs.close()
    assert completed.is_set() and errors == ['LMDash is shutting down.']


def test_log_accepts_event_ids_not_arbitrary_exception_data():
    from lmdash import windows_profile

    # Reject before any attempt to access a file or a platform-specific guard.
    with pytest.raises(ValueError, match='event'):
        windows_profile._Profile.log_launcher_event(object(), 'private prompt or file path')


@pytest.mark.skipif(os.name != 'nt', reason='requires the native NTFS profile guard')
def test_installed_log_contains_only_fixed_events_and_rejects_an_aliased_file(tmp_path):
    from lmdash.settings import UnsafeProfile
    from lmdash.windows_profile import open_profile

    with open_profile(tmp_path / 'profile') as profile:
        profile.log_launcher_event('dashboard_ready')
        profile.log_launcher_event('dashboard_stopped')
        log = profile.log_dir / 'dashboard.log'
        assert log.read_text(encoding='utf-8').splitlines() == [
            'Application startup complete', 'Application shutdown complete']
        alias = tmp_path / 'elsewhere.log'
        os.link(log, alias)
        with pytest.raises(UnsafeProfile):
            profile.check_logs()
        profile.log_launcher_event('browser_failed')
        assert 'browser' not in alias.read_text(encoding='utf-8')


def test_tray_initialization_failure_shows_actionable_error(launcher, monkeypatch):
    from lmdash import windows_tray

    def broken_tray(*_):
        raise OSError('private exception detail')

    messages = []
    monkeypatch.setattr(windows_tray, 'WindowsTray', broken_tray)
    monkeypatch.setattr(launcher, 'show_tray_startup_error', messages.append, raising=False)
    assert launcher.main() == 1
    assert len(messages) == 1 and 'Restart Windows Explorer' in messages[0]
    assert 'private exception detail' not in messages[0]


def test_assembled_installed_api_serves_ui_and_shuts_down(launcher, tmp_path):
    import tomllib

    from fastapi.testclient import TestClient
    from lmdash.settings import ProfilePaths

    (tmp_path / 'data').mkdir()
    ui = tmp_path / 'dist'
    ui.mkdir()
    (ui / 'index.html').write_text('<h1>Installed assets</h1>', encoding='utf-8')
    events = []
    profile = SimpleNamespace(paths=ProfilePaths(tmp_path / 'config.toml', tmp_path / 'data', tmp_path / 'state'),
                              read_config=lambda: SimpleNamespace(raw=b'version = 1\n') if events else None,
                              publish_config=lambda raw: events.append(tomllib.loads(raw.decode())),
                              check_catalog=lambda: None, log_launcher_event=events.append)

    def serve(app, listener, ready, stopping, close):
        with TestClient(app, base_url=launcher.URL) as client:
            assert client.get('/api/health').json() == {'app': 'lmdash', 'status': 'ok'}
            setup = client.get('/api/setup/status').json()
            assert setup['install_kind'] == 'bundle'
            assert setup['workspace']['gpu']['state'] == 'missing'
            assert client.get('/api/setup/workspace/gpu/job').status_code == 200
            assert client.get('/api/setup/workspace/gpu/job').json() is None
            assert client.get('/').text == '<h1>Installed assets</h1>'
            close()

    launcher.serve_installed(profile, ui, None, Event(), Event(), server=serve)
    assert events == [{'version': 1}]
