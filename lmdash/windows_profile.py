"""Native LMDash storage on local NTFS. Not a boundary against the same account.

Never resolve a supplied path with pathlib before these checks. Open each
component without reparsing, relative to its held parent, and keep directory
handles open without delete sharing for as long as the caller uses the path.
"""

import ctypes as C
from hashlib import sha256
import os
import re
import secrets
import sys
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as W
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Iterator

from .settings import CHECKOUT, MAX_CONFIG_BYTES, ConfigChanged, FileSnapshot, ProfilePaths, UnsafeProfile


_DOS_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])', re.I)
_VOLUME_DEVICE = re.compile(r'\\Device\\HarddiskVolume[0-9]+', re.I)
_SYSTEM = 'S-1-5-18'
_ADMINS = 'S-1-5-32-544'

_READ_DATA, _WRITE_DATA, _TRAVERSE, _READ_ATTRIBUTES = 1, 2, 0x20, 0x80
_DELETE, _READ_CONTROL, _SYNCHRONIZE = 0x10000, 0x20000, 0x100000
_GENERIC_WRITE = 0x40000000
_SHARE_READ, _SHARE_WRITE, _SHARE_DELETE = 1, 2, 4
_OPEN, _CREATE, _OPEN_IF = 1, 2, 3  # NT dispositions, not Win32 CreateFile dispositions.
_LAUNCHER_LOG_EVENTS = {
    'dashboard_ready': b'Application startup complete',
    'dashboard_stopped': b'Application shutdown complete',
    'dashboard_failed': b'Installed dashboard failed. Reopen LMDash; if it still fails, reinstall.',
    'browser_failed': b'Could not open the default browser. Open http://127.0.0.1:7878/ manually.',
    'tray_failed': b'Could not open the Windows tray. Restart Explorer and reopen LMDash.',
    'engine_check_failed': b'The Windows CPU starter compatibility check failed.',
    'engine_dependency_failed': b'Engine dependency missing. Install or repair the Microsoft Visual C++ 2015-2022 x64 Redistributable.',
}
_MAX_LAUNCHER_LOG_BYTES = 256 * 1024


def validate_profile_path(path: str | os.PathLike[str]) -> None:
    """Check literal local path spelling before Path can collapse dots/separators."""
    _local_parts(path)


def _local_parts(path: str | os.PathLike[str]) -> tuple[str, ...]:
    value = os.fspath(path).replace('/', '\\')
    if re.match(r'^[A-Za-z]:\\', value):
        parts = value[3:].split('\\')
        if all(part and not part.endswith(('.', ' '))
               and not _DOS_DEVICE.fullmatch(part.split('.')[0].rstrip(' '))
               and not any(ord(c) < 32 or c in '<>:"|?*' for c in part) for part in parts):
            return (value[0].upper() + ':\\', *parts)
    raise UnsafeProfile('Expected an absolute local Windows file or directory path.')


class _UnicodeString(C.Structure):
    _fields_ = [('length', W.USHORT), ('maximum', W.USHORT), ('buffer', C.c_void_p)]


class _ObjectAttributes(C.Structure):
    _fields_ = [('size', W.ULONG), ('root', W.HANDLE), ('name', C.POINTER(_UnicodeString)),
                ('attributes', W.ULONG), ('security', C.c_void_p), ('qos', C.c_void_p)]


class _IoStatusBlock(C.Structure):
    _fields_ = [('status_or_pointer', C.c_void_p), ('information', C.c_size_t)]


class _FileInfo(C.Structure):
    _fields_ = [('attributes', W.DWORD), ('created', W.FILETIME), ('accessed', W.FILETIME),
                ('written', W.FILETIME), ('volume', W.DWORD), ('size_high', W.DWORD),
                ('size_low', W.DWORD), ('links', W.DWORD), ('index_high', W.DWORD), ('index_low', W.DWORD)]


