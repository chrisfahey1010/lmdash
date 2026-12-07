import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from lmdash.settings import MAX_CONFIG_BYTES, ConfigChanged, ProfilePaths, UnsafeProfile

native = pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows NTFS')


@pytest.mark.parametrize('path', [
    r'C:LMDash\Profile', r'\LMDash\Profile', r'\\server\share\Profile',
    r'\\?\C:\Profile', r'\\.\C:\Profile', 'C:\\', r'C:\.\Profile',
    r'C:\parent\..\Profile', r'C:\parent\\Profile', r'C:\Profile:stream',
    r'C:\Profile.', 'C:\\Profile ', r'C:\NUL.toml', r'C:\COM¹\Profile',
    r'C:\NUL .toml', r'C:\CONOUT$', r'C:\profile?name', 'C:\\bad\x00name',
])
def test_rejects_windows_profile_path_aliases(path):
    from lmdash.windows_profile import validate_profile_path

    with pytest.raises(UnsafeProfile):
        validate_profile_path(path)


@pytest.mark.parametrize('path', [r'c:\Local Data\LMDash – 模型', 'E:/Data/Private Profile'])
def test_accepts_absolute_local_windows_path_spelling(path):
    from lmdash.windows_profile import validate_profile_path

    validate_profile_path(path)


@pytest.mark.skipif(sys.platform == 'win32', reason='checking non-Windows refusal')
def test_native_profile_does_not_fall_back_to_host_filesystem(tmp_path):
    from lmdash.windows_profile import hold_local_file, open_profile

    for open_path in (open_profile, hold_local_file):
        with pytest.raises(UnsafeProfile, match='Windows'):
            with open_path(tmp_path / 'profile'):
                pytest.fail('opened a Windows path on the host filesystem')
    assert not list(tmp_path.iterdir())


@native
def test_profile_defaults_ignore_ambient_override(tmp_path, monkeypatch):
    from lmdash.windows_profile import open_profile

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('LMDASH_WINDOWS_PROFILE', str(tmp_path / 'ignored'))
    with open_profile() as profile:
        assert profile.root == tmp_path / 'LMDash' / 'Profile'
        assert profile.read_config() is None
    assert not (tmp_path / 'ignored').exists()


@native
def test_profile_override_handles_spaces_and_unicode(tmp_path):
    from lmdash.windows_profile import open_profile

    root = tmp_path / 'Profile – 模型'
    with open_profile(root) as profile:
        assert profile.root == root
        assert profile.paths == ProfilePaths(root / 'config.toml', root / 'data', root / 'state')
        assert profile.log_dir == root / 'logs'
        assert all(path.is_dir() for path in (profile.paths.data, profile.paths.state, profile.log_dir))
    with pytest.raises(OSError):
        with open_profile(tmp_path / 'missing' / 'Profile'):
            pytest.fail('override created a missing parent')
    assert not (tmp_path / 'missing').exists()


@native
def test_config_publish_never_clobbers_or_uses_a_stale_snapshot(tmp_path):
    from lmdash.windows_profile import open_profile

    root = tmp_path / 'Profile'
    with open_profile(root) as profile:
        profile.publish_config(b'version = 1\n')
        original = profile.read_config()
        assert original is not None and original.raw == b'version = 1\n'
        with pytest.raises(ConfigChanged):
            profile.publish_config(b'existing')
        with pytest.raises(UnsafeProfile):
            profile.publish_config(b' ' * (MAX_CONFIG_BYTES + 1), expected=original)
        assert profile.read_config() == original
        profile.publish_config(b'version = 2\n', expected=original)
        with pytest.raises(ConfigChanged):
            profile.publish_config(b'stale', expected=original)
        assert profile.paths.config_path.read_bytes() == b'version = 2\n'
    with open_profile(root) as reopened:
        assert reopened.read_config().raw == b'version = 2\n'


@native
def test_open_config_blocks_replacement_without_corrupting_bytes(tmp_path):
    from lmdash.windows_profile import open_profile

    with open_profile(tmp_path / 'Profile') as profile:
        profile.publish_config(b'untouched')
        expected = profile.read_config()
        with profile.paths.config_path.open('rb') as opened:
            with pytest.raises(OSError):
                profile.publish_config(b'cannot replace a held file', expected=expected)
            assert opened.read() == b'untouched'
        assert profile.read_config() == expected
        assert not list(profile.root.glob('.config-*.tmp'))
        profile.publish_config(b'unlocked', expected=expected)


def _system(exe, *args):
    return subprocess.run([Path(os.environ['SystemRoot']) / 'System32' / exe, *args],
                          capture_output=True, check=True, timeout=20)


def _junction(link, target):
    _system('cmd.exe', '/d', '/c', 'mklink', '/J', link, target)


@native
def test_profile_refuses_junction_before_traversal(tmp_path):
    from lmdash.windows_profile import open_profile

    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'junction'
    _junction(link, target)
    try:
        with pytest.raises(UnsafeProfile):
            with open_profile(link / 'Profile'):
                pytest.fail('followed a junction')
        assert not list(target.iterdir())
    finally:
        link.rmdir()


