"""Slice D source rehearsal: generated profile only, no installer or shipped assets."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from lmdash.__main__ import assemble
from lmdash.api import create_app
from lmdash.library import Library
from lmdash.settings import Settings
from test_engine import fake_build
from test_library import gguf
from test_onboarding import ROOT, listener, local_json, private_profile, spare_port


@pytest.fixture
def profile(tmp_path):
    inherited = private_profile(tmp_path)
    # Do not pass proxies, user-manager fallbacks, Python overrides or other ambient settings.
    env = {k: inherited[k] for k in ('HOME', 'PATH', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME',
                                    'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR',
                                    'DBUS_SESSION_BUS_ADDRESS')}
    config = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
    config.parent.parent.mkdir(mode=0o700)
    config.parent.mkdir(mode=0o700)
    return env, config


def invoke(env, *args):
    return subprocess.run([sys.executable, '-B', *map(str, args)], cwd=ROOT, env=env,
                          text=True, capture_output=True, timeout=15)


def setup(env, *args, code=0):
    result = invoke(env, '-m', 'lmdash', 'setup', *args, '--json')
    assert result.returncode == code, result.stdout + result.stderr
    return json.loads(result.stdout)


def assert_uncontacted(sock):
    sock.setblocking(False)
    try:
        connection, _ = sock.accept()
    except BlockingIOError:
        return
    connection.close()
    raise AssertionError('The fixture listener received an unexpected connection')


def file_state(path):
    info = path.stat()
    return (info.st_mode, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, path.read_bytes())


def tree_state(root, *, except_files=()):
    return {p.relative_to(root): (p.stat().st_mode if p.is_dir() else file_state(p))
            for p in root.rglob('*') if p not in except_files}


def readonly(db):
    return closing(sqlite3.connect(f'{db.as_uri()}?mode=ro&immutable=1', uri=True))


def old_rows(db):
    return (db.execute('SELECT id, data FROM models ORDER BY id').fetchall(),
            db.execute('SELECT id, model_id, name, options FROM presets ORDER BY id').fetchall())


def online_restore(tmp_path, backup, target, model, presets):
    """Stage a pre-customized schema while committed rows are still WAL-only."""
    source = tmp_path / 'old.sqlite3'
    with closing(sqlite3.connect(source)) as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
        db.executescript('''
            CREATE TABLE models(id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE presets(id TEXT PRIMARY KEY, model_id TEXT NOT NULL REFERENCES models(id),
                name TEXT NOT NULL COLLATE NOCASE, options TEXT NOT NULL, UNIQUE(model_id, name));
        ''')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchall()
        with db:
            db.execute('INSERT INTO models VALUES (?, ?)', (model['id'], json.dumps(model)))
            db.executemany('INSERT INTO presets VALUES (?, ?, ?, ?)', [
                (p['id'], p['model_id'], p['name'], json.dumps(p['options'])) for p in presets
            ])
        # The immutable view ignores the WAL: copying the main file would lose both rows.
        with readonly(source) as main_only:
            assert old_rows(main_only) == ([], [])
        expected = old_rows(db)
        backup.parent.mkdir(parents=True, mode=0o700)
        backup.touch(mode=0o600)
        with closing(sqlite3.connect(backup)) as dest:
            db.backup(dest)

    target.parent.mkdir(parents=True, mode=0o700)
    target.touch(mode=0o600)
    with readonly(backup) as saved, closing(sqlite3.connect(target)) as dest:
        assert saved.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert old_rows(saved) == expected
        saved.backup(dest)
    with readonly(target) as restored:
        assert old_rows(restored) == expected
        assert not any(column[1] == 'customized' for column in restored.execute('PRAGMA table_info(presets)'))
    return expected


def test_sanitized_legacy_catalog_migrates_from_online_backup(tmp_path, profile, monkeypatch):
    env, config = profile
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    # Nothing on the ambient PATH is eligible to run; only the stub needs Python.
    bin_dir = Path(env['PATH'])
    bin_dir.mkdir()
    (bin_dir / 'python3').symlink_to(sys.executable)
    binary = fake_build(bin_dir / 'llama-server')
    root = tmp_path / 'Custom GGUF directory'
    checkpoint = gguf(root / 'Fixture model.gguf')
    gguf(Path(env['HOME']) / 'LLM' / 'Default-root decoy.gguf')
    with listener() as (_, inference), listener() as (_, dashboard):
        pass  # Only reserve distinct nondefault ports for settings/preview; never start a model.
    assert inference != 8080 and dashboard != 7878
    config.write_text(f'# unversioned fixture\nmodel_root = {json.dumps(str(root))}\n'
                      f'llama_binary = {json.dumps(str(binary))}\nport = {dashboard}\n'
                      f'inference_port = {inference}\n[retained]\nlabel = "fixture keep"\n')
    config.chmod(0o640)  # Boot must not broadly chmod existing files/directories.
    unrelated = config.parent.parent / 'unrelated.toml'
    unrelated.write_text('enabled = false\n')
    unrelated.chmod(0o644)

    # Index the generated GGUF once to obtain real file signatures, then stage a historical schema.
    scratch_library = Library(tmp_path / 'index.sqlite3', root)
    model = {**scratch_library.add(str(checkpoint)), 'name': 'Legacy fixture display name'}
    [seed] = scratch_library.presets(model['id'])
    pinned = {**seed, 'id': 'old-automatic', 'options': {**seed['options'], 'port': inference,
                                                        'context': 3072, 'alias': 'old-automatic'}}
    custom = {**seed, 'id': 'old-user-preset', 'name': 'User saved fixture',
              'options': {**seed['options'], 'port': inference, 'context': 4096, 'alias': 'old-user'}}
    db = Path(env['XDG_DATA_HOME']) / 'lmdash/library.sqlite3'
    backup = Path(env['XDG_STATE_HOME']) / 'lmdash/migration-backups/old.sqlite3'
    expected = online_restore(tmp_path, backup, db, model, [pinned, custom])
    db.chmod(0o640)
    catalog_inode = db.stat().st_ino
    # An uncatalogued GGUF makes an accidental boot scan observable.
    decoy = gguf(root / 'Unindexed decoy.gguf')
    before = tree_state(tmp_path, except_files=(db,))

    url = f'http://127.0.0.1:{dashboard}'
    location = invoke(env, '-m', 'lmdash', 'url')
    assert location.returncode == 0 and location.stdout.strip() == url, location.stderr
    settings = Settings.load()
    assert settings.legacy and (settings.port, settings.inference_port, settings.root) == (dashboard, inference, root)
    backend = assemble(settings)
    app = create_app(backend=backend, port=settings.port, setup=backend.setup)
    with TestClient(app, base_url=url, headers={'X-LMDash-Request': '1'}) as api:
        assert api.get('/api/health').json() == {'app': 'lmdash', 'status': 'ok'}
        status = api.get('/api/setup/status').json()
        assert status['legacy'] and status['supervisor']['reason'] == 'user_manager_unavailable'
        catalog = api.get('/api/library').json()
        assert catalog['root'] == str(root) and catalog['models'] == [model]
        presets_url = f'/api/presets/{model["id"]}'
        assert api.get(presets_url).json()['presets'] == [pinned, custom]
        preview = api.post('/api/preview', json={'model_id': model['id'], 'options': pinned['options']})
        assert preview.is_success, preview.text
        launched = preview.json()
        assert launched['port'] == inference
        argv = launched['argv']
        assert argv[0] == str(binary)
        for flag, value in [('-m', str(checkpoint)), ('-c', '3072'), ('--alias', 'old-automatic'),
                            ('--host', '127.0.0.1'), ('--port', str(inference))]:
            assert argv[argv.index(flag) + 1] == value
        no_port = {k: v for k, v in pinned['options'].items() if k != 'port'}
        assert api.post('/api/preview', json={'model_id': model['id'], 'options': no_port}).json() == launched

        with readonly(db) as migrated:
            assert migrated.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert migrated.execute('PRAGMA foreign_key_check').fetchall() == []
            assert old_rows(migrated) == expected
            assert migrated.execute('SELECT customized FROM presets ORDER BY id').fetchall() == [(0,), (0,)]
        db_info = db.stat()
        assert (db_info.st_ino, stat.S_IMODE(db_info.st_mode)) == (catalog_inode, 0o640)
        assert tree_state(tmp_path, except_files=(db,)) == before

        # Subsequent explicit scan is allowed; existing auto-seeds must still be pinned.
        decoy.unlink()
        response = api.post('/api/library/scan', json={})
        assert response.is_success and response.json()['result'] == {'scanned': 1, 'errors': []}
        assert api.get('/api/library').json()['models'] == [model]
        assert api.get(presets_url).json()['presets'] == [pinned, custom]
        assert api.post('/api/preview', json={'model_id': model['id'], 'options': pinned['options']}).json() == launched
        assert tree_state(tmp_path, except_files=(db,)) == {k: v for k, v in before.items()
                                                           if k != decoy.relative_to(tmp_path)}


KILL_AFTER_PUBLICATION = '''
import os
import signal
from lmdash.__main__ import main

replace = os.replace
def publish_then_kill(src, dst, **kwargs):
    replace(src, dst, **kwargs)
    if dst == 'config.toml' and kwargs.get('dst_dir_fd') is not None:
        os.kill(os.getpid(), signal.SIGKILL)
os.replace = publish_then_kill
main()
'''


def test_interrupted_apply_resumes_without_publishing_unapproved_changes(tmp_path, profile):
    env, config = profile
    root = tmp_path / 'Keep these GGUF files'
    alternative = tmp_path / 'Declined GGUF root'
    root.mkdir()
    alternative.mkdir()
    with listener() as (_, dashboard), listener() as (_, inference):
        pass
    original = (f'# preserve this legacy comment\nport = {dashboard}\ninference_port = {inference}\n'
                f'model_root  = {json.dumps(str(root))} # keep spacing\n'
                '[retained]\nlabel = "keep this table"\n').encode()
    config.write_bytes(original)
    config.chmod(0o600)
    baseline = tree_state(tmp_path)
    with listener() as (endpoint, port):
        approved = setup(env, 'plan', '--observe-llm-port', port)
        assert approved['checks']['change_observe_llm_port']['values'] == {'before': None, 'after': port}
        declined = setup(env, 'plan', '--model-root', alternative)
        assert {k for k in declined['checks'] if k.startswith('change_')} == {'change_model_root'}
        state = Path(env['XDG_STATE_HOME'])
        receipts = state / 'lmdash/setup-plans'
        new_receipts = [receipts / f"{p['plan_id']}.json" for p in (approved, declined)]
        new_paths = [state, receipts.parent, receipts, *new_receipts]
        planned = tree_state(tmp_path)
        assert planned.keys() - baseline.keys() == {p.relative_to(tmp_path) for p in new_paths}
        assert {k: planned[k] for k in baseline} == baseline
        before = tree_state(tmp_path, except_files=(config,))

        # Kill the real CLI process after the atomic rename, before directory fsync / CLI result.
        interrupted = invoke(env, '-c', KILL_AFTER_PUBLICATION, 'setup', 'apply', approved['plan_id'], '--json')
        assert interrupted.returncode == -signal.SIGKILL and interrupted.stdout == '', interrupted
        published_lines = config.read_bytes().splitlines(keepends=True)
        published_lines.remove(f'observe_llm_port = {port}\n'.encode())
        assert b''.join(published_lines) == original
        published = tree_state(tmp_path)
        assert published.keys() - before.keys() == {config.relative_to(tmp_path),
                                                   config.with_name('config.lock').relative_to(tmp_path)}
        assert {k: published[k] for k in before} == before
        assert stat.S_IMODE(config.stat().st_mode) == 0o600

        resumed = setup(env, 'apply', approved['plan_id'])
        assert resumed['checks']['plan']['reason'] == 'already_applied'
        assert tree_state(tmp_path) == published
        # A separately previewed change against the previous profile cannot silently rebase.
        stale = setup(env, 'apply', declined['plan_id'], code=2)
        assert stale['checks']['plan']['reason'] == 'plan_stale'
        assert tree_state(tmp_path) == published
        assert_uncontacted(endpoint)


def test_occupied_default_dashboard_port_is_uncontacted(tmp_path, profile):
    env, _ = profile
    bwrap = shutil.which('bwrap')
    if bwrap is None:
        pytest.skip('Bubblewrap required to listen on the real default only in a private network namespace')
    assert bwrap is not None
    probe = subprocess.run([bwrap, '--unshare-net', '--ro-bind', '/', '/', '--', '/usr/bin/true'],
                           capture_output=True, text=True, timeout=10)
    if probe.returncode:
        pytest.skip(f'Cannot isolate the default dashboard port: {probe.stderr.strip()}')

    # Hide the workstation home, user bus and GPU telemetry; expose just the source and fixture.
    cmd = [bwrap, '--unshare-net', '--die-with-parent', '--ro-bind', '/', '/', '--dev', '/dev',
           '--proc', '/proc', '--tmpfs', '/sys', '--tmpfs', '/run', '--tmpfs', str(Path.home())]
    for runtime in sorted({ROOT, Path(sys.base_prefix), Path(sys.prefix)}):
        if runtime.is_relative_to(Path.home()):
            cmd += ['--ro-bind', str(runtime), str(runtime)]
    # Host-owned ancestors can map to overflow UIDs. Bind the owned fixture at a single component.
    fixture = '/mnt'
    env = {k: v.replace(str(tmp_path), fixture) for k, v in env.items()}
    cmd += ['--bind', str(tmp_path), fixture, '--chdir', str(ROOT), '--', sys.executable,
            '-B', str(Path(__file__).resolve()), fixture, os.readlink('/proc/self/ns/net')]
    result = subprocess.run(cmd, env={**env, 'PYTHONPATH': str(ROOT)}, capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr


def rehearse_dashboard(work, host_net):
    assert os.readlink('/proc/self/ns/net') != host_net, 'Never bind the workstation dashboard port'
    env = dict(os.environ)
    config = Path(env['XDG_CONFIG_HOME']) / 'lmdash/config.toml'
    asset_root = work / 'asset fixture'
    assets = asset_root / 'web/dist'
    assets.mkdir(parents=True)
    (assets / 'index.html').write_text('<title>Release migration fixture</title>')
    launch = ('import sys; from pathlib import Path; from lmdash import __main__ as cli; '
              'cli.ROOT = Path(sys.argv.pop(1)); cli.main()')

    with socket.socket() as foreign:
        foreign.bind(('127.0.0.1', 7878))
        foreign.listen()
        assert Settings.load().port == 7878
        occupied = setup(env, 'preflight', '--dashboard-port', 7878, code=2)
        assert occupied['checks']['dashboard_port'] == {
            'status': 'conflict', 'reason': 'port_in_use', 'action': 'choose_dashboard_port'}
        assert not config.exists()
        dashboard = spare_port()
        original = f'# Unversioned fixture\nport = {dashboard}\n'
        config.write_text(original)
        config.chmod(0o600)
        checks = setup(env, 'preflight', '--dashboard-port', dashboard)['checks']
        assert checks['dashboard_port']['reason'] == 'port_free'
        assert checks['user_manager']['reason'] == 'user_manager_unavailable'

        with (work / 'dashboard.log').open('w+') as log, subprocess.Popen(
            [sys.executable, '-B', '-c', launch, str(asset_root), 'serve'], cwd=ROOT, env=env,
            stdout=log, stderr=subprocess.STDOUT,
        ) as proc:
            try:
                deadline = time.monotonic() + 8
                while proc.poll() is None and time.monotonic() < deadline:
                    try:
                        if local_json(f'http://127.0.0.1:{dashboard}/api/health') == {'app': 'lmdash', 'status': 'ok'}:
                            break
                    except (URLError, TimeoutError):
                        time.sleep(.05)
                else:
                    log.seek(0)
                    raise AssertionError(log.read())
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
        assert config.read_text() == original
        assert_uncontacted(foreign)


if __name__ == '__main__':
    rehearse_dashboard(Path(sys.argv[1]), sys.argv[2])
