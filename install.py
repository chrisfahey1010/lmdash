"""Install a verified Linux release at user scope (Python 3.12, no sudo).

Verify the archive against its separately obtained SHA-256 sidecar before
extraction. The internal manifest checks extracted files, not authenticity.
"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote_from_bytes


PLATFORM = 'linux-x86_64'
RECEIPT = '.lmdash-install.json'
DESKTOP_RECEIPT = '.lmdash-desktop.json'
MANIFEST = 'release.json'
UNIT = 'lmdash.service'
SYSTEMCTL = '/usr/bin/systemctl'


class Refusal(RuntimeError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def absolute(raw):
    path = Path(raw)
    if not path.is_absolute() or path.anchor != '/' or '..' in path.parts or any(c in str(path) for c in '\n\r\t'):
        raise Refusal(f'Expected a safe absolute path: {raw!r}')
    return path


def xdg(home, name, fallback):
    raw = os.environ.get(name, '')
    return absolute(raw) if Path(raw).is_absolute() else home / fallback


def overlaps(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def resolved(path):
    try:
        return path.resolve()
    except RuntimeError as exc:  # Symlink loop on the supported Python 3.12.
        raise Refusal(f'Cannot resolve a safe path: {path}') from exc


@dataclass(frozen=True)
class Scope:
    home: Path
    config: Path
    data: Path
    state: Path

    @property
    def app(self):
        return self.data / 'lmdash-app'

    @property
    def cli(self):
        return self.home / '.local/bin/lmdash'

    @property
    def unit(self):
        return self.config / 'systemd/user' / UNIT

    @property
    def desktop(self):
        return self.data / 'applications/lmdash.desktop'

    def record(self):
        return {name: str(getattr(self, name)) for name in ('home', 'config', 'data', 'state')}

    def environment(self):
        return {'HOME': str(self.home), 'XDG_CONFIG_HOME': str(self.config),
                'XDG_DATA_HOME': str(self.data), 'XDG_STATE_HOME': str(self.state)}

    def profile_paths(self):
        config, data, state = (base / 'lmdash' for base in (self.config, self.data, self.state))
        return (config, data, state, config / 'config.toml', config / 'config.lock',
                *(data / f'library.sqlite3{suffix}' for suffix in ('', '-wal', '-shm', '-journal')),
                *(state / name for name in ('run.json', 'run.lock', 'kokoro.lock', 'parakeet.lock', 'comfyui.lock',
                                            'private_socket.lock', 'setup-plans', 'maya-configs', 'strata-configs')))

    @classmethod
    def load(cls, source, action):
        home = absolute(os.environ.get('HOME') or Path.home())
        scope = cls(home, xdg(home, 'XDG_CONFIG_HOME', '.config'),
                    xdg(home, 'XDG_DATA_HOME', '.local/share'), xdg(home, 'XDG_STATE_HOME', '.local/state'))
        scope.validate(source, action)
        return scope

    @classmethod
    def from_install(cls, app):
        receipt = json_object(regular(app / RECEIPT, owned=True))
        record = receipt.get('scope')
        names = ('home', 'config', 'data', 'state')
        if (not isinstance(record, dict) or set(record) != set(names)
                or not all(isinstance(record[name], str) for name in names)):
            raise Refusal('The installation scope is unverified.')
        scope = cls(*(absolute(record[name]) for name in names))
        if scope.app != app:
            raise Refusal('The desktop launcher needs the original installation scope.')
        scope.validate(app, 'open')
        return scope

    def validate(self, source, action):
        directory(self.home, owned=True)
        for path in (self.app, self.cli):
            if overlaps(path, source) and not (action != 'install' and source == self.app and path == self.app):
                raise Refusal(f'Installation destination overlaps the bundle or checkout: {path}')
        if overlaps(self.app, self.cli):
            raise Refusal('Application and CLI destinations overlap.')
        for profile in self.profile_paths():
            physical = resolved(profile)
            if any(overlaps(candidate, path) for candidate in (profile, physical)
                   for path in (self.app, self.cli, source)):
                raise Refusal(f'Profile overlaps the application, CLI or bundle: {profile}')


def info(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def directory(path, *, create=False, owned=False):
    """Reject symlinks and directories writable by other users along write paths."""
    uid = os.geteuid()
    private_ancestor = False
    for part in (*reversed(path.parents), path):
        st = info(part)
        if st is None:
            if not create:
                return False
            if part.parent.stat().st_uid != uid:
                raise Refusal(f'Refusing to write outside a user-owned directory: {part.parent}')
            try:
                part.mkdir(mode=0o700)
            except FileExistsError:
                pass
            st = part.lstat()
        if (not stat.S_ISDIR(st.st_mode) or st.st_uid not in {0, uid}
                or (st.st_mode & 0o022 and not private_ancestor
                    and not (st.st_uid == 0 and st.st_mode & stat.S_ISVTX))
                or (part == path and owned and st.st_uid != uid)):
            raise Refusal(f'Unsafe or foreign directory: {part}')
        private_ancestor |= st.st_uid == uid and not st.st_mode & 0o077
    return True


def regular(path, *, owned=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or (
                owned and (st.st_uid != os.geteuid() or st.st_mode & 0o022)):
            raise Refusal(f'Not a standalone regular file with expected ownership: {path}')
        return stream.read()


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refusal(f'Duplicate JSON key: {key!r}')
        result[key] = value
    return result


def json_object(data):
    result = json.loads(data, object_pairs_hook=unique_object)
    if not isinstance(result, dict):
        raise Refusal('Expected a JSON object.')
    return result


def manifest(root):
    raw = regular(root / MANIFEST)
    meta = json_object(raw)
    if (type(meta.get('schema_version')) is not int or meta['schema_version'] != 1
            or meta.get('platform') != PLATFORM or meta.get('python') != '3.12'
            or not isinstance(meta.get('tag'), str) or not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?', meta['tag'])
            or not isinstance(meta.get('source_revision'), str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', meta['source_revision'])
            or not isinstance(meta.get('files'), dict)):
        raise Refusal('Unsupported release manifest.')
    required = {'install.py', 'pyproject.toml', 'uv.lock', 'lmdash/__init__.py', 'lmdash/__main__.py',
                'packaging/lmdash.svg', 'web/dist/index.html'}
    if not required.issubset(meta['files']):
        raise Refusal('Release manifest is missing required application files.')
    for name, checksum in meta['files'].items():
        if (not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*', name)
                or any(part.startswith('.') for part in PurePosixPath(name).parts)
                or not (name in required or name in {'packaging/install_user.py', 'README.md', 'SETUP.md',
                                                     'LICENSE', 'THIRD_PARTY_NOTICES.md',
                                                     'examples/config.example.toml'}
                        or re.fullmatch(r'lmdash/[A-Za-z0-9_]+\.py', name) or name.startswith('web/dist/'))
                or not isinstance(checksum, str) or not re.fullmatch(r'[0-9a-f]{64}', checksum)):
            raise Refusal(f'Unsafe release manifest file or hash: {name!r}')
    return raw, meta['files']


def bundle_files(source):
    raw, files = manifest(source)
    dirs = {path for name in files for path in Path(name).parents}
    found = set()
    def fail(error):
        raise error

    for root, directory_names, filenames in os.walk(source, onerror=fail):
        relative = Path(root).relative_to(source)
        for name in directory_names:
            path = relative / name
            if path not in dirs or not stat.S_ISDIR((source / path).lstat().st_mode):
                raise Refusal(f'Unexpected release directory: {path}')
        found.update(str(relative / name) for name in filenames)
    if found != {MANIFEST, *files}:
        raise Refusal('Extracted files do not match the release manifest.')
    payload = {MANIFEST: raw}
    for name, checksum in files.items():
        content = regular(source / name)
        if digest(content) != checksum:
            raise Refusal(f'Release file hash mismatch: {name}')
        payload[name] = content
    return payload


@contextmanager
def directory_lock(path, *, exclusive=True):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        lock = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(fd, lock | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refusal(f'LMDash is active or another operation holds the lock: {path}') from exc
        yield fd
    finally:
        os.close(fd)


def publish(path, content, mode=0o600):
    """Publish without overwriting an existing inode."""
    with tempfile.NamedTemporaryFile(dir=path.parent) as staged:
        staged.write(content)
        staged.flush()
        os.fchmod(staged.fileno(), mode)
        os.link(staged.name, path, follow_symlinks=False)


def snapshot(app):
    """Inventory what we created, including uv's files but never following its symlinks."""
    entries = {}
    pending = [app]
    while pending:
        for path in pending.pop().iterdir():
            name = path.relative_to(app).as_posix()
            if name in {RECEIPT, DESKTOP_RECEIPT}:
                continue
            st = path.lstat()
            mode = stat.S_IMODE(st.st_mode)
            # The root is 0700; uv creates a 0666 lock inside it even with a
            # restrictive umask. Record these modes rather than changing uv's files.
            if st.st_uid != os.geteuid() or (not stat.S_ISLNK(st.st_mode) and mode & 0o7000):
                raise Refusal(f'Unexpected ownership or mode in the application tree: {path}')
            if stat.S_ISDIR(st.st_mode):
                entries[name] = ['dir', mode]
                pending.append(path)
            elif stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, 'rb') as stream:
                    if os.fstat(stream.fileno()) != st:
                        raise Refusal(f'Application file changed while verifying: {path}')
                    entries[name] = ['file', mode, hashlib.file_digest(stream, 'sha256').hexdigest()]
            elif stat.S_ISLNK(st.st_mode) and name.startswith('.venv/'):
                entries[name] = ['symlink', os.readlink(path)]
            else:
                raise Refusal(f'Unexpected entry in the application tree: {path}')
    return entries


