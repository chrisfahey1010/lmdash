"""Ownership checks for the Debian package's static systemd user unit."""

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
from select import poll, POLLIN
import shlex
import socket
import stat
import struct
import subprocess
import sys
from time import monotonic, sleep
from types import MappingProxyType
from typing import Mapping

from . import _listener_metadata as metadata
from ._listener_metadata import user_systemctl
from .settings import ProfilePaths, Settings

ROOT = Path('/usr/lib/lmdash')
UNIT = 'lmdash-desktop.service'
FRAGMENT = Path('/usr/lib/systemd/user') / UNIT
ARGV = ('/usr/bin/python3.12', '-I', '-B', '-S', str(ROOT / 'bootstrap.py'), 'serve-systemd')
_LIMIT = 1024
_MANIFEST_LIMIT = 2 * 1024 * 1024  # Includes the private wheel file inventory.
_WEB_PREFIX = 'usr/lib/lmdash/web/dist/'
_WEB_ASSET = re.compile(r'assets/index-[A-Za-z0-9_-]{8}\.(js|css)')  # packaging/build_release.py
_WEB_TYPES = {'html': 'text/html', 'svg': 'image/svg+xml', 'js': 'text/javascript', 'css': 'text/css'}
_WEB_FILE_LIMIT = 16 * 1024 * 1024
_WEB_TOTAL_LIMIT = 32 * 1024 * 1024
_UNIT_PATH = 'usr/lib/systemd/user/' + UNIT
_UNIT_DESCRIPTION = r'LMDash packaged dashboard \([0-9a-f]{64}\)'
_PROPERTIES = ('Id', 'Description', 'LoadState', 'FragmentPath', 'WorkingDirectory', 'DropInPaths',
               'NeedDaemonReload', 'RootDirectory', 'RootImage', 'Transient', 'ActiveState',
               'SubState', 'Job', 'MainPID', 'InvocationID', 'ControlGroup', 'ExecStart')