class _Acl(C.Structure):
    _fields_ = [('revision', W.BYTE), ('reserved', W.BYTE), ('size', W.WORD),
                ('count', W.WORD), ('reserved2', W.WORD)]


class _Ace(C.Structure):
    _fields_ = [('kind', W.BYTE), ('flags', W.BYTE), ('size', W.WORD),
                ('mask', W.DWORD), ('sid_start', W.DWORD)]


class _RenameConfig(C.Structure):
    _fields_ = [('replace', W.BOOLEAN), ('root', W.HANDLE), ('length', W.ULONG),
                ('name', W.WCHAR * (len('config.toml') + 2))]


@lru_cache(maxsize=1)
def _apis():
    if sys.platform != 'win32':
        raise UnsafeProfile('This filesystem guard requires native Windows.')
    kernel, security, nt = (C.WinDLL(dll, use_last_error=True) for dll in ('kernel32', 'advapi32', 'ntdll'))
    handle, ptr, dword, boolean, string = W.HANDLE, C.c_void_p, W.DWORD, W.BOOL, W.LPCWSTR
    signatures = (
        (kernel, 'CloseHandle', boolean, handle),
        (kernel, 'LocalFree', ptr, ptr),
        (kernel, 'GetCurrentProcess', handle),
        (kernel, 'QueryDosDeviceW', dword, string, W.LPWSTR, dword),
        (kernel, 'GetVolumeInformationByHandleW', boolean, handle, ptr, dword, ptr, ptr, ptr, W.LPWSTR, dword),
        (kernel, 'GetFinalPathNameByHandleW', dword, handle, W.LPWSTR, dword, dword),
        (kernel, 'GetFileInformationByHandle', boolean, handle, C.POINTER(_FileInfo)),
        (kernel, 'GetFileType', dword, handle),
        (kernel, 'ReadFile', boolean, handle, ptr, dword, C.POINTER(dword), ptr),
        (kernel, 'WriteFile', boolean, handle, ptr, dword, C.POINTER(dword), ptr),
        (kernel, 'SetFilePointerEx', boolean, handle, C.c_int64, ptr, dword),
        (kernel, 'SetEndOfFile', boolean, handle),
        (kernel, 'FlushFileBuffers', boolean, handle),
        (kernel, 'SetFileInformationByHandle', boolean, handle, C.c_int, ptr, dword),
        (security, 'OpenProcessToken', boolean, handle, dword, C.POINTER(handle)),
        (security, 'GetTokenInformation', boolean, handle, C.c_int, ptr, dword, C.POINTER(dword)),
        (security, 'ConvertSidToStringSidW', boolean, ptr, C.POINTER(W.LPWSTR)),
        (security, 'ConvertStringSecurityDescriptorToSecurityDescriptorW', boolean,
         string, dword, C.POINTER(ptr), ptr),
        (security, 'GetSecurityInfo', dword, handle, C.c_int, dword, C.POINTER(ptr), ptr,
         C.POINTER(ptr), ptr, C.POINTER(ptr)),
        (security, 'GetSecurityDescriptorControl', boolean, ptr, C.POINTER(W.WORD), C.POINTER(dword)),
        (security, 'GetAce', boolean, ptr, dword, C.POINTER(ptr)),
        (nt, 'RtlNtStatusToDosError', dword, W.LONG),
        (nt, 'NtCreateFile', W.LONG, C.POINTER(handle), W.ULONG, C.POINTER(_ObjectAttributes),
         C.POINTER(_IoStatusBlock), ptr, W.ULONG, W.ULONG, W.ULONG, W.ULONG, ptr, W.ULONG),
        (nt, 'NtSetInformationFile', W.LONG, handle, C.POINTER(_IoStatusBlock), ptr, W.ULONG, C.c_int),
    )
    for dll, name, result, *args in signatures:
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
    return kernel, security, nt


def _win_error(code=None):
    if sys.platform != 'win32':
        return UnsafeProfile('This filesystem guard requires native Windows.')
    # WinDLL(use_last_error=True) keeps the call's error in ctypes' private copy.
    return C.WinError(C.get_last_error() if code is None else code)


