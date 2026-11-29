import os
import shlex
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def desktop_profile(tmp_path):
    commands = tmp_path / 'systemctl.log'
    properties = tmp_path / 'unit.properties'
    fake = tmp_path / 'bin/systemctl'
    fake.parent.mkdir()
    fake.write_text(f'''#!/bin/sh
printf '%s\\n' "$*" >> {shlex.quote(str(commands))}
case "$2:$3" in
    show:--property=Version) test "${{LMDASH_TEST_MANAGER:-yes}}" = yes && printf '255\\n' ;;
    show:*)
        if test -f {shlex.quote(str(commands.with_suffix('.reloaded')))}; then
            exec /bin/cat {shlex.quote(str(properties.with_suffix('.reloaded')))}
        fi
        exec /bin/cat {shlex.quote(str(properties))} ;;
    daemon-reload:*) : > {shlex.quote(str(commands.with_suffix('.reloaded')))} ;;
    start:lmdash.service) test "${{LMDASH_TEST_START:-no}}" = yes ;;
    *) exit 99 ;;
esac
''')
    fake.chmod(0o700)
    env = {
        **os.environ, 'HOME': str(tmp_path), 'PATH': str(fake.parent),
        'XDG_CONFIG_HOME': str(tmp_path / 'config'), 'XDG_DATA_HOME': str(tmp_path / 'data'),
        'XDG_STATE_HOME': str(tmp_path / 'state'),
    }
    return env, commands, properties


def unit_properties(**overrides):
    python = ROOT / '.venv/bin/python'
    values = dict(Id='lmdash.service', LoadState='loaded', FragmentPath='',
                  WorkingDirectory=str(ROOT), DropInPaths='', NeedDaemonReload='no',
                  RootDirectory='', RootImage='', ExecStart=(
                      f'{{ path={python} ; argv[]={python} -m lmdash serve ; ignore_errors=no ; '
                      'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }'
                  ))
    values.update(overrides)
    if values['LoadState'] == 'not-found':
        values.pop('ExecStart')  # systemctl omits this empty array even with --all.
    return ''.join(f'{key}={value}\n' for key, value in values.items())


def test_installer_refuses_to_shadow_effective_fragment(tmp_path, desktop_profile):
    env, commands, properties = desktop_profile
    foreign = tmp_path / 'runtime/systemd/user/lmdash.service'
    foreign.parent.mkdir(parents=True)
    foreign.write_text('foreign effective service')
    # Even the same WorkingDirectory is insufficient: a different fragment wins.
    properties.write_text(unit_properties(FragmentPath=foreign))
    attempt = subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py')],
                             env=env, capture_output=True, text=True)
    assert attempt.returncode != 0 and 'effective' in attempt.stderr
    assert not (tmp_path / 'config').exists()
    assert not (tmp_path / 'data').exists()
    assert 'daemon-reload' not in commands.read_text()
    assert foreign.read_text() == 'foreign effective service'


def test_open_refuses_foreign_effective_checkout_before_start(tmp_path, desktop_profile):
    env, commands, properties = desktop_profile
    properties.write_text(unit_properties(WorkingDirectory=tmp_path / 'foreign'))
    proc = subprocess.run([sys.executable, '-m', 'lmdash', 'open', '--no-browser'],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode != 0 and 'effective WorkingDirectory' in proc.stderr
    assert 'start ' not in commands.read_text()


def test_open_refuses_foreign_effective_execstart(tmp_path, desktop_profile):
    env, commands, properties = desktop_profile
    unit = tmp_path / 'config/systemd/user/lmdash.service'
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory='', ExecStart=''))
    subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py'), '--write-only'],
                   env=env, capture_output=True, check=True)
    # Ownership must follow effective execution, not just the fragment's text.
    foreign = tmp_path / 'foreign/.venv/bin/python'
    properties.write_text(unit_properties(FragmentPath=unit, ExecStart=(
        f'{{ path={foreign} ; argv[]={foreign} -m lmdash serve ; ignore_errors=no ; '
        'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }'
    )))
    proc = subprocess.run([sys.executable, '-m', 'lmdash', 'open', '--no-browser'],
                          cwd=ROOT, env=env, capture_output=True, text=True)
    assert proc.returncode != 0 and 'effective ExecStart' in proc.stderr
    assert 'start lmdash.service' not in commands.read_text()