def _trusted(path: Path) -> None:
    for entry in (path, *path.parents):
        info = entry.lstat()
        expected = stat.S_ISREG if entry == path else stat.S_ISDIR
        if not expected(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(f'Untrusted package path: {entry}. Reinstall the package before retrying.')


def _manifest() -> dict:
    path = ROOT / 'desktop-build.json'
    _trusted(path)
    with path.open('rb') as stream:
        raw = stream.read(_MANIFEST_LIMIT + 1)
    try:
        data = json.loads(raw) if len(raw) <= _MANIFEST_LIMIT else None
    except ValueError:
        data = None
    if (not isinstance(data, dict) or type(data.get('schema_version')) is not int or data['schema_version'] != 1
            or not isinstance(data.get('tag'), str) or not data['tag']
            or not any(_hex(data.get('source_revision'), length) for length in (40, 64))
            or not _hex(data.get('build_id'), 64) or not isinstance(data.get('files'), dict)):
        raise RuntimeError('Invalid LMDash desktop build marker. Reinstall the package.')
    return data


@dataclass(frozen=True, slots=True)
class InstalledUI:
    build: str
    index: str
    assets: Mapping[str, tuple[bytes, str]]


def load_ui() -> InstalledUI:
    """Capture exactly the bytes verified against one trusted package manifest."""
    manifest = _manifest()
    error = 'The installed LMDash web assets do not match the package manifest. Finish installing or reinstall the package.'
    files = {key.removeprefix(_WEB_PREFIX): value for key, value in manifest['files'].items()
             if key.startswith(_WEB_PREFIX)}
    hashed = files.keys() - {'index.html', 'mark.svg'}
    if (len(files) != 4 or len(hashed) != 2 or not all(_WEB_ASSET.fullmatch(name) for name in hashed)
            or {Path(name).suffix for name in hashed} != {'.js', '.css'}):
        raise RuntimeError(error)

    assets = {}
    remaining = _WEB_TOTAL_LIMIT
    for name, digest in files.items():
        limit = min(remaining, 65536 if name == 'index.html' else _WEB_FILE_LIMIT)
        path = ROOT / 'web/dist' / name
        try:
            _trusted(path)
            with path.open('rb') as stream:
                raw = stream.read(limit + 1)
        except OSError as exc:
            raise RuntimeError(error) from exc
        if not raw or len(raw) > limit or sha256(raw).hexdigest() != digest:
            raise RuntimeError(error)
        remaining -= len(raw)
        assets[name] = raw, _WEB_TYPES[name.rsplit('.', 1)[1]]
    return InstalledUI(manifest['build_id'], files['index.html'], MappingProxyType(assets))


def _hex(value, length):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{%s}' % length, value) is not None


def _ui_identity() -> tuple[str, str]:
    ui = load_ui()
    return ui.build, ui.index


def _fragment() -> str:
    data = _manifest()
    description = data.get('unit_description')
    _trusted(FRAGMENT)
    with FRAGMENT.open('rb') as stream:
        raw = stream.read(16385)
    if (len(raw) > 16384 or data['files'].get(_UNIT_PATH) != sha256(raw).hexdigest()
            or not isinstance(description, str) or not re.fullmatch(_UNIT_DESCRIPTION, description)
            or f'Description={description}'.encode('ascii') not in raw.splitlines()):
        raise RuntimeError(f'Refusing {UNIT}: installed unit does not match the package manifest. Reinstall LMDash.')
    return description


@dataclass(frozen=True)
class Invocation:
    pid: int
    id: str
    cgroup: str


def _command(args, timeout=3):
    try:
        result = user_systemctl(args, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f'Cannot reach the systemd user manager for {UNIT}. Use /usr/bin/lmdash serve to run in the foreground.') from exc
    if result.returncode:
        raise RuntimeError(f'systemd could not {args[0]} {UNIT}. Check journalctl --user -u {UNIT}.')
    return result.stdout


def _unit(*, description: str, quitting=False, starting=False, may_reload=False) -> str | Invocation:
    text = _command(['show', '--all', '--property=' + ','.join(_PROPERTIES), UNIT])
    props = dict(line.split('=', 1) for line in text.splitlines() if '=' in line)
    if props.get('Id') != UNIT or props.get('DropInPaths') != '' or props.get('NeedDaemonReload') not in {'yes', 'no'}:
        raise RuntimeError(f'Refusing {UNIT}: missing metadata or drop-in overrides.')
    if (props.get('LoadState') == 'not-found' and props.get('ActiveState') == 'inactive'
            and props.get('SubState') == 'dead' and props.get('Job') == '' and props['NeedDaemonReload'] == 'no'
            and not any(props.get(key) for key in ('FragmentPath', 'WorkingDirectory', 'RootDirectory',
                                                    'RootImage', 'ExecStart', 'ControlGroup', 'InvocationID'))
            and props.get('MainPID', '0') == '0' and props.get('Transient', 'no') == 'no'):
        return 'absent'
    prefix = f'{{ path={ARGV[0]} ; argv[]={" ".join(ARGV)} ; ignore_errors=no ; '
    command = props.get('ExecStart', '')
    if (props.get('LoadState') != 'loaded' or props.get('Transient') != 'no'
            or props.get('FragmentPath') != str(FRAGMENT) or props.get('WorkingDirectory') != str(ROOT)
            or props.get('RootDirectory') != '' or props.get('RootImage') != ''
            or not command.startswith(prefix) or not command.endswith(' }') or ' }' in command[len(prefix):-2]):
        raise RuntimeError(f'Refusing {UNIT}: effective fragment, WorkingDirectory, or ExecStart does not match the package.')
    active, substate, pid = (props.get(key, '') for key in ('ActiveState', 'SubState', 'MainPID'))
    loaded_description = props.get('Description', '')
    if loaded_description != description:
        if loaded_description != 'LMDash packaged dashboard' and not re.fullmatch(_UNIT_DESCRIPTION, loaded_description):
            raise RuntimeError(f'Refusing {UNIT}: the manager reports an unrecognized unit description.')
        if not quitting:
            if (may_reload and (active, substate) in {('inactive', 'dead'), ('failed', 'failed')}
                    and pid == '0' and props.get('Job') == ''):
                return 'stale'
            raise RuntimeError('Another LMDash package unit revision is loaded. Stop any managed model, then use Quit LMDash or /usr/bin/lmdash quit and reopen.')
    if props['NeedDaemonReload'] != 'no' and not quitting:
        raise RuntimeError(f'Refusing {UNIT}: unit changes are pending. Quit the running packaged dashboard first if needed, then review the unit and run systemctl --user daemon-reload.')
    if starting and (active, substate) in {('activating', 'start'), ('activating', 'start-pre')}:
        return 'starting'
    if quitting and active == 'deactivating':
        return 'stopping'
    if props.get('Job') == '':
        if (active, substate) in {('inactive', 'dead'), ('failed', 'failed')} and pid == '0':
            return 'stopped'
        if active == 'active' and substate == 'running' and re.fullmatch(r'[1-9][0-9]*', pid):
            invocation, cgroup = props.get('InvocationID', ''), props.get('ControlGroup', '')
            if _hex(invocation, 32) and invocation != '0' * 32 and cgroup.startswith('/') and cgroup.endswith('/' + UNIT):
                return Invocation(int(pid), invocation, cgroup)
    raise RuntimeError(f'Refusing {UNIT}: service state or pending job could not be safely classified. Retry once it settles.')


def _process(invocation: Invocation, *, quitting=False) -> int:
    """Verify the live PID, not just the unit's configured ExecStart."""
    pid = metadata._PROC / str(invocation.pid)
    try:
        identity = metadata._process_identity(pid, allow_deleted=True) if quitting else metadata._process_identity(pid)
        cmdline = (pid / 'cmdline').read_bytes()
        cgroup = (pid / 'cgroup').read_text().splitlines()
        environment = (pid / 'environ').read_bytes().split(b'\0')
        python = Path(ARGV[0]).resolve(strict=True)
        exe = pid / 'exe'
        info = exe.stat()
        # dpkg can unlink the old Python inode while the dashboard runs.
        # Only an invocation- and peer-checked Quit can use that inode;
        # Open still requires the current system interpreter.
        same_python = os.path.samestat(python.stat(), info) or (
            quitting and stat.S_ISREG(info.st_mode) and info.st_uid == 0
            and not info.st_mode & 0o022 and info.st_nlink == 0
            and exe.readlink() == Path(str(python) + ' (deleted)'))
        if (pid.stat().st_uid == os.geteuid()
                and same_python
                and cmdline == b'\0'.join(map(os.fsencode, ARGV)) + b'\0'
                and (pid / 'cwd').readlink() == ROOT and cgroup == ['0::' + invocation.cgroup]
                and [e for e in environment if e.startswith(b'INVOCATION_ID=')]
                == [b'INVOCATION_ID=' + invocation.id.encode('ascii')]
                and (metadata._process_identity(pid, allow_deleted=True) if quitting
                     else metadata._process_identity(pid)) == identity):
            return identity[0]
    except (OSError, ValueError):
        pass
    raise RuntimeError(f'Cannot verify the running {UNIT} process. No request was sent.')


def _profile(settings: Settings) -> ProfilePaths:
    return ProfilePaths(settings.config_path, settings.data, settings.state)


def _check_manager_profile(settings: Settings) -> None:
    env = {}
    for row in _command(['show-environment']).splitlines():
        key, _, value = row.partition('=')
        if key not in {'HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME'}:
            continue
        words = shlex.split(value)
        if key in env or len(words) > 1 or value.startswith("$'"):
            raise RuntimeError('Cannot verify the systemd user profile environment.')
        env[key] = words[0] if words else ''
    home = Path(env.get('HOME') or pwd.getpwuid(os.getuid()).pw_dir)
    if not home.is_absolute() or ProfilePaths.load(env=env, home=home).canonical_bases() != _profile(settings):
        raise RuntimeError('The desktop session and this command select different LMDash profiles. Open from the same desktop environment or use /usr/bin/lmdash serve for a separate profile.')


def _socket_path(invocation: str) -> Path:
    runtime = metadata._runtime_dir()
    info = runtime.lstat()
    if runtime.resolve(strict=True) != runtime or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError('LMDash desktop requires a private, user-owned XDG_RUNTIME_DIR.')
    # An exited or crashed invocation cannot leave an obstacle to the next
    # start. No process unlinks another invocation's socket to start or Quit.
    return runtime / f'lmdash-v1-{invocation[:16]}.sock'


def _peer(sock):
    return struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))


