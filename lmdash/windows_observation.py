"""Explicit, peer-checked local connections. Metadata is never control authority."""

import ctypes as C
from dataclasses import dataclass
import os
from pathlib import Path, PureWindowsPath
import socket

from . import windows_process as win
from .endpoints import ListenerKind, LoopbackEndpoint, probe_models
from .integration_metadata import _probe_integration, integration_issue
from .settings import PUBLIC_SERVICES, ReservationBusy
from .windows_profile import _user_sid, _UnicodeString


_IMAGES = {'llm': ('llama-server.exe', 'ollama.exe'), 'comfyui': ('comfyui.exe',),
           'kokoro': ('kokoro_server.exe',), 'parakeet': ('hermes_parakeet_server.exe',)}


def script_service(argv):
    from .windows_profile import hold_local_directory, hold_local_file

    args = argv[1:]
    while args and args[0] in ('-s', '-u', '-B', '-E', '-I'):
        args = args[1:]
    if not args or not Path(args[0]).is_absolute():
        return None
    with hold_local_file(args[0]) as script:
        if script.name == 'main.py' and script.parent.name.casefold() == 'comfyui':
            with hold_local_file(script.parent / 'server.py'), hold_local_directory(script.parent / 'comfy'):
                return 'comfyui'
        return {'kokoro_server.py': 'kokoro', 'hermes_parakeet_server.py': 'parakeet'}.get(script.name)


