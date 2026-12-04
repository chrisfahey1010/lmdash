from http.server import BaseHTTPRequestHandler, HTTPServer
import socket
from types import SimpleNamespace

import pytest


def unit_properties(desktop, **overrides):
    python, *args = desktop.ARGV
    values = dict(Id=desktop.UNIT, Description='LMDash packaged dashboard (' + 'a' * 64 + ')',
                  LoadState='loaded', FragmentPath=str(desktop.FRAGMENT),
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
def packaged_profile(tmp_path, monkeypatch):
    from lmdash import package_desktop as desktop
    from lmdash.settings import Settings

    monkeypatch.setenv('HOME', str(tmp_path))
    for key in ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(desktop, '_fragment', lambda: 'LMDash packaged dashboard (' + 'a' * 64 + ')')
    return desktop, Settings.load()


@pytest.fixture
def runtime(packaged_profile, monkeypatch):
    desktop, _ = packaged_profile
    monkeypatch.setattr(desktop, '_ui_identity', lambda: ('a' * 64, '1' * 64))
    return packaged_profile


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
    assert calls == ['show', 'show']


def test_open_reclassifies_occupied_port_after_another_open_started(runtime, monkeypatch, capsys):
    from dataclasses import replace
    import os
    desktop, settings = runtime
    with HTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler) as server:
        settings = replace(settings, port=server.server_port)
        now = desktop.Invocation(os.getpid(), 'b' * 32, '/app.slice/' + desktop.UNIT)
        states = iter(['stopped', now, now, now])
        monkeypatch.setattr(desktop, '_unit', lambda **kw: next(states))
        monkeypatch.setattr(desktop, '_process', lambda owner: 42)
        monkeypatch.setattr(desktop, '_request', lambda *_: desktop._identity(now.id, settings, 'a' * 64, '1' * 64))
        monkeypatch.setattr(desktop.Settings, 'load', lambda: settings)
        monkeypatch.setattr(desktop, '_command', lambda *a, **kw: pytest.fail('started or reloaded twice'))
        desktop.open_dashboard(settings, browser=False)
        assert capsys.readouterr().out.strip() == f'http://127.0.0.1:{server.server_port}'


def test_profile_identity_survives_first_legacy_config_write(runtime):
    desktop, settings = runtime
    settings.data.mkdir(parents=True)
    (settings.data / 'library.sqlite3').touch()
    settings.state.mkdir(parents=True)
    boot = desktop.Settings.load()
    assert boot.legacy and not boot.config_path.parent.exists()
    before = desktop._identity('b' * 32, boot, 'a' * 64, '1' * 64)
    boot.config_path.parent.mkdir(parents=True)
    boot.config_path.write_text('# First explicit setup write to existing profile\n')
    assert desktop._identity('b' * 32, desktop.Settings.load(), 'a' * 64, '1' * 64) == before


@pytest.mark.parametrize('problem', ['wrong-profile', 'old-build', 'old-index', 'foreign-listener', 'disappears', None])
def test_open_uses_peer_verified_readiness_without_http(runtime, monkeypatch, problem):
    from dataclasses import replace
    from threading import Thread

    desktop, settings = runtime
    calls = []
    invocation = desktop.Invocation(100, 'b' * 32, '/app.slice/' + desktop.UNIT)
    monkeypatch.setattr(desktop, '_unit', lambda **kwargs:
                        'stopped' if problem == 'disappears' and not kwargs.get('starting') else invocation)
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
                assert calls == [['/usr/bin/xdg-open', f'http://127.0.0.1:{server.server_port}']] * 2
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