@pytest.mark.parametrize(('override', 'message'), [
    ({'DropInPaths': '/runtime/systemd/user/lmdash.service.d/local.conf'}, 'drop-in overrides'),
    ({'NeedDaemonReload': 'yes'}, 'pending changes'),
])
def test_desktop_refuses_ambiguous_effective_unit(tmp_path, desktop_profile, override, message):
    env, commands, properties = desktop_profile
    unit = tmp_path / 'config/systemd/user/lmdash.service'
    install = [sys.executable, str(ROOT / 'packaging/install_user.py')]
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory=''))
    subprocess.run([*install, '--write-only'], env=env, capture_output=True, check=True)
    before = unit.read_bytes()
    properties.write_text(unit_properties(FragmentPath=unit, **override))

    for invocation in (install, [sys.executable, '-m', 'lmdash', 'open', '--no-browser']):
        proc = subprocess.run(invocation, cwd=ROOT, env=env, capture_output=True, text=True)
        assert proc.returncode != 0 and message in proc.stderr
    assert unit.read_bytes() == before
    assert not any(verb in commands.read_text() for verb in ('start lmdash.service', 'daemon-reload'))


def test_reinstall_preserves_custom_unit_and_shortcut(tmp_path, desktop_profile):
    env, commands, properties = desktop_profile
    install = [sys.executable, str(ROOT / 'packaging/install_user.py')]
    unit = tmp_path / 'config/systemd/user/lmdash.service'
    entry = tmp_path / 'data/applications/lmdash.desktop'
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory=''))
    subprocess.run([*install, '--write-only'], env=env, capture_output=True, check=True)
    unit.write_text(unit.read_text() + 'Environment="XDG_STATE_HOME=/private/state"\n')
    entry.write_text(entry.read_text() + 'Name[de]=Meine LMDash-Instanz\n')
    properties.write_text(unit_properties(FragmentPath=unit))
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in (unit, entry)]

    subprocess.run(install, env=env, capture_output=True, check=True)
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in (unit, entry)] == before
    assert 'daemon-reload' not in commands.read_text()


def test_install_does_not_report_registration_without_effective_readback(desktop_profile):
    env, commands, properties = desktop_profile
    absent = unit_properties(LoadState='not-found', WorkingDirectory='')
    properties.write_text(absent)
    properties.with_suffix('.reloaded').write_text(absent)
    proc = subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py')],
                          env=env, capture_output=True, text=True)
    assert proc.returncode != 0 and 'not resolved' in proc.stderr
    assert 'registered' not in proc.stdout
    assert commands.read_text().splitlines()[-2] == '--user daemon-reload'


def test_open_starts_verified_same_checkout_unit_on_spare_port(tmp_path, desktop_profile):
    env, commands, properties = desktop_profile
    unit = tmp_path / 'config/systemd/user/lmdash.service'
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory=''))
    subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py'), '--write-only'],
                   env=env, capture_output=True, check=True)
    properties.write_text(unit_properties(FragmentPath=unit))
    requests = []

    class Health(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"app":"lmdash","status":"ok"}')

        def log_message(self, format, *args):
            pass

    with HTTPServer(('127.0.0.1', 0), Health) as server:
        config = tmp_path / 'config/lmdash/config.toml'
        config.write_text(f'version = 1\nport = {server.server_port}\n')
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            proc = subprocess.run([sys.executable, '-m', 'lmdash', 'open', '--no-browser'], cwd=ROOT,
                                  env=env | {'LMDASH_TEST_START': 'yes'}, capture_output=True, text=True,
                                  timeout=5)
        finally:
            server.shutdown()
            worker.join()
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f'http://127.0.0.1:{server.server_port}'
    assert requests == ['/api/health']
    calls = commands.read_text().splitlines()
    assert calls[-1] == '--user start lmdash.service'
    assert calls[-2].startswith('--user show --all ') and calls[-2].endswith(' lmdash.service')