def matches_hashes(entries, hashes):
    return all((item := entries.get(name)) is not None and item[0] == 'file' and item[-1] == checksum
               for name, checksum in hashes.items())


def installed(scope):
    if not directory(scope.app, owned=True) or scope.app.stat().st_mode & 0o077:
        raise Refusal('Application directory is absent or not private.')
    receipt = json_object(regular(scope.app / RECEIPT, owned=True))
    if receipt.get('schema_version') != 1 or receipt.get('scope') != scope.record():
        raise Refusal('Installation scope does not match; use the original HOME and XDG paths.')
    raw, files = manifest(scope.app)
    inventory = snapshot(scope.app)
    if (digest(raw) != receipt.get('manifest') or inventory != receipt.get('entries')
            or not matches_hashes(inventory, files)):
        raise Refusal('Installed application is modified or unverified.')
    if regular(scope.cli, owned=True) != launcher(scope.app) or scope.cli.stat().st_mode & 0o777 != 0o700:
        raise Refusal('The installed CLI is modified or unverified.')
    return receipt


def launcher(app):
    command = shlex.join([str(app / '.venv/bin/python'), '-BEs', str(app / 'install.py'), '_run'])
    return f'#!/bin/sh\nexec {command} "$@"\n'.encode()


def run_cli(app, argv):
    if not directory(app, owned=True) or app.stat().st_mode & 0o077:
        raise Refusal('Application directory is absent or not private.')
    with directory_lock(app, exclusive=False) as fd:
        regular(app / RECEIPT, owned=True)
        if argv[:1] == ['open']:
            open_desktop(app, argv[1:])
            return
        os.set_inheritable(fd, True)  # Hold the lock for the lifetime of serve (including foreground).
        os.chdir(app)
        python = str(app / '.venv/bin/python')
        os.execv(python, [python, '-BEs', '-m', 'lmdash', *argv])