def test_open_refuses_fragment_with_unmanifested_changes(tmp_path, monkeypatch):
    from hashlib import sha256
    import json
    from lmdash import package_desktop as desktop
    from lmdash.settings import Settings

    monkeypatch.setattr(desktop, 'ROOT', tmp_path)
    monkeypatch.setattr(desktop, '_trusted', lambda path: None)
    unit = tmp_path / desktop.UNIT
    monkeypatch.setattr(desktop, 'FRAGMENT', unit)
    write_package_ui(tmp_path, 'a')
    description = 'LMDash packaged dashboard (' + 'c' * 64 + ')'
    approved = (f'[Unit]\nDescription={description}\n[Service]\nWorkingDirectory={tmp_path}\n'
                f'ExecStart={" ".join(desktop.ARGV)}\n').encode()
    build_path = tmp_path / 'desktop-build.json'
    manifest = json.loads(build_path.read_text())
    manifest['unit_description'] = description
    manifest['files']['usr/lib/systemd/user/' + desktop.UNIT] = sha256(approved).hexdigest()
    build_path.write_text(json.dumps(manifest))
    # This harmless operational change preserves the expected argv and cwd.
    unit.write_bytes(approved + b'UMask=0022\n')
    monkeypatch.setattr(desktop, 'user_systemctl', lambda *a, **kw: pytest.fail('queried manager before auditing disk'))
    with pytest.raises(RuntimeError, match='unit.*manifest'):
        desktop.open_dashboard(Settings.load(), browser=False)


def test_stopped_stale_unit_is_reloaded_even_when_manager_sees_same_mtime(runtime, monkeypatch):
    from dataclasses import replace
    desktop, settings = runtime
    current = 'LMDash packaged dashboard (' + 'c' * 64 + ')'
    previous = 'LMDash packaged dashboard (' + 'b' * 64 + ')'
    monkeypatch.setattr(desktop, '_fragment', lambda: current)
    calls = []

    def manager(args, **kwargs):
        calls.append(args[0])
        if args[0] == 'show-environment':
            return SimpleNamespace(returncode=0, stdout=f"HOME='{settings.state.parents[2]}'\n")
        if args[0] == 'daemon-reload':
            return SimpleNamespace(returncode=0, stdout='')
        if args[0] == 'start':
            assert calls == ['show', 'show-environment', 'daemon-reload', 'show', 'start']
            return SimpleNamespace(returncode=1, stdout='')  # No actual start in this fixture.
        return unit_properties(desktop, Description=current if 'daemon-reload' in calls else previous)

    monkeypatch.setattr(desktop, 'user_systemctl', manager)
    with socket.socket() as temporary:
        temporary.bind(('127.0.0.1', 0))
        settings = replace(settings, port=temporary.getsockname()[1])
    with pytest.raises(RuntimeError, match='could not start'):
        desktop.open_dashboard(settings, browser=False)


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
    from lmdash.settings import ProfilePaths

    state = tmp_path / 'state'
    paths = ProfilePaths(tmp_path / 'cfg/config.toml', tmp_path / 'data', state)
    with dashboard_profile_lock(paths):
        with pytest.raises(RuntimeError, match='already using this profile'):
            with dashboard_profile_lock(paths):
                pytest.fail('unexpected concurrent profile access')
    with dashboard_profile_lock(paths):
        pass


@pytest.mark.parametrize('shared', ['config_path', 'data', 'state'])
def test_dashboard_locks_each_shared_canonical_profile_directory(tmp_path, shared):
    from lmdash.__main__ import dashboard_profile_lock
    from lmdash.settings import ProfilePaths

    first = ProfilePaths(tmp_path / 'cfg/config.toml', tmp_path / 'data', tmp_path / 'state')
    second = ProfilePaths(tmp_path / 'cfg2/config.toml', tmp_path / 'data2', tmp_path / 'state2')
    with dashboard_profile_lock(first):
        original, alias = getattr(first, shared), getattr(second, shared)
        if shared == 'config_path':
            alias.parent.symlink_to(original.parent, target_is_directory=True)
        else:
            alias.symlink_to(original, target_is_directory=True)
        with pytest.raises(RuntimeError, match='already using this profile'):
            with dashboard_profile_lock(second):
                pytest.fail('shared resource did not contend')
        isolated = ProfilePaths(tmp_path / 'all/config.toml', tmp_path / 'all', tmp_path / 'all')
        with dashboard_profile_lock(isolated):
            pass  # No self contention when all XDG bases are equal.
    with dashboard_profile_lock(second):
        pass  # Legacy symlinks remain usable after the previous dashboard quits.