@native
def test_config_refuses_hardlink_alias(tmp_path):
    from lmdash.windows_profile import open_profile

    with open_profile(tmp_path / 'Profile') as profile:
        profile.publish_config(b'untouched')
        expected = profile.read_config()
        alias = tmp_path / 'alias.toml'
        os.link(profile.paths.config_path, alias)
        with pytest.raises(UnsafeProfile):
            profile.read_config()
        with pytest.raises(UnsafeProfile):
            profile.publish_config(b'no overwrite', expected=expected)
        assert alias.read_bytes() == b'untouched'


@native
def test_profile_lock_excludes_another_process_until_context_exits(tmp_path):
    from lmdash.windows_profile import open_profile

    root = tmp_path / 'Profile'
    child = [sys.executable, '-c', '''
from pathlib import Path
import sys
from lmdash.windows_profile import open_profile
try:
    with open_profile(Path(sys.argv[1])):
        print('opened')
except OSError as exc:
    print(exc, file=sys.stderr)
    sys.exit(4)
''', str(root)]
    with open_profile(root):
        busy = subprocess.run(child, capture_output=True, text=True, timeout=20)
        assert busy.returncode == 4 and 'lock' in busy.stderr.lower(), busy
        with pytest.raises(OSError):
            root.rename(root.with_name('Moved'))
    reopened = subprocess.run(child, capture_output=True, text=True, timeout=20)
    assert reopened.returncode == 0 and reopened.stdout.strip() == 'opened', reopened


@native
def test_root_rejects_added_everyone_access(tmp_path):
    from lmdash.windows_profile import open_profile

    root = tmp_path / 'Profile'
    with open_profile(root):
        pass
    _system('icacls.exe', root, '/grant', '*S-1-1-0:(OI)(CI)F')
    with pytest.raises(UnsafeProfile):
        with open_profile(root):
            pytest.fail('accepted Everyone access')


@native
@pytest.mark.parametrize('name', ['dashboard.log', 'dashboard.log.1'])
def test_open_profile_rejects_aliased_lifecycle_log(tmp_path, name):
    from lmdash.windows_profile import open_profile

    root = tmp_path / 'Profile'
    with open_profile(root) as profile:
        log = profile.log_dir / name
        log.write_bytes(b'original log')
    with open_profile(root):  # A log inheriting the private ACL is accepted.
        pass
    os.link(log, tmp_path / 'alias.log')
    with pytest.raises(UnsafeProfile):
        with open_profile(root):
            pytest.fail('accepted an aliased log sink')


@native
def test_sqlite_wal_files_inherit_safe_acl_and_remain_usable(tmp_path):
    from lmdash.windows_profile import open_profile

    with open_profile(tmp_path / 'Profile') as profile:
        profile.check_catalog()
        catalog = profile.paths.data / 'library.sqlite3'
        with closing(sqlite3.connect(catalog)) as db:
            assert db.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
            db.execute('CREATE TABLE saved (value TEXT)')
            assert all(catalog.with_name(catalog.name + suffix).exists() for suffix in ('-wal', '-shm'))
            profile.check_catalog()
            db.execute('INSERT INTO saved VALUES (?)', ('usable',))
            db.commit()
            assert db.execute('SELECT value FROM saved').fetchone() == ('usable',)
        profile.check_catalog()


@native
@pytest.mark.parametrize('suffix', ['', '-journal', '-wal', '-shm'])
def test_catalog_rejects_linked_files(tmp_path, suffix):
    from lmdash.windows_profile import open_profile

    with open_profile(tmp_path / 'Profile') as profile:
        catalog = profile.paths.data / ('library.sqlite3' + suffix)
        catalog.write_bytes(b'catalog contents')
        os.link(catalog, tmp_path / 'alias')
        with pytest.raises(UnsafeProfile):
            profile.check_catalog()


@native
def test_external_file_guard_allows_python_to_read_unicode_path(tmp_path):
    from lmdash.windows_profile import hold_local_file

    model = tmp_path / 'Model – 模型.gguf'
    model.write_bytes(b'GGUF')
    with hold_local_file(model) as held:
        assert held == model and held.read_bytes() == b'GGUF'
        with pytest.raises(OSError):
            model.rename(model.with_name('Moved.gguf'))
    model.rename(model.with_name('Moved.gguf'))


@native
def test_external_file_guard_rejects_reparse_ancestor(tmp_path):
    from lmdash.windows_profile import hold_local_file

    model = tmp_path / 'Model.gguf'
    model.write_bytes(b'GGUF')
    link = tmp_path / 'junction'
    _junction(link, tmp_path)
    try:
        with pytest.raises(UnsafeProfile):
            with hold_local_file(link / model.name):
                pytest.fail('followed a junction')
    finally:
        link.rmdir()