def _script(process):
    # ProcessCommandLineInformation; no remote memory reads or command logging.
    nt = C.WinDLL('ntdll', winmode=0x800)
    raw = C.create_string_buffer(65536 + C.sizeof(_UnicodeString))
    if nt.NtQueryInformationProcess(C.c_void_p(process), 60, raw, len(raw), None):
        return None
    text = _UnicodeString.from_buffer(raw)
    if (not text.buffer or not text.length or text.length % 2 or text.buffer < C.addressof(raw)
            or text.buffer + text.length > C.addressof(raw) + len(raw)):
        return None
    command = C.wstring_at(text.buffer, text.length // 2)
    if '\0' in command:
        return None
    shell = C.WinDLL('shell32', winmode=0x800)
    parse = win._bind(shell, 'CommandLineToArgvW', C.POINTER(C.c_wchar_p), C.c_wchar_p, C.POINTER(C.c_int))
    count = C.c_int()
    argv = parse(command, C.byref(count))
    if not argv:
        return None
    try:
        return script_service(argv[:count.value])
    finally:
        C.WinDLL('kernel32', winmode=0x800).LocalFree(C.cast(argv, C.c_void_p))


@dataclass(frozen=True)
class Identity:
    pid: int
    creation: int
    image: str
    script: str | None = None


def _identity(pid):
    api = win._api()
    process = win._check(api.OpenProcess(0x101000, False, pid), 'OpenProcess')  # query limited + synchronize
    try:
        if _user_sid(process) != _user_sid() or api.GetProcessId(process) != pid:
            return None
        name = C.create_unicode_buffer(32768)
        size = win.DWORD(len(name))
        win._check(api.QueryFullProcessImageNameW(process, 0, name, C.byref(size)), 'QueryFullProcessImageNameW')
        image = PureWindowsPath(name.value).name.casefold()
        creation = api.creation_time(process)
        if creation and not api.wait(process):
            return Identity(pid, creation, image, _script(process) if image in ('python.exe', 'pythonw.exe') else None)
    finally:
        api.CloseHandle(process)
    return None


def _peer_matches(sock, identity):
    return win.peer_matches(sock, identity.pid, lambda: _identity(identity.pid) == identity)


def listener(port, service):
    try:
        # The native provider yields each row once. Both uniqueness checks
        # must see the same snapshot, not an exhausted TCP table iterator.
        rows = [r for r in win._tcp_table(socket.AF_INET) if r.local[1] == port]
        other = [r for r in win._tcp_table(socket.AF_INET6) if r.local[1] == port]
        [row] = [r for r in rows if r.state == win._LISTEN and r.local[1] == port]
        if (row.pid in (0, 4, os.getpid()) or not win._owns_listener(rows, other, port, row.pid)
                or any(r.state == win._LISTEN and r.local[1] == port for r in other)):
            return None
        identity = _identity(row.pid)
        if identity and (identity.image in _IMAGES[service] or identity.script == service):
            return identity
    except (OSError, ValueError):
        pass
    return None


def _unchecked(port, reason='endpoint_configured_not_checked'):
    return dict(port=port, state='skipped', verified=False, model_ids=[], reason=reason)


class Connections:
    def __init__(self, config, runs):
        self.config = config
        self.runs = runs
        self.tested = {}
        self.checked = {}

    @staticmethod
    def _key(service):
        return 'observe_llm_port' if service == 'llm' else f'{service}_port'

    def _evidence(self, service, port):
        previous = self.checked.get(service)
        if previous and previous[0] == port:
            if previous[1] == listener(port, service):
                return previous[2]
            if self.checked.get(service) is previous:
                self.checked.pop(service, None)
        return None

    def observation(self):
        port = self.config.settings.observe_llm_port
        if port is None:
            return None
        try:
            self.config.require_current()
        except (OSError, RuntimeError):
            return _unchecked(port, 'config_changed')
        return self._evidence('llm', port) or _unchecked(port)

    def services(self):
        try:
            return self.runs.setup_operation(self.rows)
        except ReservationBusy:
            raise
        except RuntimeError:
            return None

    def rows(self):
        self.config.require_current()
        rows = []
        for service in PUBLIC_SERVICES:
            if port := self.config.settings.integration_port(service):
                if service == 'comfyui' and self.runs.comfy:
                    rows.append(self.runs.comfy.row(self.config.snapshot))
                    continue
                if service == 'comfyui' and self.config.managed_service():
                    rows.append(integration_issue(service, port, 'native_runtime_required', mode='managed'))
                    continue
                row = self._evidence(service, port)
                rows.append(row or integration_issue(service, port, 'endpoint_configured_not_checked', mode='observed'))
        return rows

    def disconnect(self, service, port):
        def remove():
            if service == 'comfyui' and self.config.managed_service():
                raise RuntimeError('Managed ComfyUI cannot be disconnected from the browser.')
            key = self._key(service)
            if getattr(self.config.settings, key) != port:
                raise RuntimeError('Saved port changed. Refresh before disconnecting.')
            self.config.update(**{key: None})
            self.checked.pop(service, None)
            self.tested.pop(service, None)
            return {'disconnected': port}
        return self.runs.setup_operation(remove)

    def check(self, service, port, save):
        return self.runs.setup_operation(lambda: self._check(service, port, save))

    def _check(self, service, port, save):
        self.config.require_current()
        settings = self.config.settings
        if service == 'comfyui' and self.config.managed_service():
            return integration_issue(service, port, 'managed_port_change')
        endpoint = LoopbackEndpoint(port)
        llm = service == 'llm'
        key = self._key(service)
        reserved = (settings.port, *settings.integration_ports()) if llm else settings.integration_conflicts(service)
        if port in reserved or self.runs.claims(port):
            return (_unchecked(port, 'port_conflicts_with_config') if llm else
                    integration_issue(service, port, 'port_conflicts_with_config'))
        identity = listener(port, service)
        if identity and self.runs.owns_pid(identity.pid):
            identity = None
        earlier = self.tested.pop(service, None)
        if save and (not identity or earlier != (port, identity)):
            raise RuntimeError('Listener changed or not tested. Test the connection again.')
        if getattr(settings, key) == port:
            self.checked.pop(service, None)
        if not identity:
            return (_unchecked(port, 'unidentified_listener') if llm else
                    integration_issue(service, port, 'unidentified_listener'))

        def connected(sock):
            if listener(port, service) != identity or not _peer_matches(sock, identity):
                raise OSError('Listener changed before request.')

        if llm:
            result = probe_models(endpoint, listener=ListenerKind.RUNNING_SERVER, connected=connected)
            row = dict(port=port, state=result.state.value, reason=result.reason.value,
                       model_ids=list(result.model_ids), verified=result.connection_verified)
        else:
            row = _probe_integration(service, endpoint, ListenerKind.RUNNING_SERVER,
                                     pids={identity.pid}, connected=connected)
        if row['state'] not in ('reachable', 'running'):
            return row
        self.config.require_current()
        if listener(port, service) != identity:
            raise RuntimeError('Listener changed during check. Test again.')
        if save:
            settings = self.config.update(**{key: port})
        else:
            self.tested[service] = (port, identity)
        if getattr(settings, key) == port:
            self.checked[service] = (port, identity, row)
        return row
