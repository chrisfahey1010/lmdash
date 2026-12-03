from http.server import BaseHTTPRequestHandler, HTTPServer
import socket
from types import SimpleNamespace

import pytest


def unit_properties(desktop, **overrides):
    python, *args = desktop.ARGV
    values = dict(Id=desktop.UNIT, LoadState='loaded', FragmentPath=str(desktop.FRAGMENT),
                  WorkingDirectory=str(desktop.ROOT), DropInPaths='', NeedDaemonReload='no',
                  RootDirectory='', RootImage='', Transient='no', ActiveState='inactive',
                  SubState='dead', Job='', MainPID='0', InvocationID='', ControlGroup='',
                  ExecStart=f'{{ path={python} ; argv[]={" ".join((python, *args))} ; ignore_errors=no ; '
                            'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }')
    values.update(overrides)
    return SimpleNamespace(returncode=0, stdout=''.join(f'{key}={value}\n' for key, value in values.items()))


@pytest.mark.parametrize('override', [
    {'FragmentPath': '/home/user/.config/systemd/user/lmdash-desktop.service'},
    {'WorkingDirectory': '/other'}, {'ExecStart': '/usr/bin/python3.12 -m lmdash serve'},
    {'DropInPaths': '/home/user/user.conf'}, {'NeedDaemonReload': 'yes'},
    {'LoadState': 'masked'}, {'ActiveState': 'unknown'}, {'Job': '87'},
])
def test_open_refuses_unapproved_effective_units_before_start(runtime, monkeypatch, override):
    desktop, settings = runtime
    calls = []

    def manager(args, **kwargs):
        calls.append(args[0])
        return unit_properties(desktop, **override)

    monkeypatch.setattr(desktop, 'user_systemctl', manager)
    with pytest.raises(RuntimeError, match='lmdash-desktop.service'):
        desktop.open_dashboard(settings, browser=False)
    assert calls == ['show']


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    from lmdash import package_desktop as desktop
    from lmdash.settings import Settings

    monkeypatch.setenv('HOME', str(tmp_path))
    for key in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(desktop, '_build', lambda: 'a' * 64)
    monkeypatch.setattr(desktop, '_index', lambda: '1' * 64)
    monkeypatch.setattr(desktop, '_fragment', lambda: None)
    return desktop, Settings.load()


def test_unknown_listener_gets_no_connections_or_start(runtime, monkeypatch):
    from dataclasses import replace

    desktop, settings = runtime
    calls = []

    def manager(args, **kwargs):
        calls.append(args[0])
        return unit_properties(desktop)

    monkeypatch.setattr(desktop, 'user_systemctl', manager)
    with socket.socket() as foreign:
        foreign.bind(('127.0.0.1', 0))
        foreign.listen(5)
        foreign.setblocking(False)
        with pytest.raises(RuntimeError, match='occupied'):
            desktop.open_dashboard(replace(settings, port=foreign.getsockname()[1]), browser=False)
        with pytest.raises(BlockingIOError):
            foreign.accept()
    assert calls == ['show']


@pytest.mark.parametrize('problem', ['wrong-profile', 'old-build', 'old-index', 'foreign-listener', None])
def test_existing_invocation_is_verified_before_http_and_browser(runtime, monkeypatch, problem):
    from dataclasses import replace
    from threading import Thread

    desktop, settings = runtime
    calls = []
    invocation = desktop.Invocation(100, 'b' * 32, '/app.slice/' + desktop.UNIT)
    monkeypatch.setattr(desktop, '_unit', lambda **kwargs: invocation)
    monkeypatch.setattr(desktop, '_process', lambda owner: 42)

    def open_browser(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(desktop.subprocess, 'run', open_browser)

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"app":"lmdash","status":"ok"}')

        def log_message(self, format, *args):
            pass

    with HTTPServer(('127.0.0.1', 0), Health) as server:
        settings = replace(settings, port=server.server_port)
        monkeypatch.setattr(desktop.Settings, 'load', lambda: settings)
        identity = desktop._identity(invocation.id, settings, 'a' * 64, '1' * 64)
        if problem in ('wrong-profile', 'old-build', 'old-index'):
            identity[{'wrong-profile': 'profile', 'old-build': 'build_id', 'old-index': 'index'}[problem]] = 'e' * 64
        monkeypatch.setattr(desktop, '_request', lambda *_: identity)
        if problem != 'foreign-listener':
            monkeypatch.setattr(desktop, '_listener', lambda *_: frozenset({'123'}))
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        try:
            if problem:
                with pytest.raises(RuntimeError, match='Quit|occupied'):
                    desktop.open_dashboard(settings, browser=True)
                assert calls == []
            else:
                desktop.open_dashboard(settings, browser=True)
                desktop.open_dashboard(settings, browser=True)
                assert calls == ['/api/health', ['/usr/bin/xdg-open', f'http://127.0.0.1:{server.server_port}']] * 2
        finally:
            server.shutdown()
            thread.join()