def test_desktop_install_scoped_and_idempotent(tmp_path, desktop_profile):
    env, _, properties = desktop_profile
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory=''))
    cmd = [sys.executable, str(ROOT / "packaging/install_user.py"), "--write-only"]
    service = tmp_path / "config/systemd/user/lmdash.service"
    entry = tmp_path / "data/applications/lmdash.desktop"
    subprocess.run(cmd, env=env, check=True, capture_output=True)
    properties.write_text(unit_properties(FragmentPath=service))
    fixed = 1_700_000_000_000_000_000
    for path in (service, entry):
        os.utime(path, ns=(fixed, fixed))
    subprocess.run(cmd, env=env, check=True, capture_output=True)
    assert [p.stat().st_mtime_ns for p in (service, entry)] == [fixed, fixed]
    assert "-m lmdash serve" in service.read_text()
    assert "-m lmdash open" in entry.read_text()
    assert str(ROOT) in service.read_text() and str(ROOT) in entry.read_text()
    entry.write_text("unrelated file")
    assert subprocess.run(cmd, env=env, capture_output=True).returncode != 0
    assert entry.read_text() == "unrelated file"


@pytest.mark.parametrize("foreign", ["unit", "desktop"])
def test_install_refuses_existing_live_checkout_replacement(tmp_path, desktop_profile, foreign):
    env, _, properties = desktop_profile
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory=''))
    cmd = [sys.executable, str(ROOT / "packaging/install_user.py"), "--write-only"]
    subprocess.run(cmd, env=env, check=True, capture_output=True)
    unit = tmp_path / "config/systemd/user/lmdash.service"
    desktop = tmp_path / "data/applications/lmdash.desktop"
    target = unit if foreign == "unit" else desktop
    target.write_text(target.read_text().replace(str(ROOT), str(tmp_path / "previous checkout")))
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in (unit, desktop)]

    attempt = subprocess.run(cmd, env=env, capture_output=True, text=True)

    assert attempt.returncode != 0 and "different LMDash checkout" in attempt.stderr
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in (unit, desktop)] == before


@pytest.mark.parametrize('manager', [False, True])
def test_optional_desktop_registration_depends_on_user_manager(tmp_path, desktop_profile, manager):
    env, commands, properties = desktop_profile
    env['LMDASH_TEST_MANAGER'] = 'yes' if manager else 'no'
    unit = tmp_path / 'config/systemd/user/lmdash.service'
    properties.write_text(unit_properties(LoadState='not-found', WorkingDirectory=''))
    properties.with_suffix('.reloaded').write_text(unit_properties(FragmentPath=unit))
    proc = subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py')],
                          env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert unit.exists() is manager
    assert (tmp_path / 'data/applications/lmdash.desktop').exists() is manager
    calls = commands.read_text().splitlines()
    assert calls[0] == '--user show --property=Version --value'
    if manager:
        assert calls[1] == calls[3] and calls[1].endswith(' lmdash.service')
        assert calls[2] == '--user daemon-reload' and len(calls) == 4
    else:
        assert len(calls) == 1
        assert 'serve' in proc.stdout


def test_write_only_cannot_bypass_unavailable_manager(tmp_path, desktop_profile):
    env, commands, _ = desktop_profile
    proc = subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py'), '--write-only'],
                          env=env | {'LMDASH_TEST_MANAGER': 'no'}, capture_output=True, text=True)
    assert proc.returncode == 0 and 'skipped' in proc.stdout
    assert not (tmp_path / 'config').exists() and not (tmp_path / 'data').exists()
    assert commands.read_text().splitlines() == ['--user show --property=Version --value']


def test_open_without_user_manager_suggests_foreground_mode(desktop_profile):
    env, commands, _ = desktop_profile
    proc = subprocess.run([sys.executable, '-m', 'lmdash', 'open', '--no-browser'], cwd=ROOT,
                          env=env | {'LMDASH_TEST_MANAGER': 'no'}, capture_output=True, text=True)
    assert proc.returncode != 0 and 'python -m lmdash serve' in proc.stderr
    assert commands.read_text().splitlines() == ['--user show --property=Version --value']


def test_cli_url_respects_local_config(tmp_path):
    cfg = tmp_path / "lmdash/config.toml"
    cfg.parent.mkdir()
    cfg.write_text("port=8597\n")
    proc = subprocess.run(
        [sys.executable, "-m", "lmdash", "url"],
        cwd=ROOT,
        env={**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path),
             "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_STATE_HOME": str(tmp_path / "state")},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "http://127.0.0.1:8597"