def _check(result):
    if not result:
        raise _win_error()
    return result


def _check_nt(status):
    if status < 0:
        if status & 0xFFFFFFFF == 0xC000050B:  # STATUS_REPARSE_POINT_ENCOUNTERED
            raise UnsafeProfile('Reparse points are not allowed in a local Windows path.')
        raise _win_error(_apis()[2].RtlNtStatusToDosError(status))


@contextmanager
def _open(name, *, parent=None, access=0, share=_SHARE_READ | _SHARE_WRITE,
          disposition=_OPEN, mkdir=False, descriptor=None):
    kernel, _, nt = _apis()
    encoded = name.encode('utf-16-le', errors='surrogatepass')
    if len(encoded) > 65534:
        raise UnsafeProfile('Windows path component is too long.')
    buf = C.create_string_buffer(encoded)
    path = _UnicodeString(len(encoded), len(encoded), C.addressof(buf))
    # OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE. Relative opens cannot be redirected
    # by replacing an ancestor name or by remapping the original drive letter.
    attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(path), 0x1040, descriptor, None)
    handle, status = W.HANDLE(), _IoStatusBlock()
    # FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT | optional FILE_DIRECTORY_FILE
    options = 0x200020 | int(mkdir)
    _check_nt(nt.NtCreateFile(C.byref(handle), access | _READ_ATTRIBUTES | _SYNCHRONIZE,
                             C.byref(attrs), C.byref(status), None, 0x80, share, disposition, options, None, 0))
    try:
        yield handle
    finally:
        kernel.CloseHandle(handle)


def _file_info(handle, expected_name=None, *, directory=False):
    kernel, _, _ = _apis()
    info = _FileInfo()
    _check(kernel.GetFileInformationByHandle(handle, C.byref(info)))
    if (kernel.GetFileType(handle) != 1 or info.attributes & 0x400  # DISK, false if REPARSE_POINT
            or bool(info.attributes & 0x10) != directory or (not directory and info.links != 1)):
        raise UnsafeProfile('Expected an unaliased regular NTFS directory or file.')
    if expected_name is not None:
        name = C.create_unicode_buffer(4096)
        size = _check(kernel.GetFinalPathNameByHandleW(handle, name, len(name), 2))  # normalized, VOLUME_NAME_NT
        if size >= len(name):
            name = C.create_unicode_buffer(size + 1)
            size = _check(kernel.GetFinalPathNameByHandleW(handle, name, len(name), 2))
        if size >= len(name) or name.value != expected_name:
            raise UnsafeProfile('Use the exact Windows path, not a normalized name alias.')
    return info


def _volume(stack, drive):
    kernel, _, _ = _apis()
    # Query the drive mapping, not the supplied file. Reject SMB, SUBST, devices,
    # and UNC before any attempt to open the target path or its ancestors.
    target = C.create_unicode_buffer(32768)
    _check(kernel.QueryDosDeviceW(drive[:2], target, len(target)))
    if not _VOLUME_DEVICE.fullmatch(target.value):
        raise UnsafeProfile('Windows paths must use a direct local NTFS drive.')
    device = target.value
    root = stack.enter_context(_open(device + '\\', access=_TRAVERSE))
    _file_info(root, directory=True)
    fs = C.create_unicode_buffer(32)
    _check(kernel.GetVolumeInformationByHandleW(root, None, 0, None, None, None, fs, len(fs)))
    if fs.value != 'NTFS':
        raise UnsafeProfile('Windows paths must use a local NTFS volume.')
    return root, device


def _sid_string(sid):
    kernel, security, _ = _apis()
    text = W.LPWSTR()
    _check(security.ConvertSidToStringSidW(sid, C.byref(text)))
    try:
        return text.value
    finally:
        kernel.LocalFree(C.cast(text, C.c_void_p))