def test_first_open_rechecks_effective_unit_after_reload(runtime, monkeypatch):
    from dataclasses import replace

    desktop, settings = runtime
    calls = []

    def manager(args, **kwargs):
        calls.append(args[0])
        if args[0] == 'show-environment':
            return SimpleNamespace(returncode=0, stdout=f"HOME='{settings.state.parents[2]}'\n")
        if args[0] == 'daemon-reload':
            return SimpleNamespace(returncode=0, stdout='')
        if 'daemon-reload' in calls:
            return unit_properties(desktop, DropInPaths='unexpected.conf')
        return unit_properties(desktop, LoadState='not-found', FragmentPath='', WorkingDirectory='', ExecStart='')

    monkeypatch.setattr(desktop, 'user_systemctl', manager)
    with socket.socket() as temporary:
        temporary.bind(('127.0.0.1', 0))
        settings = replace(settings, port=temporary.getsockname()[1])
    with pytest.raises(RuntimeError, match='drop-in overrides'):
        desktop.open_dashboard(settings, browser=False)
    assert calls == ['show', 'show-environment', 'daemon-reload', 'show']


def test_terminal_profile_mismatch_never_starts_the_other_profile(runtime, monkeypatch):
    from dataclasses import replace

    desktop, settings = runtime
    calls = []

    def manager(args, **kwargs):
        calls.append(args[0])
        if args[0] == 'show-environment':
            return SimpleNamespace(returncode=0, stdout='XDG_STATE_HOME=/some/other/profile\n')
        return unit_properties(desktop)

    monkeypatch.setattr(desktop, 'user_systemctl', manager)
    with socket.socket() as temporary:
        temporary.bind(('127.0.0.1', 0))
        settings = replace(settings, port=temporary.getsockname()[1])
    with pytest.raises(RuntimeError, match='select different LMDash profiles'):
        desktop.open_dashboard(settings, browser=False)
    assert calls == ['show', 'show-environment']


def test_shutdown_refuses_pending_claim(tmp_path):
    from lmdash.runs import Runs

    runs = Runs(tmp_path, legacy_observation=False)
    runs._write({'id': 'a' * 32, 'owner': 'b' * 32, 'port': 36333, 'name': 'fixture',
                 'argv': ['/fixture/model'], 'submission_pending': True})
    with pytest.raises(RuntimeError, match='claim'):
        runs.begin_shutdown()