def _request(invocation: Invocation, operation: str) -> dict:
    path = _socket_path(invocation.id)
    try:
        info = path.lstat()
        if info.st_uid != os.geteuid() or not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o077:
            raise RuntimeError('The LMDash desktop control socket is not private.')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(8 if operation == 'quit' else 3)
            sock.connect(str(path))
            if _peer(sock)[:2] != (invocation.pid, os.geteuid()):
                raise RuntimeError('The LMDash desktop control socket does not belong to the verified invocation.')
            sock.sendall(json.dumps({'v': 1, 'invocation': invocation.id, 'operation': operation}).encode() + b'\n')
            with sock.makefile('rb') as stream:
                raw = stream.readline(_LIMIT + 1)
    except (FileNotFoundError, ConnectionRefusedError):
        if operation == 'identity':
            return {}
        raise RuntimeError('The LMDash desktop control socket is unavailable. Retry from the desktop session.') from None
    if len(raw) > _LIMIT or not raw.endswith(b'\n'):
        raise RuntimeError('The LMDash desktop did not return a complete control response.')
    response = json.loads(raw)
    if (not isinstance(response, dict) or type(response.get('v')) is not int
            or response['v'] != 1 or response.get('invocation') != invocation.id):
        raise RuntimeError('The running LMDash desktop uses an unrecognized control protocol.')
    return {} if operation == 'identity' and response.get('state') == 'starting' else response