def _user_sid(process=None):
    kernel, security, _ = _apis()
    token, size = W.HANDLE(), W.DWORD()
    _check(security.OpenProcessToken(process if process is not None else kernel.GetCurrentProcess(), 0x0008, C.byref(token)))  # TOKEN_QUERY
    try:
        security.GetTokenInformation(token, 1, None, 0, C.byref(size))  # TokenUser
        if not size.value:
            raise _win_error()
        data = C.create_string_buffer(size.value)
        _check(security.GetTokenInformation(token, 1, data, size, C.byref(size)))
        return _sid_string(C.cast(data, C.POINTER(C.c_void_p))[0])
    finally:
        kernel.CloseHandle(token)


@contextmanager
def _private_descriptor(sid, *, directory=False):
    kernel, security, _ = _apis()
    flags = 'OICI' if directory else ''  # Inherit onto directories and files (including SQLite sidecars).
    sddl = f'O:{sid}D:P' + ''.join(f'(A;{flags};FA;;;{who})' for who in dict.fromkeys((sid, _SYSTEM, _ADMINS)))
    descriptor = C.c_void_p()
    _check(security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, C.byref(descriptor), None))
    try:
        yield descriptor
    finally:
        kernel.LocalFree(descriptor)


def _check_acl(handle, sid, *, directory=False, inherited=False):
    kernel, security, _ = _apis()
    owner, acl, descriptor = (C.c_void_p() for _ in range(3))
    # SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
    error = security.GetSecurityInfo(handle, 1, 5, C.byref(owner), None, C.byref(acl), None, C.byref(descriptor))
    if error:
        raise _win_error(error)
    try:
        message = 'Expected a private Windows ACL for the current user.'
        allowed = {sid, _SYSTEM, _ADMINS}
        # Files created by SQLite or logging use the token's default owner,
        # which can be Administrators on an elevated token.
        owners = allowed if inherited else {sid}
        if not owner or not acl or _sid_string(owner) not in owners:
            raise UnsafeProfile(message)
        control, revision = W.WORD(), W.DWORD()
        _check(security.GetSecurityDescriptorControl(descriptor, C.byref(control), C.byref(revision)))
        if not inherited and not control.value & 0x1000:  # SE_DACL_PROTECTED
            raise UnsafeProfile(message)
        seen = set()
        flags = (0x03,) if directory else (0, 0x10) if inherited else (0,)
        for index in range(C.cast(acl, C.POINTER(_Acl)).contents.count):
            ace_ptr = C.c_void_p()
            _check(security.GetAce(acl, index, C.byref(ace_ptr)))
            ace = C.cast(ace_ptr, C.POINTER(_Ace)).contents
            if ace.kind != 0 or ace.flags not in flags or ace.mask != 0x001F01FF:  # allow, FILE_ALL_ACCESS
                raise UnsafeProfile(message)
            who = _sid_string(C.addressof(ace) + _Ace.sid_start.offset)
            if who not in allowed or who in seen:
                raise UnsafeProfile(message)
            seen.add(who)
        if sid not in seen:
            raise UnsafeProfile(message)
    finally:
        kernel.LocalFree(descriptor)


def _directories(stack, drive, parts, *, private_from=None, sid=None, descriptor=None):
    parent, native = _volume(stack, drive)
    for index, part in enumerate(parts):
        native += '\\' + part
        private = private_from is not None and index >= private_from
        parent = stack.enter_context(_open(part, parent=parent, access=_TRAVERSE | (_READ_CONTROL if private else 0),
                                          disposition=_OPEN_IF if private else _OPEN,
                                          mkdir=private, descriptor=descriptor if private else None))
        _file_info(parent, native, directory=True)
        if private:
            _check_acl(parent, sid, directory=True)
    return parent, native


@contextmanager
def hold_local_directory(path: str | Path) -> Iterator[Path]:
    drive, *parts = _local_parts(path)
    with ExitStack() as stack:
        _directories(stack, drive, parts)
        yield Path(drive, *parts)