@dataclass(frozen=True)
class Manager:
    runtime: Path
    identity: tuple[int, int]

    @property
    def socket(self):
        return self.runtime / 'systemd/private'

    @classmethod
    def find(cls):
        raw = os.environ.get('XDG_RUNTIME_DIR', '')
        runtime = absolute(raw) if Path(raw).is_absolute() else Path('/run/user') / str(os.geteuid())
        parent = runtime / 'systemd'
        if not directory(parent, owned=True):
            return None
        st = info(parent / 'private')
        if st is None:
            return None
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.geteuid():
            raise Refusal('The local systemd user manager socket is unverified.')
        return cls(runtime, (st.st_dev, st.st_ino))

    def call(self, *args):
        if self.find() != self:
            raise Refusal('The local systemd user manager socket changed.')
        # Even if the direct socket vanishes, systemctl must not fall back to
        # an ambient session bus or use environment-selected ssh/transports.
        env = {'PATH': os.defpath, 'LC_ALL': 'C', 'SYSTEMD_COLORS': '0',
               'XDG_RUNTIME_DIR': str(self.runtime),
               'DBUS_SESSION_BUS_ADDRESS': 'unix:path=' + quote_from_bytes(os.fsencode(self.socket))}
        result = subprocess.run([SYSTEMCTL, '--user', '--no-pager', '--no-ask-password', *args], env=env,
                                check=False, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            raise Refusal(f'Cannot verify or update the local systemd user manager ({args[0]} failed).')
        return result.stdout

    def unit(self):
        required = {'Id', 'LoadState', 'FragmentPath', 'WorkingDirectory', 'DropInPaths', 'NeedDaemonReload',
                    'RootDirectory', 'RootImage', 'ActiveState', 'SubState', 'MainPID', 'ControlPID', 'Job'}
        keys = sorted(required | {'ExecStart', 'UnitFileState', 'Names'})
        output = self.call('show', '--all', '--property=' + ','.join(keys), UNIT)
        props = {}
        for line in output.splitlines():
            name, sep, value = line.partition('=')
            if not sep or name in props or name not in keys:
                raise Refusal(f'Cannot verify systemd metadata for {UNIT}.')
            props[name] = value
        if not required.issubset(props) or props['Id'] != UNIT:
            raise Refusal(f'Cannot verify systemd metadata for {UNIT}.')
        return props


def require_quiet(props):
    if (props['ActiveState'] != 'inactive' or props['SubState'] != 'dead'
            or props['MainPID'] != '0' or props['ControlPID'] != '0' or props.get('Job', '') not in ('', '0')):
        raise Refusal(f'The effective {UNIT} is active, failed or has a pending job; nothing was stopped.')


def require_absent(props):
    require_quiet(props)
    if (props['LoadState'] != 'not-found' or props['NeedDaemonReload'] != 'no'
            or any(props.get(name) for name in ('FragmentPath', 'WorkingDirectory', 'DropInPaths', 'RootDirectory',
                                                'RootImage', 'ExecStart', 'UnitFileState'))):
        raise Refusal(f'The effective {UNIT} is conflicting or unverified.')


def desktop_locations(scope):
    for target in (scope.unit, scope.desktop):
        directory(target.parent, owned=True)
        if any(overlaps(target, path) for path in (scope.app, scope.cli)):
            raise Refusal(f'Desktop target overlaps the application or CLI: {target}')
    if info(scope.unit.with_suffix('.service.d')) is not None:
        raise Refusal(f'The {UNIT} has local drop-in overrides.')


def desktop_files(scope):
    # Keep release registration distinct from the contributor checkout marker:
    # a shortcut alone must not enable legacy settings on a blank profile.
    marker = '# Generated by LMDash release installer'
    def safe(path):
        text = str(path)
        if text.endswith(' ') or any(c in text for c in '\n\r\t%$"\\`;'):
            raise Refusal(f'Unsupported desktop path: {path}')
        return text

    app, cli = safe(scope.app), safe(scope.cli)
    scopes = ''.join(f'Environment="{name}={safe(path)}"\n' for name, path in scope.environment().items())
    service = f'''{marker}
[Unit]
Description=LMDash local model dashboard
[Service]
Type=exec
WorkingDirectory={app}
ExecStart="{cli}" serve
{scopes}UMask=0077
'''
    entry = f'''{marker}
[Desktop Entry]
Type=Application
Name=LMDash
Comment=Open the local model dashboard
Exec="{cli}" open
Path={app}
Icon={app}/packaging/lmdash.svg
Terminal=false
Categories=Development;
StartupNotify=false
'''
    return {scope.unit: service.encode(), scope.desktop: entry.encode()}


def require_owned_unit(scope, props):
    prefix = f'{{ path={scope.cli} ; argv[]={scope.cli} serve ; ignore_errors=no ; '
    command = props.get('ExecStart', '')
    tail = command.removeprefix(prefix)
    if (props['LoadState'] != 'loaded' or props['FragmentPath'] != str(scope.unit)
            or props['WorkingDirectory'] != str(scope.app) or props['NeedDaemonReload'] != 'no'
            or props['DropInPaths'] or props['RootDirectory'] or props['RootImage']
            or props.get('UnitFileState') != 'static' or props.get('Names') != UNIT
            or not command.startswith(prefix) or not tail.endswith(' }') or ' }' in tail[:-2]):
        raise Refusal(f'The effective {UNIT} is conflicting, modified or unverified.')


def desktop_receipt(files):
    record = {str(path): digest(content) for path, content in files.items()}
    return (json.dumps(record, sort_keys=True) + '\n').encode()


def registration(scope):
    desktop_locations(scope)
    receipt = scope.app / DESKTOP_RECEIPT
    if info(receipt) is None:
        if any(info(path) is not None for path in (scope.unit, scope.desktop)):
            raise Refusal('Conflicting or unverified desktop registration.')
        return None
    files = desktop_files(scope)
    if regular(receipt, owned=True) != desktop_receipt(files):
        raise Refusal('The desktop ownership receipt is modified or unverified.')
    for path, content in files.items():
        if regular(path, owned=True) != content or path.stat().st_mode & 0o777 != 0o600:
            raise Refusal(f'The desktop registration is modified or unverified: {path}')
    return files


def uninstall_registration(scope):
    if info(scope.app / DESKTOP_RECEIPT) is not None:
        return registration(scope)
    # App-only installs do not own these names and never need the manager.
    # An interrupted registration can leave our own files without a receipt;
    # refuse to strand those launchers instead of treating them as unrelated.
    for path in (scope.unit, scope.desktop):
        target = resolved(path)
        st = info(target)
        if target.is_relative_to(scope.app) or target == scope.cli:
            raise Refusal(f'Unverified desktop entry references this installation: {path}')
        if st is not None and stat.S_ISREG(st.st_mode):
            # Read only; do not rename, unlink, or try to resolve the other
            # installation's effective manager state.
            raw = regular(target)
            end = rb'''(?:$|[\s"'])'''
            app = re.escape(os.fsencode(scope.app))
            cli = re.escape(os.fsencode(scope.cli))
            if re.search(app + rb'(?:/|' + end + rb')', raw) or re.search(cli + end, raw):
                raise Refusal(f'Unverified desktop entry references this installation: {path}')
    return None


def need_manager():
    manager = Manager.find()
    if manager is None:
        raise Refusal('No verified systemd user manager. Use the foreground command: lmdash serve.')
    return manager


def desktop(scope):
    if not directory(scope.cli.parent, owned=True):
        raise Refusal('No verified installation found.')
    with directory_lock(scope.cli.parent):
        installed(scope)
        existing = registration(scope)
        manager = need_manager()
        if existing:
            require_owned_unit(scope, manager.unit())
        else:
            require_absent(manager.unit())
            files = desktop_files(scope)
            created = []
            try:
                for path, content in files.items():
                    directory(path.parent, create=True, owned=True)
                    publish(path, content)
                    created.append(path)
                manager.call('daemon-reload')
                require_owned_unit(scope, manager.unit())
                publish(scope.app / DESKTOP_RECEIPT, desktop_receipt(files))
                registration(scope)
            except BaseException:
                # Don't reload an unverified manager. A failed/ambiguous reload
                # may leave cached metadata; a later command fails closed on it.
                for path in reversed(created):
                    if regular(path, owned=True) == files[path]:
                        path.unlink()
                raise
    print('Desktop integration registered. Open LMDash from the application menu or run lmdash open.')


def open_desktop(app, argv):
    parser = argparse.ArgumentParser(prog='lmdash open', description='Open the verified release desktop service.')
    parser.add_argument('--no-browser', action='store_true', help='Print the dashboard URL without opening a tab.')
    args = parser.parse_args(argv)
    scope = Scope.from_install(app)
    with directory_lock(scope.cli.parent):
        installed(scope)
        if registration(scope) is None:
            raise Refusal('LMDash desktop is not registered. Use lmdash serve or run install.py desktop.')
        manager = need_manager()
        props = manager.unit()
        require_owned_unit(scope, props)
        python = app / '.venv/bin/python'
        result = subprocess.run([python, '-BEs', '-m', 'lmdash', 'url'], cwd=app, check=True,
                                env={**os.environ, **scope.environment()}, capture_output=True,
                                text=True, stdin=subprocess.DEVNULL, timeout=10)
        url = result.stdout.strip()
        match = re.fullmatch(r'http://127\.0\.0\.1:([0-9]{1,5})', url)
        if match is None or not 1024 <= (port := int(match[1])) <= 65535:
            raise Refusal('The dashboard URL is not a supported loopback address.')

        from lmdash._listener_metadata import identified_holders, listener_inodes

        if props['ActiveState'] != 'active':
            require_quiet(props)
            if listener_inodes(port, time.monotonic() + 1):
                raise Refusal('The dashboard port is occupied; no browser was opened.')
            manager.call('start', UNIT)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            props = manager.unit()
            require_owned_unit(scope, props)
            if props['ActiveState'] in {'inactive', 'failed', 'deactivating'}:
                break
            if props['ActiveState'] == 'active' and re.fullmatch(r'[1-9][0-9]*', props['MainPID']):
                pid = Path('/proc') / props['MainPID']
                limit = min(deadline, time.monotonic() + 1)
                try:
                    inodes = listener_inodes(port, limit)
                    if inodes and identified_holders(port, inodes, python, limit,
                            identify=lambda holder, exe: (holder == pid and exe == python.resolve()
                                                          and (holder / 'cwd').readlink() == app)):
                        break
                except (OSError, ValueError):
                    pass  # Process/socket changed while collecting readiness evidence.
            time.sleep(0.15)
        else:
            raise Refusal('Could not verify the dashboard listener; no browser was opened.')
        if props['ActiveState'] != 'active':
            raise Refusal(f'{UNIT} is not active; check its journal. No browser was opened.')

    if args.no_browser or os.environ.get('LMDASH_NO_BROWSER') == '1':
        print(url)
    else:
        subprocess.run(['/usr/bin/xdg-open', url], check=True, timeout=15)


def uninstall(scope):
    if not directory(scope.cli.parent, owned=True):
        raise Refusal('No verified installation found.')
    with directory_lock(scope.cli.parent):
        installed(scope)
        with directory_lock(scope.app):
            files = uninstall_registration(scope)
            if files:
                manager = need_manager()
                props = manager.unit()
                require_owned_unit(scope, props)
                require_quiet(props)
                removed = []
                try:
                    for path in reversed(files):
                        path.unlink()
                        removed.append(path)
                    manager.call('daemon-reload')
                    require_absent(manager.unit())
                    if any(info(path) is not None for path in files):
                        raise Refusal('Removal of the desktop files could not be verified.')
                except BaseException:
                    # Keep the application in place if manager removal was
                    # ambiguous; restore only removed files, never overwrite.
                    for path in removed:
                        if info(path) is None:
                            publish(path, files[path])
                    raise
            scope.cli.unlink()
            shutil.rmtree(scope.app)
            if info(scope.cli) is not None or info(scope.app) is not None:
                raise Refusal('Uninstall could not verify removal of the application and CLI.')
    print('Uninstalled LMDash; existing profile files were left in place.')


def executable(option, default):
    path = absolute(option or default)
    if not path.is_file() or not os.access(path, os.X_OK):
        raise Refusal(f'Not an executable file: {path}')
    return path


def uv_cache(scope, source):
    provided = os.environ.get('UV_CACHE_DIR')
    cache = absolute(provided) if provided else xdg(scope.home, 'XDG_CACHE_HOME', '.cache') / 'uv'
    cache = resolved(cache)
    if any(overlaps(cache, path) for path in (source, scope.app, scope.cli, *map(resolved, scope.profile_paths()))):
        raise Refusal('The uv cache overlaps the bundle, installation or LMDash profile.')
    directory(cache, owned=True)
    return cache


def working_python(path, *, prefix=None):
    probe = ('import sys; sys.exit(sys.version_info[:2] != (3, 12) '
             'or (len(sys.argv) > 1 and sys.prefix != sys.argv[1]))')
    args = [path, '-BI', '-c', probe]
    if prefix is not None:
        args.append(prefix)
    return subprocess.run(args, stdin=subprocess.DEVNULL, timeout=10).returncode == 0


def sync_environment(scope, args, cache):
    python = executable(args.python, sys.executable)
    uv_path = args.uv or shutil.which('uv')
    if not uv_path:
        raise Refusal('Install uv or pass --uv /absolute/path/to/uv.')
    uv = executable(args.uv, os.path.abspath(uv_path))
    if not working_python(python):
        raise Refusal(f'Expected a working Python 3.12 interpreter: {python}')
    env = {key: value for key, value in os.environ.items()
           if (not key.startswith(('UV_', 'PYTHON')) or key == 'UV_OFFLINE')
           and key not in {'VIRTUAL_ENV', 'CONDA_PREFIX', '__PYVENV_LAUNCHER__'}}
    # Neither an active environment, uv config, nor inherited UV_* project knobs
    # may redirect sync away from this final (non-relocatable) environment.
    env.update(UV_PROJECT_ENVIRONMENT=str(scope.app / '.venv'), UV_CACHE_DIR=str(cache),
               UV_LINK_MODE='copy', UV_NO_CONFIG='1')
    subprocess.run([uv, 'sync', '--locked', '--no-dev', '--no-python-downloads', '--python', python],
                   cwd=scope.app, env=env, check=True, stdin=subprocess.DEVNULL)
    venv = scope.app / '.venv'
    installed_python = venv / 'bin/python'
    if not installed_python.is_file() or not os.access(installed_python, os.X_OK) or not working_python(installed_python, prefix=venv):
        raise Refusal('uv did not create the expected Python 3.12 environment.')


def install(source, scope, args):
    payload = bundle_files(source)
    checksum = digest(payload[MANIFEST])
    directory(scope.app.parent)
    directory(scope.cli.parent, create=True, owned=True)
    with directory_lock(scope.cli.parent):
        if info(scope.app) is not None or info(scope.cli) is not None:
            if not directory(scope.app, owned=True) or info(scope.cli) is None:
                raise Refusal('Existing application or CLI is unverified; refusing to replace it.')
            if installed(scope)['manifest'] != checksum:
                raise Refusal('A different candidate is installed. Explicitly uninstall it first.')
            print(f'LMDash is already installed: {scope.cli}')
            return
        cache = uv_cache(scope, source)
        directory(scope.app.parent, create=True, owned=True)
        scope.app.mkdir(mode=0o700)
        try:
            # The private pending root cannot be mistaken for a completed install
            # if the process is killed while uv is still preparing the venv.
            pending = scope.app / '.lmdash-installing'
            publish(pending, checksum.encode())
            for name, content in payload.items():
                path = scope.app / name
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                publish(path, content)
            sync_environment(scope, args, cache)
            pending.unlink()
            inventory = snapshot(scope.app)
            if not matches_hashes(inventory, {name: digest(data) for name, data in payload.items()}):
                raise Refusal('Copied release files changed during dependency installation.')
            receipt = dict(schema_version=1, manifest=checksum, scope=scope.record(), entries=inventory)
            publish(scope.app / RECEIPT, (json.dumps(receipt, sort_keys=True) + '\n').encode())
            publish(scope.cli, launcher(scope.app), mode=0o700)
        except BaseException:
            shutil.rmtree(scope.app)
            raise
    print(f'Installed LMDash: {scope.cli}')


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    installing = commands.add_parser('install', help='Install the app and CLI only.')
    installing.add_argument('--python', help='Absolute path to a Python 3.12 interpreter.')
    installing.add_argument('--uv', help='Absolute path to uv (defaults to PATH).')
    commands.add_parser('desktop', help='Register the optional desktop launcher and user service.')
    commands.add_parser('uninstall', help='Remove a verified, inactive installation; keep the profile.')
    try:
        if os.geteuid() == 0:
            raise Refusal('Do not run this installer as root or with sudo.')
        if sys.platform != 'linux' or os.uname().machine != 'x86_64' or sys.version_info[:2] != (3, 12):
            raise Refusal('This release requires Linux x86-64 and Python 3.12.')
        os.umask(0o077)
        source = Path(__file__).resolve().parent
        if argv[:1] == ['_run']:
            run_cli(source, argv[1:])
            return
        args = parser.parse_args(argv)
        scope = Scope.load(source, args.action)
        if args.action == 'install':
            install(source, scope, args)
        elif args.action == 'desktop':
            desktop(scope)
        else:
            uninstall(scope)
    except (Refusal, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'LMDash: {exc}\n')


if __name__ == '__main__':
    main()
