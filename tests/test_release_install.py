"""Black-box release installer tests; paths and child tools are disposable."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest


INSTALLER = Path(__file__).resolve().parents[1] / 'install.py'
PYTHON = shutil.which('python3.12') or ''
pytestmark = pytest.mark.skipif(sys.platform != 'linux' or os.geteuid() == 0 or not PYTHON,
                                reason='The candidate installer requires unprivileged Linux and Python 3.12')


@pytest.fixture
def release(tmp_path):
    home = tmp_path / 'test home'
    home.mkdir()
    bundle = tmp_path / 'candidate'
    bundle.mkdir()
    payload = {
        'install.py': INSTALLER.read_bytes(),
        'pyproject.toml': b'[project]\nname="lmdash"\nversion="0.1.0"\n',
        'uv.lock': b'fixture lock\n',
        'README.md': b'fixture release documentation\n',
        'SETUP.md': b'fixture setup documentation\n',
        'examples/config.example.toml': b'version = 1\n',
        'lmdash/__init__.py': b'',
        'lmdash/__main__.py': b'''import json, os, sys, time
if os.environ.get('INSTALL_TEST_WAIT') == '1' and sys.argv[1:] == ['serve']:
    print('fixture ready', flush=True)
    time.sleep(15)
else:
    if sys.argv[1:] == ['url'] and (path := os.environ.get('INSTALL_TEST_SCOPE_LOG')):
        with open(path, 'w') as log:
            json.dump({k: os.environ.get(k) for k in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME')}, log)
    print(sys.argv[1:])
''',
        'packaging/lmdash.svg': b'<svg/>',
        'web/dist/index.html': b'prebuilt fixture\n',
    }
    for name, content in payload.items():
        path = bundle / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)
    meta = dict(schema_version=1, tag='v0.1.0-rc.1', source_revision='a' * 40,
                platform='linux-x86_64', python='3.12',
                files={name: hashlib.sha256(content).hexdigest() for name, content in payload.items()})
    (bundle / 'release.json').write_text(json.dumps(meta))
    uv = tmp_path / 'uv'
    uv.write_text(f'''#!{PYTHON}
import json, os, pathlib, sys
with open(os.environ['INSTALL_TEST_LOG'], 'a') as f:
    print(json.dumps([sys.argv[1:], os.getcwd(), dict(os.environ)]), file=f)
pathlib.Path('.venv/bin').mkdir(parents=True)
pathlib.Path('.venv/bin/python').symlink_to('/bin/false' if os.environ.get('INSTALL_TEST_BROKEN_VENV') else sys.argv[-1])
pathlib.Path('.venv/pyvenv.cfg').write_text('home = ' + str(pathlib.Path(sys.argv[-1]).parent) + '\\ninclude-system-site-packages = false\\n')
sys.exit(int(os.environ.get('INSTALL_TEST_EXIT', '0')))
''')
    uv.chmod(0o700)
    env = dict(PATH=os.environ.get('PATH', os.defpath), LC_ALL='C.UTF-8', TMPDIR=str(tmp_path),
               HOME=str(home), XDG_CONFIG_HOME='relative', XDG_DATA_HOME='',
               XDG_STATE_HOME='', XDG_RUNTIME_DIR=str(tmp_path / 'nonexistent runtime'),
               INSTALL_TEST_LOG=str(tmp_path / 'uv.log'), UV_CACHE_DIR=str(tmp_path / 'offline cache'), UV_OFFLINE='1')

    app = home / '.local/share/lmdash-app'
    cli = home / '.local/bin/lmdash'

    def run(*args):
        return subprocess.run([PYTHON, str(bundle / 'install.py'), *args], text=True,
                              capture_output=True, env=env, cwd=tmp_path, timeout=15)

    return run, bundle, app, cli, uv, env


def test_install_creates_only_the_app_and_cli(release):
    run, bundle, app, cli, uv, env = release
    env.update(UV_PROJECT_ENVIRONMENT=str(bundle / 'wrong-venv'), UV_CONFIG_FILE=str(bundle / 'uv.toml'),
               UV_ACTIVE='1', VIRTUAL_ENV=str(bundle / 'wrong-venv'), PYTHONPATH=str(bundle))
    result = run('install', '--uv', str(uv), '--python', PYTHON)
    assert result.returncode == 0, result.stderr
    log = Path(env['INSTALL_TEST_LOG'])
    args, cwd, uv_env = json.loads(log.read_text())
    assert args == ['sync', '--locked', '--no-dev', '--no-python-downloads', '--python', PYTHON]
    assert cwd == str(app) and uv_env['UV_PROJECT_ENVIRONMENT'] == str(app / '.venv')
    assert uv_env['UV_OFFLINE'] == '1' and uv_env['UV_CACHE_DIR'] == env['UV_CACHE_DIR']
    assert not {'UV_CONFIG_FILE', 'UV_ACTIVE', 'VIRTUAL_ENV', 'PYTHONPATH'} & uv_env.keys()
    assert (app / 'web/dist/index.html').read_bytes() == (bundle / 'web/dist/index.html').read_bytes()
    assert not (app.parent / 'lmdash').exists()
    assert not (app.parent / 'applications').exists()
    assert not (Path(env['HOME']) / '.config').exists()
    assert not (Path(env['HOME']) / '.local/state').exists()
    invoked = subprocess.run([str(cli), 'doctor', '--json'], env=env, cwd=bundle.parent,
                             capture_output=True, text=True)
    assert invoked.returncode == 0, invoked.stderr
    assert invoked.stdout == "['doctor', '--json']\n"


@pytest.mark.parametrize('condition', ['hash', 'extra', 'symlink', 'parent-path', 'deep-profile', 'cache'])
def test_install_rejects_unsafe_bundle_and_profiles_before_uv(release, condition):
    run, bundle, app, cli, uv, env = release
    index = bundle / 'web/dist/index.html'
    if condition == 'hash':
        index.write_text('modified asset')
    elif condition == 'extra':
        (bundle / 'unlisted').write_text('foreign')
    elif condition == 'symlink':
        target = bundle.parent / 'source'
        index.rename(target)
        index.symlink_to(target)
    elif condition == 'parent-path':
        meta_path = bundle / 'release.json'
        meta = json.loads(meta_path.read_text())
        meta['files']['../escape'] = 'a' * 64
        meta_path.write_text(json.dumps(meta))
    elif condition == 'deep-profile':
        config = Path(env['HOME']) / '.config/lmdash/config.toml'
        config.parent.mkdir(parents=True)
        config.symlink_to(index)
    else:
        env['UV_CACHE_DIR'] = str(bundle / 'cache')
    result = run('install', '--uv', str(uv))
    assert result.returncode != 0, result.stdout
    assert not Path(env['INSTALL_TEST_LOG']).exists()
    assert not app.exists() and not cli.exists()


@pytest.mark.parametrize('target', ['app', 'cli', 'app-parent', 'cli-parent'])
def test_install_does_not_follow_existing_destination_symlinks(release, target):
    run, bundle, app, cli, uv, _ = release
    foreign = bundle.parent / 'foreign'
    foreign.mkdir()
    path = {'app': app, 'cli': cli, 'app-parent': app.parent, 'cli-parent': cli.parent}[target]
    path.parent.mkdir(exist_ok=True, parents=True)
    path.symlink_to(foreign, target_is_directory=True)
    assert run('install', '--uv', str(uv)).returncode != 0
    assert path.is_symlink() and not list(foreign.iterdir())


def test_reinstall_is_noop_and_refuses_different_manifest(release):
    run, bundle, app, cli, uv, env = release
    assert run('install', '--uv', str(uv)).returncode == 0
    config = Path(env['HOME']) / '.config/lmdash/config.toml'
    config.parent.mkdir(parents=True)
    config.write_text('keep me\n')
    env['INSTALL_TEST_EXIT'] = '13'
    same = run('install', '--uv', str(uv))
    assert same.returncode == 0, same.stderr
    assert len(Path(env['INSTALL_TEST_LOG']).read_text().splitlines()) == 1
    release_manifest = bundle / 'release.json'
    meta = json.loads(release_manifest.read_text())
    meta['source_revision'] = 'b' * 40
    release_manifest.write_text(json.dumps(meta))
    different = run('install', '--uv', str(uv))
    assert different.returncode != 0 and 'uninstall' in different.stderr
    assert cli.is_file() and (app / 'web/dist/index.html').is_file()
    assert config.read_text() == 'keep me\n'


def test_uv_failure_never_publishes_app_or_cli(release):
    run, _, app, cli, uv, env = release
    env['INSTALL_TEST_EXIT'] = '13'
    result = run('install', '--uv', str(uv))
    assert result.returncode != 0
    assert not app.exists() and not cli.exists()


def test_uv_success_without_working_venv_does_not_publish(release):
    run, _, app, cli, uv, env = release
    env['INSTALL_TEST_BROKEN_VENV'] = '1'
    result = run('install', '--uv', str(uv))
    assert result.returncode != 0 and 'Python 3.12 environment' in result.stderr
    assert not app.exists() and not cli.exists()


def test_uninstall_keeps_profile_and_unrelated_files(release):
    run, _, app, cli, uv, env = release
    assert run('install', '--uv', str(uv)).returncode == 0
    home = Path(env['HOME'])
    preserve = (home / '.config/lmdash/config.toml', home / '.local/state/lmdash/run.json',
                app.parent / 'lmdash/library.sqlite3', cli.with_name('unrelated'),
                app.parent / 'applications/another.desktop')
    for path in preserve:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'preserve bytes')
    result = run('uninstall')
    assert result.returncode == 0, result.stderr
    assert not app.exists() and not cli.exists()
    assert all(path.read_bytes() == b'preserve bytes' for path in preserve)


@pytest.mark.parametrize('target', ['app', 'cli', 'venv', 'extra'])
def test_uninstall_refuses_modified_installation(release, target):
    run, _, app, cli, uv, _ = release
    assert run('install', '--uv', str(uv)).returncode == 0
    path = {'app': app / 'web/dist/index.html', 'cli': cli, 'venv': app / '.venv/bin/python',
            'extra': app / 'unrelated'}[target]
    if path.is_symlink():
        path.unlink()
        path.symlink_to('/bin/false')
    else:
        path.write_text('changed')
        if target == 'extra':
            path.chmod(0o600)
    result = run('uninstall')
    assert result.returncode != 0 and 'modified' in result.stderr
    assert app.is_dir() and cli.is_file()


def test_uninstall_refuses_active_foreground_command(release):
    run, bundle, app, cli, uv, env = release
    assert run('install', '--uv', str(uv)).returncode == 0
    env['INSTALL_TEST_WAIT'] = '1'
    with subprocess.Popen([str(cli), 'serve'], env=env, cwd=bundle.parent,
                          stdout=subprocess.PIPE, text=True) as process:
        try:
            assert process.stdout is not None and process.stdout.readline() == 'fixture ready\n'
            result = run('uninstall')
            assert result.returncode != 0 and 'active' in result.stderr
            assert process.poll() is None and app.is_dir() and cli.is_file()
        finally:
            process.terminate()
            process.wait(timeout=5)
    result = run('uninstall')
    assert result.returncode == 0, result.stderr


@pytest.fixture
def manager(release):
    run, bundle, app, cli, uv, env = release
    # Unix sockaddr paths are capped at 107 bytes on Linux.
    with TemporaryDirectory(prefix='lm-') as tmp, socket.socket(socket.AF_UNIX) as sock:
        runtime = Path(tmp)
        env['XDG_RUNTIME_DIR'] = str(runtime)
        env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=/do/not/contact/this'
        home = Path(env['HOME'])
        config = home / 'custom config'
        state = home / 'custom state'
        env.update(XDG_CONFIG_HOME=str(config), XDG_STATE_HOME=str(state))
        unit = config / 'systemd/user/lmdash.service'
        entry = app.parent / 'applications/lmdash.desktop'
        marker = runtime / 'systemd/private'
        marker.parent.mkdir(parents=True)
        fake = runtime / 'systemctl'
        fake.write_text(f'''#!{PYTHON}
import os, pathlib, shlex, sys, urllib.parse
root = pathlib.Path(os.environ['XDG_RUNTIME_DIR'])
assert os.environ['DBUS_SESSION_BUS_ADDRESS'] == 'unix:path=' + urllib.parse.quote_from_bytes(os.fsencode(root / 'systemd/private'))
assert 'SYSTEMD_BUS_ADDRESS' not in os.environ
unit = pathlib.Path({str(unit)!r})
cmd = sys.argv[4]
with (root / 'calls').open('a') as f:
    print(cmd, file=f)
if cmd == 'daemon-reload':
    (root / 'registered').write_text(str(unit.exists()))
elif cmd == 'show':
    mode = (root / 'mode').read_text() if (root / 'mode').exists() else ''
    registered = (root / 'registered').exists() and (root / 'registered').read_text() == 'True'
    status = dict(Id='lmdash.service', LoadState='not-found', ActiveState='inactive', SubState='dead',
                  MainPID=0, ControlPID=0, Job=0, FragmentPath='', WorkingDirectory='', DropInPaths='',
                  NeedDaemonReload='no', RootDirectory='', RootImage='', UnitFileState='', Names='lmdash.service')
    if registered:
        fields = dict(line.split('=', 1) for line in unit.read_text().splitlines() if '=' in line)
        argv = shlex.split(fields['ExecStart'])
        status.update(LoadState='loaded', FragmentPath=unit, WorkingDirectory=fields['WorkingDirectory'],
                      UnitFileState='static',
                      ExecStart='{{ path=' + argv[0] + ' ; argv[]=' + ' '.join(argv) + ' ; ignore_errors=no ; pid=0 ; }}')
    if mode == 'foreign':
        status.update(LoadState='loaded', FragmentPath='/different/unit')
    if mode == 'active':
        status.update(ActiveState='active', SubState='running', MainPID=4)
    if mode == 'drop-in':
        status.update(DropInPaths='/different/drop-in.conf')
    for k, v in status.items():
        print(f'{{k}}={{v}}')
else:
    sys.exit(99)
''')
        fake.chmod(0o700)

        def managed_run(*args, from_menu=False):
            # Exercise the public CLI, replacing only the executable used for IPC.
            code = ('from runpy import run_path; import sys; '
                    'main=run_path(sys.argv[1])["main"]; main.__globals__["SYSTEMCTL"]=sys.argv[2]; main(sys.argv[3:])')
            script, call_env = bundle / 'install.py', env
            if from_menu:
                script = app / 'install.py'
                call_env = {key: value for key, value in env.items() if key not in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME')}
                call_env['INSTALL_TEST_SCOPE_LOG'] = str(runtime / 'menu-scope.json')
            return subprocess.run([PYTHON, '-B', '-c', code, str(script), str(fake), *args],
                                  env=call_env, cwd=bundle.parent, text=True, capture_output=True, timeout=15)

        sock.bind(str(marker))
        assert run('install', '--uv', str(uv)).returncode == 0
        yield managed_run, runtime, unit, entry, app, cli


def test_desktop_is_opt_in_and_uninstalled_only_when_verified_inactive(manager):
    run, runtime, unit, entry, app, cli = manager
    assert not unit.exists() and not entry.exists() and not (runtime / 'calls').exists()
    result = run('desktop')
    assert result.returncode == 0, result.stderr
    assert all(path.is_file() for path in (unit, entry))
    assert f'Environment="XDG_CONFIG_HOME={unit.parents[2]}"' in unit.read_text()
    assert not (unit.parents[2] / 'lmdash').exists()
    assert b'# Generated by LMDash installer\n' not in unit.read_bytes() + entry.read_bytes()
    before = (unit.read_bytes(), entry.read_bytes())
    assert run('desktop').returncode == 0
    assert (unit.read_bytes(), entry.read_bytes()) == before
    result = run('uninstall')
    assert result.returncode == 0, result.stderr
    assert not any(path.exists() for path in (unit, entry, app, cli))
    calls = (runtime / 'calls').read_text().splitlines()
    assert calls.count('daemon-reload') == 2 and set(calls) == {'show', 'daemon-reload'}


@pytest.mark.parametrize('condition', ['foreign', 'active', 'drop-in', 'modified'])
def test_uninstall_leaves_conflicting_or_active_desktop_intact(manager, condition):
    run, runtime, unit, entry, app, cli = manager
    result = run('desktop')
    assert result.returncode == 0, result.stderr
    if condition == 'modified':
        entry.write_bytes(entry.read_bytes() + b'# local modification\n')
    else:
        (runtime / 'mode').write_text(condition)
    result = run('uninstall')
    assert result.returncode != 0
    assert all(path.exists() for path in (unit, entry, app, cli))
    calls = (runtime / 'calls').read_text().splitlines()
    assert calls.count('daemon-reload') == 1 and set(calls) == {'show', 'daemon-reload'}


def test_desktop_refuses_to_shadow_foreign_unit(manager):
    run, runtime, unit, entry, _, _ = manager
    (runtime / 'mode').write_text('foreign')
    assert run('desktop').returncode != 0
    assert not unit.exists() and not entry.exists()
    assert (runtime / 'calls').read_text().splitlines() == ['show']


def test_app_only_uninstall_preserves_other_installations_without_manager_contact(manager):
    run, runtime, unit, entry, app, cli = manager
    unit.parent.mkdir(parents=True)
    entry.parent.mkdir()
    foreign = {unit: b'[Service]\nExecStart=/opt/contributor/venv/bin/python -m lmdash serve\n',
               entry: b'[Desktop Entry]\nExec="' + os.fsencode(cli) + b'-other" open\n'}
    for path, content in foreign.items():
        path.write_bytes(content)
    (runtime / 'mode').write_text('foreign')
    result = run('uninstall')
    assert result.returncode == 0, result.stderr
    assert not (runtime / 'calls').exists()
    assert not app.exists() and not cli.exists()
    assert all(path.read_bytes() == content for path, content in foreign.items())


def test_missing_desktop_receipt_refuses_to_delete_app_referenced_by_unit(manager):
    run, runtime, unit, entry, app, cli = manager
    assert run('desktop').returncode == 0
    (app / '.lmdash-desktop.json').unlink()
    previous = (runtime / 'calls').read_bytes()
    result = run('uninstall')
    assert result.returncode != 0
    assert all(path.exists() for path in (unit, entry, app, cli))
    assert (runtime / 'calls').read_bytes() == previous


def test_failed_desktop_open_uses_the_recorded_scope_from_a_gui_environment(manager):
    run, runtime, unit, _, app, cli = manager
    assert run('desktop').returncode == 0
    result = run('_run', 'open', '--no-browser', from_menu=True)
    assert result.returncode != 0 and 'not a supported loopback address' in result.stderr, result.stderr
    # The fixture deliberately reports no URL; inspect the subprocess environment
    # so no actual Start is needed to establish which profile the menu targets.
    assert json.loads((runtime / 'menu-scope.json').read_text()) == {
        'HOME': str(cli.parents[2]), 'XDG_CONFIG_HOME': str(unit.parents[2]),
        'XDG_DATA_HOME': str(app.parent), 'XDG_STATE_HOME': str(cli.parents[2] / 'custom state'),
    }


def test_cli_open_requires_a_verified_release_desktop_registration(release):
    run, bundle, _, cli, uv, env = release
    assert run('install', '--uv', str(uv)).returncode == 0
    result = subprocess.run([str(cli), 'open', '--no-browser'], env=env, cwd=bundle.parent,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and 'desktop' in result.stderr


def test_absent_manager_never_falls_back_to_session_bus(release):
    run, _, app, cli, uv, env = release
    assert run('install', '--uv', str(uv)).returncode == 0
    with TemporaryDirectory(prefix='lm-bus-') as tmp, socket.socket(socket.AF_UNIX) as bus:
        path = Path(tmp) / 'ambient'
        bus.bind(str(path))
        bus.listen()
        env['DBUS_SESSION_BUS_ADDRESS'] = f'unix:path={path}'
        result = run('desktop')
        assert result.returncode != 0 and 'No verified systemd' in result.stderr
        assert not (app.parent / 'applications').exists()
        assert cli.exists()
        assert run('uninstall').returncode == 0
        bus.setblocking(False)
        with pytest.raises(BlockingIOError):
            bus.accept()