def test_package_quit_uses_the_verified_old_invocation_not_current_config(runtime, monkeypatch):
    import subprocess
    import sys

    desktop, _ = runtime
    monkeypatch.setattr(desktop.Settings, 'load', lambda: pytest.fail('Quit must not read the edited config'))

    with subprocess.Popen([sys.executable, '-c', "input()"], stdin=subprocess.PIPE) as worker:
        invocation = desktop.Invocation(worker.pid, 'b' * 32, '/app.slice/' + desktop.UNIT)
        monkeypatch.setattr(desktop, '_unit', lambda **kwargs: invocation if worker.poll() is None else 'stopped')
        monkeypatch.setattr(desktop, '_process', lambda owner, **kw: 42)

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


@pytest.mark.parametrize('trusted', [True, False], ids=['system-python', 'wrong-executable'])
def test_quit_accepts_replaced_system_python_with_real_process_identity(runtime, tmp_path, monkeypatch, trusted):
    import os
    from pathlib import Path
    from shutil import copy2
    import subprocess
    import sys

    desktop, _ = runtime
    expected = tmp_path / 'python3.12'
    executable = expected if trusted else tmp_path / 'other-python'
    copy2(sys.executable, executable)
    argv = (str(expected), '-I', '-S', '-c', 'import sys; sys.stdin.readline()')
    invocation_id = 'b' * 32
    monkeypatch.setattr(desktop, 'ARGV', argv)
    monkeypatch.setattr(desktop, 'ROOT', tmp_path)

    with subprocess.Popen(argv, executable=executable, cwd=tmp_path, stdin=subprocess.PIPE,
                          env=os.environ | {'INVOCATION_ID': invocation_id}) as worker:
        assert worker.stdin is not None
        try:
            pid = Path('/proc') / str(worker.pid)
            invocation = desktop.Invocation(worker.pid, invocation_id, (pid / 'cgroup').read_text().strip()[3:])
            started = desktop.metadata._process_identity(pid)[0]
            executable.unlink()
            copy2(sys.executable, expected)
            assert (pid / 'exe').readlink() == Path(f'{executable} (deleted)')
            original_stat = Path.stat

            def stat_path(path, **kwargs):
                result = original_stat(path, **kwargs)
                if path == pid / 'exe':
                    # Stand in for root ownership only; device/inode, mode and link count are real.
                    values = list(result)
                    values[4] = 0
                    return os.stat_result(values)
                return result

            monkeypatch.setattr(Path, 'stat', stat_path)
            with pytest.raises(RuntimeError, match='Cannot verify'):
                desktop._process(invocation)
            if trusted:
                assert desktop._process(invocation, quitting=True) == started
                changed = desktop.Invocation(worker.pid, 'a' * 32, invocation.cgroup)
                with pytest.raises(RuntimeError, match='Cannot verify'):
                    desktop._process(changed, quitting=True)
            else:
                with pytest.raises(RuntimeError, match='Cannot verify'):
                    desktop._process(invocation, quitting=True)
        finally:
            worker.stdin.close()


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
    write_package_ui(tmp_path, 'a')
    path = tmp_path / 'desktop-build.json'
    manifest = json.loads(path.read_text())
    manifest['source_revision'] = revision
    manifest['files'].update({f'usr/lib/lmdash/vendor/sample/module{i}.py': 'a' * 64 for i in range(600)})
    path.write_text(json.dumps(manifest))
    assert desktop.load_ui().build == 'a' * 64
    (tmp_path / 'web/dist/index.html').write_text('<title>Mixed package build</title>')
    with pytest.raises(RuntimeError, match='assets do not match'):
        desktop.load_ui()


def write_package_ui(root, label):
    from hashlib import sha256
    import json

    assets = {f'assets/index-{label * 8}.js': f'// UI {label}'.encode(),
              f'assets/index-{label * 8}.css': f'/* UI {label} */'.encode(),
              'mark.svg': f'<svg><title>{label}</title></svg>'.encode()}
    assets['index.html'] = (f'<link href="/mark.svg" rel="icon">'
                            f'<script src="/assets/index-{label * 8}.js"></script>'
                            f'<link href="/assets/index-{label * 8}.css" rel="stylesheet">').encode()
    dist = root / 'web/dist'
    (dist / 'assets').mkdir(parents=True, exist_ok=True)
    for path in (dist / 'assets').iterdir():
        path.unlink()
    for name, body in assets.items():
        (dist / name).write_bytes(body)
    (root / 'desktop-build.json').write_text(json.dumps({
        'schema_version': 1, 'tag': 'v0.1.0-ci.3', 'source_revision': label * 40,
        'build_id': label * 64,
        'files': {'usr/lib/lmdash/web/dist/' + name: sha256(body).hexdigest() for name, body in assets.items()},
    }))
    return assets