@contextmanager
def hold_local_file(path: str | Path) -> Iterator[Path]:
    """Hold a non-reparse, single-link local NTFS file for separate read access.

    Accepts external files without enforcing LMDash ACLs. Use the yielded path
    directly, without running it through a resolver, and finish reads in scope.
    """
    with hold_local_file_identity(path) as (guarded, _signature):
        yield guarded


@contextmanager
def hold_local_file_identity(path: str | Path) -> Iterator[tuple[Path, tuple]]:
    """Couple the guarded literal NTFS path to the identity of its open handle."""
    _apis()
    drive, *parts = _local_parts(path)
    with ExitStack() as stack:
        parent, native = _directories(stack, drive, parts[:-1])
        handle = stack.enter_context(_open(parts[-1], parent=parent, access=_READ_DATA, share=_SHARE_READ))
        info = _file_info(handle, native + '\\' + parts[-1])
        yield Path(drive, *parts), _identity(info)


# The Windows GGUF reader supplies the file type and parses the guarded bytes.
open_local_gguf = hold_local_file


def _identity(info):
    return (info.volume, info.index_high, info.index_low, info.created.dwHighDateTime, info.created.dwLowDateTime,
            info.written.dwHighDateTime, info.written.dwLowDateTime, info.size_high, info.size_low,
            info.attributes, info.links)


@contextmanager
def hold_strata_config(state: Path, data: bytes):
    """Publish only beneath the held private state directory; never replace a file."""
    if len(data) > 1024 * 1024:
        raise ValueError('Strata config exceeds the supported size.')
    kernel, _, _ = _apis()
    drive, *parts = _local_parts(state)
    sid = _user_sid()
    name = 'strata-' + sha256(data).hexdigest() + '.json'
    with ExitStack() as stack:
        parent, native = _directories(stack, drive, parts[:-1])
        directory = stack.enter_context(_open(parts[-1], parent=parent, access=_TRAVERSE | _READ_CONTROL, mkdir=True))
        native += '\\' + parts[-1]
        _file_info(directory, native, directory=True)
        _check_acl(directory, sid, directory=True)
        expected = native + '\\' + name
        with _private_descriptor(sid) as acl:
            try:
                with _open(name, parent=directory, access=_GENERIC_WRITE | _READ_CONTROL,
                           share=0, disposition=_CREATE, descriptor=acl) as new:
                    _file_info(new, expected)
                    _check_acl(new, sid)
                    count = W.DWORD()
                    _check(kernel.WriteFile(new, data, len(data), C.byref(count), None))
                    if count.value != len(data):
                        raise OSError('Incomplete private Strata configuration.')
                    _check(kernel.FlushFileBuffers(new))
            except FileExistsError:
                pass
        with _open(name, parent=directory, access=_READ_DATA | _READ_CONTROL, share=_SHARE_READ) as handle:
            info = _file_info(handle, expected)
            _check_acl(handle, sid)
            raw, count = C.create_string_buffer(len(data) + 1), W.DWORD()
            _check(kernel.ReadFile(handle, raw, len(raw), C.byref(count), None))
            if raw.raw[:count.value] != data:
                raise ValueError('Private Strata configuration changed. Review the profile again.')
            yield state / name, _identity(info)