def test_launch_reservation_blocks_quit_before_claim_is_published(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from lmdash.runs import Runs

    runs = Runs(tmp_path, legacy_observation=False, reservation_check=lambda port: False)
    entering, release = Event(), Event()
    monkeypatch.setattr(runs, '_status', lambda _: {'managed': False})

    def publish(*args):
        entering.set()
        assert release.wait(3)
        runs._write({'id': 'a' * 32, 'owner': 'b' * 32, 'port': 36333, 'name': 'fixture',
                     'argv': ['/fixture/model'], 'submission_pending': True})

    monkeypatch.setattr(runs, '_launch_locked', publish)
    with ThreadPoolExecutor(max_workers=1) as executor:
        starting = executor.submit(runs.launch, ['/fixture/model'], 'fixture', 36333)
        try:
            assert entering.wait(3)
            assert not (tmp_path / 'run.json').exists()
            with pytest.raises(RuntimeError, match='claim'):
                runs.begin_shutdown()
        finally:
            release.set()
        starting.result(timeout=3)
    with pytest.raises(RuntimeError, match='claim'):
        runs.begin_shutdown()


@pytest.mark.parametrize('change', ['replaced directory', 'broken ownership symlink'])
def test_shutdown_refuses_unknown_record_location(tmp_path, change):
    from lmdash.runs import Runs

    state = tmp_path / 'state'
    runs = Runs(state, legacy_observation=False)
    if change == 'replaced directory':
        state.rename(tmp_path / 'hidden-state')
        state.mkdir()
    else:
        (state / 'run.json').symlink_to(state / 'missing-record')
    with pytest.raises(RuntimeError, match='unverified model claim'):
        runs.begin_shutdown()


@pytest.mark.parametrize('operation', ['start', 'switch', 'restore'])
def test_shutdown_gate_disables_new_run_claims(tmp_path, operation):
    from lmdash.runs import Runs

    runs = Runs(tmp_path, legacy_observation=False)
    runs.begin_shutdown()
    with pytest.raises(RuntimeError, match='quitting'):
        if operation == 'restore':
            runs.restore('a' * 32, lambda *args: pytest.fail('Unexpected restore preflight'))
        else:
            runs.launch(['/fixture/model'], 'fixture', 36333, 'a' * 32 if operation == 'switch' else None)
    assert not (tmp_path / 'run.json').exists()


def test_second_dashboard_cannot_use_same_state_directory(tmp_path):
    from lmdash.__main__ import dashboard_profile_lock

    state = tmp_path / 'state'
    with dashboard_profile_lock(state):
        with pytest.raises(RuntimeError, match='already using this profile'):
            with dashboard_profile_lock(state):
                pytest.fail('unexpected concurrent profile access')
    with dashboard_profile_lock(state):
        pass


def test_package_quit_uses_the_verified_old_invocation_not_current_config(runtime, monkeypatch):
    import subprocess
    import sys

    desktop, _ = runtime
    monkeypatch.setattr(desktop.Settings, 'load', lambda: pytest.fail('Quit must not read the edited config'))
    monkeypatch.setattr(desktop, '_health', lambda *_: pytest.fail('Quit must not use TCP'))

    with subprocess.Popen([sys.executable, '-c', "input()"], stdin=subprocess.PIPE) as worker:
        invocation = desktop.Invocation(worker.pid, 'b' * 32, '/app.slice/' + desktop.UNIT)
        monkeypatch.setattr(desktop, '_unit', lambda **kwargs: invocation if worker.poll() is None else 'stopped')
        monkeypatch.setattr(desktop, '_process', lambda owner: 42)

        def request(owner, operation):
            assert (owner, operation) == (invocation, 'quit')
            assert worker.stdin is not None
            worker.stdin.write(b'\n')
            worker.stdin.flush()
            return {'v': 1, 'invocation': owner.id, 'state': 'quitting', 'build_id': 'c' * 64}

        monkeypatch.setattr(desktop, '_request', request)
        try:
            desktop.quit_dashboard()
            assert worker.poll() == 0
        finally:
            if worker.poll() is None:
                worker.terminate()


def test_package_desktop_error_has_dialog_and_cli_diagnostic(runtime, monkeypatch, capsys):
    from lmdash import __main__ as cli

    desktop, settings = runtime
    calls = []
    monkeypatch.setattr(cli, 'ROOT', desktop.ROOT)
    monkeypatch.setattr(cli.sys, 'argv', [str(desktop.ROOT / 'bootstrap.py'), 'open', '--desktop'])
    monkeypatch.setattr(desktop.Settings, 'load', lambda: settings)

    def refused(*args, **kwargs):
        raise RuntimeError('Virtual test failure: use Quit and retry.')

    monkeypatch.setattr(desktop, 'open_dashboard', refused)
    monkeypatch.setattr(desktop.subprocess, 'run', lambda cmd, **kwargs: calls.append(cmd))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert calls[0][0] == '/usr/bin/zenity'
    assert 'Virtual test failure' in capsys.readouterr().err


@pytest.mark.parametrize('revision', ['c' * 40, 'd' * 64])
def test_reads_realistic_size_package_manifest_and_checks_index(tmp_path, monkeypatch, revision):
    import hashlib
    import json

    from lmdash import package_desktop as desktop

    monkeypatch.setattr(desktop, 'ROOT', tmp_path)
    monkeypatch.setattr(desktop, '_trusted', lambda path: None)
    index = tmp_path / 'web/dist/index.html'
    index.parent.mkdir(parents=True)
    index.write_text('<title>Current package build</title>')
    files = {f'usr/lib/lmdash/vendor/sample/module{i}.py': 'a' * 64 for i in range(600)}
    files['usr/lib/lmdash/web/dist/index.html'] = hashlib.sha256(index.read_bytes()).hexdigest()
    (tmp_path / 'desktop-build.json').write_text(json.dumps({
        'schema_version': 1, 'tag': 'v0.1.0-rc.1', 'source_revision': revision, 'build_id': 'a' * 64, 'files': files,
    }))
    assert desktop._build() == 'a' * 64
    index.write_text('<title>Mixed package build</title>')
    with pytest.raises(RuntimeError, match='assets do not match'):
        desktop._build()


def test_real_service_open_refuses_live_upgrade_then_quits_from_boot_profile(runtime, tmp_path, monkeypatch, capsys):
    """Stub only manager/filesystem installation evidence, not PID, socket, or HTTP."""
    from http.client import HTTPConnection
    import json
    import os
    from pathlib import Path
    import site
    import subprocess
    import sys
    import tempfile
    from time import monotonic, sleep

    desktop, settings = runtime
    project = Path(__file__).resolve().parents[1]
    with socket.socket() as temporary:
        temporary.bind(('127.0.0.1', 0))
        port = temporary.getsockname()[1]
    settings.config_path.parent.mkdir(parents=True, mode=0o700)
    settings.config_path.write_text(f'version = 1\nport = {port}\n')
    settings.config_path.chmod(0o600)
    settings = desktop.Settings.load()
    dist = tmp_path / 'web/dist'
    dist.mkdir(parents=True)
    (dist / 'index.html').write_text('<!doctype html><title>Packaged test</title>')
    invocation_id = 'b' * 32
    cgroup = Path('/proc/self/cgroup').read_text().strip().removeprefix('0::')
    bootstrap = tmp_path / 'bootstrap.py'
    bootstrap.write_text(f'''
import os, sys
from pathlib import Path
sys.path[:0] = [{str(project)!r}, {site.getsitepackages()[0]!r}]
from lmdash import package_desktop as desktop, __main__ as cli
desktop.ROOT = cli.ROOT = Path({str(tmp_path)!r})
desktop.ARGV = (sys.executable, '-I', '-B', '-S', sys.argv[0], 'serve-systemd')
desktop._unit = lambda: desktop.Invocation(os.getpid(), {invocation_id!r}, {cgroup!r})
desktop._fragment = lambda: None
desktop._build = lambda: 'a' * 64
desktop._index = lambda: '1' * 64
del os.environ['INVOCATION_ID']  # Production bootstrap removes ambient variables.
desktop.serve_systemd()
''')
    argv = (sys.executable, '-I', '-B', '-S', str(bootstrap), 'serve-systemd')
    monkeypatch.setattr(desktop, 'ROOT', tmp_path)
    monkeypatch.setattr(desktop, 'ARGV', argv)
    with tempfile.TemporaryDirectory(prefix='ld-') as session:
        monkeypatch.setenv('XDG_RUNTIME_DIR', session)  # No host manager IPC.
        with subprocess.Popen(argv, cwd=tmp_path, env=os.environ | {'INVOCATION_ID': invocation_id},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as worker:
            invocation = desktop.Invocation(worker.pid, invocation_id, cgroup)
            monkeypatch.setattr(desktop, '_unit', lambda **kwargs: invocation if worker.poll() is None else 'stopped')
            try:
                deadline = monotonic() + 5
                while monotonic() < deadline and worker.poll() is None:
                    if desktop._socket_path(invocation_id).exists() and desktop._request(invocation, 'identity'):
                        break
                    sleep(0.05)
                else:
                    pytest.fail('Fixture server did not start')
                desktop.open_dashboard(settings, browser=False)
                assert capsys.readouterr().out.strip() == f'http://127.0.0.1:{port}'
                connection = HTTPConnection('127.0.0.1', port, timeout=2)
                connection.request('GET', '/api/setup/status')
                response = connection.getresponse()
                body = json.loads(response.read())
                assert response.status == 200 and body['install_kind'] == 'deb', body
                connection.request('GET', '/')
                response = connection.getresponse()
                assert response.getheader('Cache-Control') == 'no-store'
                etag = response.getheader('ETag')
                assert etag is not None and b'Packaged test' in response.read()
                connection.request('GET', '/', headers={'If-None-Match': etag})
                response = connection.getresponse()
                assert response.status == 200 and b'Packaged test' in response.read()
                connection.close()

                settings.state.joinpath('run.json').write_text(json.dumps({
                    'id': 'a' * 32, 'owner': 'b' * 32, 'port': 36333, 'name': 'fixture',
                    'argv': ['/fixture/model'], 'submission_pending': True,
                }))
                settings.state.joinpath('run.json').chmod(0o600)
                with pytest.raises(RuntimeError, match='claim'):
                    desktop.quit_dashboard()
                assert worker.poll() is None
                settings.state.joinpath('run.json').unlink()

                monkeypatch.setattr(desktop, '_build', lambda: 'c' * 64)
                with pytest.raises(RuntimeError, match='Another LMDash package build'):
                    desktop.open_dashboard(settings, browser=False)
                settings.config_path.write_text('invalid TOML; this must not affect Quit')
                desktop.quit_dashboard()
                assert worker.poll() == 0
                assert not desktop._socket_path(invocation_id).exists()
                assert not desktop.metadata.listener_inodes(port, monotonic() + 1)
            except BaseException as exc:
                if worker.poll() is None:
                    worker.terminate()
                _, stderr = worker.communicate(timeout=10)
                exc.add_note(stderr)
                raise