def _identity(invocation: str, settings: Settings, build: str, index: str) -> dict:
    profile = _profile(settings)
    paths = tuple(path.resolve() for path in (profile.config_path.parent, profile.data, profile.state))
    evidence = [os.fsencode(path) for path in paths]
    # Legacy setup can create the config directory after boot. The catalog
    # and run-state directories, unlike config, are created before ready.
    for path in paths[1:]:
        try:
            info = path.stat()
            evidence.append(f'{info.st_dev}:{info.st_ino}'.encode('ascii'))
        except FileNotFoundError:
            evidence.append(b'missing')
    return {'v': 1, 'invocation': invocation, 'build_id': build, 'index': index,
            'profile': sha256(b'\0'.join(evidence)).hexdigest(), 'port': settings.port}


def _listener(port: int, invocation: Invocation) -> frozenset[str]:
    deadline = monotonic() + 0.5
    try:
        inodes = metadata.listener_inodes(port, deadline, exact_loopback=True)
        if inodes and not metadata.identified_holders(port, inodes, None, deadline,
                                                      identify=lambda pid, exe: pid.name == str(invocation.pid)):
            raise ValueError('foreign TCP listener')
        return inodes
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'Local port {port} is occupied or ownership could not be verified. No HTTP request was sent.') from exc