class _Profile:
    def __init__(self, root, directory, native, children, sid):
        self.root = root
        self.paths = ProfilePaths(root / 'config.toml', root / 'data', root / 'state')
        self.log_dir = root / 'logs'
        self._directory, self._native, self._children, self._sid = directory, native, children, sid
        self._mutex, self._active = Lock(), True

    def _require_active(self):
        if not self._active:
            raise UnsafeProfile('The Windows profile is no longer held.')

    @contextmanager
    def _config(self, *, for_update=False):
        with ExitStack() as stack:
            try:
                handle = stack.enter_context(_open('config.toml', parent=self._directory, share=_SHARE_READ,
                                                   access=_READ_DATA | _READ_CONTROL | (_DELETE if for_update else 0)))
            except FileNotFoundError:
                yield None
                return
            info = _file_info(handle, self._native + r'\config.toml')
            _check_acl(handle, self._sid)
            if info.size_high or info.size_low > MAX_CONFIG_BYTES:
                raise UnsafeProfile('Configuration file exceeds the supported size.')
            raw, size = C.create_string_buffer(MAX_CONFIG_BYTES + 1), W.DWORD()
            _check(_apis()[0].ReadFile(handle, raw, len(raw), C.byref(size), None))
            identity = _identity(info)
            if size.value != info.size_low or identity != _identity(_file_info(handle)):
                raise ConfigChanged('Configuration changed during read.')
            yield FileSnapshot(raw.raw[:size.value], identity)

    def read_config(self) -> FileSnapshot | None:
        with self._mutex:
            self._require_active()
            with self._config() as snapshot:
                return snapshot

    def publish_config(self, raw: bytes, *, expected: FileSnapshot | None = None) -> None:
        if len(raw) > MAX_CONFIG_BYTES:
            raise UnsafeProfile('Configuration file exceeds the supported size.')
        kernel, _, nt = _apis()
        with self._mutex, _private_descriptor(self._sid) as acl:
            self._require_active()
            name = f'.config-{secrets.token_hex(16)}.tmp'
            with _open(name, parent=self._directory, access=_GENERIC_WRITE | _DELETE, share=0,
                       disposition=_CREATE, descriptor=acl) as pending:
                published = False
                try:
                    _file_info(pending, self._native + '\\' + name)
                    _check_acl(pending, self._sid)
                    count = W.DWORD()
                    _check(kernel.WriteFile(pending, raw, len(raw), C.byref(count), None))
                    if count.value != len(raw):
                        raise OSError('Could not write the complete Windows config.')
                    _check(kernel.FlushFileBuffers(pending))
                    with self._config(for_update=expected is not None) as current:
                        if current != expected:
                            raise ConfigChanged('Configuration changed before publication.')
                    # Non-POSIX NTFS rename will not replace an open destination.
                    # The dashboard lock guards the close-to-rename interval against
                    # cooperating writers; this is not CAS against the same account.
                    rename = _RenameConfig(expected is not None, None, len(b'config.toml') * 2, 'config.toml')
                    status = nt.NtSetInformationFile(pending, C.byref(_IoStatusBlock()),
                                                     C.byref(rename), C.sizeof(rename), 10)  # FileRenameInformation
                    try:
                        _check_nt(status)
                    except FileExistsError as exc:
                        raise ConfigChanged('Configuration appeared before publication.') from exc
                    published = True
                finally:
                    if not published:
                        delete = W.BOOL(True)
                        _check(kernel.SetFileInformationByHandle(pending, 4, C.byref(delete), C.sizeof(delete)))

    def check_catalog(self) -> None:
        """Validate existing SQLite files without keeping handles SQLite needs to delete."""
        self._check_children('data', ('library.sqlite3' + s for s in ('', '-journal', '-wal', '-shm')))

    def check_logs(self) -> None:
        """Validate the existing current/rotated dashboard logs, if present."""
        self._check_children('logs', ('dashboard.log', 'dashboard.log.1'))

    def log_launcher_event(self, event: str) -> None:
        if event not in _LAUNCHER_LOG_EVENTS:
            raise ValueError('Unknown launcher log event')
        line = _LAUNCHER_LOG_EVENTS[event] + b'\n'
        # The profile mutex serializes launcher/UI/ASGI callers. Open relative
        # to the held logs directory and validate the exact handle before any
        # write. Never follow a reparse point, accept a hard link, or dump an
        # exception, request, path, prompt or child stdout to this file.
        try:
            kernel, _, _ = _apis()
            with self._mutex, _private_descriptor(self._sid) as acl:
                self._require_active()
                with _open('dashboard.log', parent=self._children['logs'], access=_GENERIC_WRITE | _READ_CONTROL,
                           share=_SHARE_READ, disposition=_OPEN_IF, descriptor=acl) as handle:
                    info = _file_info(handle, self._native + r'\logs\dashboard.log')
                    _check_acl(handle, self._sid, inherited=True)
                    if info.size_high or info.size_low + len(line) > _MAX_LAUNCHER_LOG_BYTES:
                        _check(kernel.SetFilePointerEx(handle, 0, None, 0))  # FILE_BEGIN
                        _check(kernel.SetEndOfFile(handle))
                    else:
                        _check(kernel.SetFilePointerEx(handle, 0, None, 2))  # FILE_END
                    size = W.DWORD()
                    _check(kernel.WriteFile(handle, line, len(line), C.byref(size), None))
                    if size.value == len(line):
                        _check(kernel.FlushFileBuffers(handle))
        except OSError:
            # Do not fall back to a different destination or break Quit if a
            # viewer or an unsafe object prevents writing this diagnostic.
            pass

    def _check_children(self, child, names):
        with self._mutex:
            self._require_active()
            for name in names:
                with ExitStack() as stack:
                    try:
                        handle = stack.enter_context(_open(name, parent=self._children[child], access=_READ_CONTROL,
                                                           share=_SHARE_READ | _SHARE_WRITE | _SHARE_DELETE))
                    except FileNotFoundError:
                        continue
                    _file_info(handle, f'{self._native}\\{child}\\{name}')
                    _check_acl(handle, self._sid, inherited=True)