def test_running_package_serves_its_original_ui_after_replacement(runtime, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from lmdash import __main__ as cli

    desktop, settings = runtime
    monkeypatch.setattr(cli, 'ROOT', tmp_path)
    monkeypatch.setattr(desktop, 'ROOT', tmp_path)
    monkeypatch.setattr(desktop, '_trusted', lambda _: None)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'no-manager'))
    original = write_package_ui(tmp_path, 'a')
    app, _ = cli.dashboard_app(settings, deb=True)
    replacement = write_package_ui(tmp_path, 'b')
    newer, _ = cli.dashboard_app(settings, deb=True)

    for application, own, other in ((app, original, replacement), (newer, replacement, original)):
        client = TestClient(application, base_url=f'http://127.0.0.1:{settings.port}')
        for name, body in own.items():
            url = '/' + ('' if name == 'index.html' else name)
            reply = client.get(url)
            assert reply.status_code == 200 and reply.content == body, name
            assert reply.headers['x-content-type-options'] == 'nosniff'
        reply = client.head('/index.html')
        assert reply.status_code == 200 and not reply.content
        assert reply.headers['cache-control'] == 'no-store'
        assert int(reply.headers['content-length']) == len(own['index.html'])
        for name in other.keys() - own.keys():
            assert client.get('/' + name).status_code == 404
        assert client.get('/', headers={'Origin': 'https://example.test'}).status_code == 403
    (tmp_path / 'web/dist/mark.svg').write_bytes(b'replaced without its manifest')
    with pytest.raises(RuntimeError, match='assets do not match'):
        cli.dashboard_app(settings, deb=True)


def test_real_service_open_refuses_live_upgrade_then_quits_from_boot_profile(packaged_profile, tmp_path, monkeypatch, capsys):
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

    desktop, settings = packaged_profile
    project = Path(__file__).resolve().parents[1]
    with socket.socket() as temporary:
        temporary.bind(('127.0.0.1', 0))
        port = temporary.getsockname()[1]
    settings.config_path.parent.mkdir(parents=True, mode=0o700)
    settings.config_path.write_text(f'version = 1\nport = {port}\n')
    settings.config_path.chmod(0o600)
    settings = desktop.Settings.load()
    ui = write_package_ui(tmp_path, 'a')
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
desktop._unit = lambda **kw: desktop.Invocation(os.getpid(), {invocation_id!r}, {cgroup!r})
desktop._fragment = lambda: None
desktop._trusted = lambda _: None
del os.environ['INVOCATION_ID']  # Production bootstrap removes ambient variables.
desktop.serve_systemd()
''')
    argv = (sys.executable, '-I', '-B', '-S', str(bootstrap), 'serve-systemd')
    monkeypatch.setattr(desktop, 'ROOT', tmp_path)
    monkeypatch.setattr(desktop, 'ARGV', argv)
    monkeypatch.setattr(desktop, '_trusted', lambda _: None)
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
                connection.request('GET', '/api/health')
                response = connection.getresponse()
                assert response.status == 200 and json.loads(response.read()) == {'app': 'lmdash', 'status': 'ok'}
                connection.request('GET', '/api/setup/status')
                response = connection.getresponse()
                body = json.loads(response.read())
                assert response.status == 200 and body['install_kind'] == 'deb', body
                connection.request('GET', '/')
                response = connection.getresponse()
                assert response.getheader('Cache-Control') == 'no-store'
                assert response.read() == ui['index.html']
                connection.request('GET', '/', headers={'If-None-Match': '"old-package-index"'})
                response = connection.getresponse()
                assert response.status == 200 and response.read() == ui['index.html']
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

                write_package_ui(tmp_path, 'c')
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