def open_dashboard(settings: Settings, *, browser: bool) -> None:
    build, index = _ui_identity()
    description = _fragment()
    owner = _unit(description=description, starting=True, may_reload=True)
    inactive = ('absent', 'stale', 'stopped')
    if owner in inactive and metadata.listener_inodes(settings.port, monotonic() + 0.5):
        # Another Open may have started the unit since the first snapshot.
        # Don't use the occupied port until that live invocation is verified.
        owner = _unit(description=description, starting=True, may_reload=True)
        if owner in inactive:
            raise RuntimeError(f'Local port {settings.port} is occupied. Close its owner or select a different dashboard port.')
    if owner in inactive:
        _check_manager_profile(settings)
        if owner in ('absent', 'stale'):
            _command(['daemon-reload'], timeout=15)
            if _fragment() != description:
                raise RuntimeError('LMDash was replaced while opening. Reopen once the installation completes.')
            owner = _unit(description=description, starting=True)  # Recheck for overrides before Start.
        if owner == 'stopped':
            _command(['start', UNIT], timeout=20)
        elif owner == 'absent':
            raise RuntimeError(f'The systemd user manager could not find the installed {UNIT}. Reinstall LMDash.')
    deadline = monotonic() + 15
    while monotonic() < deadline:
        owner = _unit(description=description, starting=True)
        if owner == 'starting':
            sleep(0.1)
            continue
        if not isinstance(owner, Invocation):
            break
        started = _process(owner)
        identity = _request(owner, 'identity')
        if identity:
            if (identity.get('build_id'), identity.get('index')) != (build, index):
                raise RuntimeError('Another LMDash package build is still running. Stop any managed model, then use Quit LMDash or /usr/bin/lmdash quit and reopen.')
            if identity != _identity(owner.id, settings, build, index):
                raise RuntimeError('The running packaged dashboard uses a different profile or port. Stop any managed model, then Quit LMDash and reopen from the same desktop environment.')
            inodes = _listener(settings.port, owner)
            if inodes:
                current = Settings.load()
                if (_fragment() != description or _ui_identity() != (build, index)
                        or _identity(owner.id, current, build, index) != identity
                        or _unit(description=description) != owner or _process(owner) != started
                        or _listener(settings.port, owner) != inodes):
                    raise RuntimeError('LMDash changed while opening. Quit LMDash and reopen with the intended profile.')
                url = f'http://127.0.0.1:{settings.port}'
                if browser:
                    result = subprocess.run(['/usr/bin/xdg-open', url], check=False, timeout=15,
                                            env=_desktop_env())
                    if result.returncode:
                        raise RuntimeError(f'Cannot open the browser. Open {url} manually.')
                else:
                    print(url)
                return
        sleep(0.1)
    raise RuntimeError(f'LMDash did not become ready. Check journalctl --user -u {UNIT}.')


def quit_dashboard() -> None:
    # This intentionally does not read current Settings or compare the current
    # release ID. It asks the exact running invocation about its own boot
    # profile, even if the admin has already replaced the package files.
    description = _fragment()
    owner = _unit(description=description, quitting=True)
    if owner in ('absent', 'stopped'):
        print('Packaged LMDash is not running.')
        return
    if not isinstance(owner, Invocation):
        raise RuntimeError('LMDash desktop is still stopping. Retry once it settles.')
    fd = os.pidfd_open(owner.pid)
    try:
        started = _process(owner, quitting=True)
        if _unit(description=description, quitting=True) != owner or _process(owner, quitting=True) != started:
            raise RuntimeError('The running LMDash desktop changed. No Quit request was sent.')
        response = _request(owner, 'quit')
        if response.get('state') == 'refused' and isinstance(response.get('detail'), str):
            raise RuntimeError(response['detail'])
        if response.get('state') != 'quitting':
            raise RuntimeError('The running LMDash desktop did not confirm Quit.')
        waiter = poll()
        waiter.register(fd, POLLIN)
        if not any(events & POLLIN for _, events in waiter.poll(15_000)):
            raise RuntimeError('LMDash accepted Quit but has not exited; do not update or remove it yet.')
        for _ in range(10):
            if _unit(description=description, quitting=True) in ('absent', 'stopped'):
                print('Packaged LMDash quit.')
                return
            sleep(0.1)
        raise RuntimeError('LMDash quit, but the user unit did not settle; check its status before updating.')
    finally:
        os.close(fd)