@contextmanager
def open_profile(root: str | Path | None = None) -> Iterator[_Profile]:
    """Open a private NTFS profile and hold its exclusive dashboard lock.

    An override needs an existing parent; create only the profile and its own
    directories. Default: %LOCALAPPDATA%\\LMDash\\Profile. Use the on-disk case
    for directory names; reparse points and path aliases are not supported.
    Existing profile objects must already have safe ACLs; we never rewrite them.
    """
    _apis()
    if root is None:
        base = os.environ.get('LOCALAPPDATA', '')
        drive, *parts = _local_parts(base)
        private_from = len(parts)
        parts.extend(('LMDash', 'Profile'))
    else:
        drive, *parts = _local_parts(root)
        private_from = len(parts) - 1
    root = Path(drive, *parts)
    if root.is_relative_to(CHECKOUT) or CHECKOUT.is_relative_to(root):
        raise UnsafeProfile('The Windows profile must be separate from the LMDash app directory.')
    sid = _user_sid()
    with ExitStack() as stack, _private_descriptor(sid, directory=True) as dir_acl:
        directory, native = _directories(stack, drive, parts, private_from=private_from, sid=sid, descriptor=dir_acl)
        with _private_descriptor(sid) as file_acl:
            try:
                lock = stack.enter_context(_open('dashboard.lock', parent=directory,
                                                 access=_READ_DATA | _WRITE_DATA | _READ_CONTROL,
                                                 share=0, disposition=_OPEN_IF, descriptor=file_acl))
            except OSError as exc:
                if getattr(exc, 'winerror', None) in (32, 33):
                    raise UnsafeProfile('The Windows dashboard lock is already held for this profile.') from exc
                raise
        _file_info(lock, native + r'\dashboard.lock')
        _check_acl(lock, sid)
        children = {}
        for child in ('data', 'state', 'logs'):
            handle = stack.enter_context(_open(child, parent=directory, access=_TRAVERSE | _READ_CONTROL,
                                               disposition=_OPEN_IF, mkdir=True, descriptor=dir_acl))
            _file_info(handle, native + '\\' + child, directory=True)
            _check_acl(handle, sid, directory=True)
            children[child] = handle
        profile = _Profile(root, directory, native, children, sid)
        profile.check_logs()
        try:
            yield profile
        finally:
            with profile._mutex:
                profile._active = False