@contextmanager
def _control_socket(path: Path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as control:
        control.bind(str(path))  # Never replace a socket or link at this path.
        info = path.lstat()
        try:
            path.chmod(0o600)
            control.listen(8)
            yield control
        finally:
            try:
                if os.path.samestat(path.lstat(), info):
                    path.unlink()
            except FileNotFoundError:
                pass


async def _serve(server, tcp, control, identity, begin_shutdown):
    prefix = {'v': 1, 'invocation': identity['invocation']}

    async def handle(reader, writer):
        try:
            if _peer(writer.get_extra_info('socket'))[1] != os.geteuid():
                return
            raw = await asyncio.wait_for(reader.readline(), timeout=2)
            if not raw.endswith(b'\n') or len(raw) > _LIMIT:
                return
            request = json.loads(raw)
            if not isinstance(request, dict) or type(request.get('v')) is not int:
                return
            if request == {**prefix, 'operation': 'identity'} and not server.should_exit:
                response = identity if server.started else {**prefix, 'state': 'starting'}
            elif request == {**prefix, 'operation': 'quit'} and server.started:
                try:
                    await asyncio.to_thread(begin_shutdown)
                except (OSError, RuntimeError) as exc:
                    response = {**prefix, 'state': 'refused', 'detail': str(exc)[:500]}
                else:
                    # Once accepted, do not reopen the gate even if the client
                    # disconnects before receiving the response.
                    server.should_exit = True
                    response = {**prefix, 'state': 'quitting'}
            else:
                response = {**prefix, 'state': 'refused', 'detail': 'LMDash is starting or quitting. Retry once it settles.'}
            writer.write(json.dumps(response).encode() + b'\n')
            await asyncio.wait_for(writer.drain(), timeout=2)
        except (OSError, TimeoutError, ValueError):
            pass
        finally:
            writer.close()

    async with await asyncio.start_unix_server(handle, sock=control, limit=_LIMIT):
        await server.serve(sockets=[tcp])


def serve_systemd() -> None:
    from uvicorn import Config, Server

    from .__main__ import dashboard_app, dashboard_profile_lock

    description = _fragment()
    owner = _unit(description=description)
    if not isinstance(owner, Invocation) or owner.pid != os.getpid():
        raise RuntimeError(f'serve-systemd requires the owned {UNIT}. Use /usr/bin/lmdash serve for a foreground dashboard.')
    _process(owner)
    ui = load_ui()
    settings = Settings.load()
    with socket.socket() as tcp, _control_socket(_socket_path(owner.id)) as control:
        tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            tcp.bind(('127.0.0.1', settings.port))
        except OSError as exc:
            raise RuntimeError(f'Cannot bind the packaged dashboard to local port {settings.port}. Check for another dashboard or select an unused port.') from exc
        with dashboard_profile_lock(_profile(settings)):
            app, backend = dashboard_app(settings, deb=True, packaged_ui=ui)
            identity = _identity(owner.id, settings, ui.build, ui.index)
            server = Server(Config(app, host='127.0.0.1', port=settings.port, proxy_headers=False,
                                   server_header=False, access_log=False, timeout_graceful_shutdown=10))
            asyncio.run(_serve(server, tcp, control, identity, backend.runs.begin_shutdown))


def _desktop_env():
    return {k: v for k, v in (os.environ | {'PATH': os.defpath}).items()
            if k != 'BROWSER' and not k.startswith(('LD_', 'PYTHON'))}


def desktop_error(detail: str, *, dialog: bool) -> None:
    print(f'LMDash: {detail}', file=sys.stderr)
    if dialog:
        try:
            subprocess.run(['/usr/bin/zenity', '--error', '--title=LMDash', '--no-markup', f'--text={detail}'],
                           check=False, env=_desktop_env())
        except OSError:
            pass  # The CLI still returned the actionable diagnostic.
