"""Process authority for verified Windows engines (Windows 11).

Only launch verified engines or locally authorized service recipes. This layer does not
verify binaries or authorize runs; it does not adopt processes from history.
TCP attribution is a bounded Windows table snapshot, not authentication or an
atomic socket handoff. Check the connected client socket *before* sending bytes.
"""

from collections import deque
from contextlib import contextmanager, ExitStack
import ctypes as C
from dataclasses import dataclass
from functools import lru_cache
import ipaddress
import math
from pathlib import Path, PureWindowsPath
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time

from .windows_vulkan import DRAFT_LOADING, _FATAL


# Windows LLP64 / fixed-width types (including when imported for Linux tests).
DWORD = C.c_uint32
BOOL = C.c_int32
HANDLE = C.c_void_p
WORD = C.c_uint16
SIZE_T = C.c_size_t
_PTR = C.c_void_p
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_STOP_SECONDS = 5.0
_CREATE_SUSPENDED = 0x4
_CREATE_UNICODE_ENVIRONMENT = 0x400
_EXTENDED_STARTUPINFO_PRESENT = 0x80000
_CREATE_NO_WINDOW = 0x08000000
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800
_STARTF_USESTDHANDLES = 0x100
_HANDLE_FLAG_INHERIT = 1
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ_WRITE = 3
_OPEN_EXISTING = 3
_INVALID_HANDLE = HANDLE(-1).value
_PIPE_CLOSED = (109, 233)  # ERROR_BROKEN_PIPE, ERROR_PIPE_NOT_CONNECTED
_PROBE_OUTPUT_BYTES = 256 * 1024
_OUTPUT_CHUNK_BYTES = 16 * 1024
_OUTPUT_LINE_BYTES = 4 * 1024
_OUTPUT_DRAIN_BYTES = 256 * 1024
_LOG_LINES = 200
_STARTUP_LINES = 64
_STATUS_DLL_NOT_FOUND = 0xC0000135
_VC_RUNTIME_HELP = ('The Windows engine could not find a required DLL. Install or repair the '
                    'Microsoft Visual C++ 2015–2022 x64 Redistributable, then verify the engine again.')
_frozen_dll_cookie = None  # Retain the explicit, process-only Python DLL directory.


class _StartupInfo(C.Structure):
    _fields_ = [
        ("cb", DWORD), ("lpReserved", C.c_wchar_p), ("lpDesktop", C.c_wchar_p),
        ("lpTitle", C.c_wchar_p), ("dwX", DWORD), ("dwY", DWORD), ("dwXSize", DWORD),
        ("dwYSize", DWORD), ("dwXCountChars", DWORD), ("dwYCountChars", DWORD),
        ("dwFillAttribute", DWORD), ("dwFlags", DWORD), ("wShowWindow", WORD),
        ("cbReserved2", WORD), ("lpReserved2", _PTR), ("hStdInput", HANDLE),
        ("hStdOutput", HANDLE), ("hStdError", HANDLE),
    ]


class _StartupInfoEx(C.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", _PTR)]


class _ProcessInfo(C.Structure):
    _fields_ = [("hProcess", HANDLE), ("hThread", HANDLE), ("pid", DWORD), ("tid", DWORD)]


class _BasicLimits(C.Structure):
    _fields_ = [
        ("per_process_time", C.c_int64), ("per_job_time", C.c_int64), ("flags", DWORD),
        ("min_working_set", SIZE_T), ("max_working_set", SIZE_T), ("active_limit", DWORD),
        ("affinity", SIZE_T), ("priority", DWORD), ("scheduling_class", DWORD),
    ]


class _ExtendedLimits(C.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io_counters", C.c_uint64 * 6),
        ("process_memory", SIZE_T), ("job_memory", SIZE_T),
        ("peak_process_memory", SIZE_T), ("peak_job_memory", SIZE_T),
    ]


class _BasicAccounting(C.Structure):
    _fields_ = [
        ("total_user", C.c_int64), ("total_kernel", C.c_int64),
        ("period_user", C.c_int64), ("period_kernel", C.c_int64),
        ("faults", DWORD), ("total", DWORD), ("active", DWORD), ("terminated", DWORD),
    ]


class _FileTime(C.Structure):
    _fields_ = [("low", DWORD), ("high", DWORD)]


class _SecurityAttributes(C.Structure):
    _fields_ = [("length", DWORD), ("descriptor", _PTR), ("inherit", BOOL)]


def _command(argv: tuple[str, ...], cwd: Path) -> tuple[str, str, str]:
    if not isinstance(argv, tuple) or not argv or any(not isinstance(a, str) or "\0" in a for a in argv):
        raise ValueError("Expected a nonempty tuple of literal Windows arguments")
    image = PureWindowsPath(argv[0])
    directory = PureWindowsPath(cwd)
    # No relative/drive-relative, UNC, device namespaces, alternate streams,
    # dot-dot, or Win32 trimming aliases. Caller validates the real directory.
    for path in (image, directory):
        if (not path.is_absolute() or len(path.drive) != 2 or not path.drive[0].isascii()
                or not path.drive[0].isalpha() or any(
                    not part or part.endswith((".", " ")) or any(c in '<>:"|?*' or ord(c) < 32 for c in part)
                    for part in path.parts[1:]
                )):
            raise ValueError("Expected a fully qualified local Windows path")
    # PureWindowsPath equality is case insensitive, but NTFS directories
    # can opt into case sensitivity. Match the verified directory literally.
    if image.suffix.lower() != ".exe" or image.parent.parts != directory.parts:
        raise ValueError("Windows executable must be an .exe in the verified working directory")
    command = subprocess.list2cmdline(argv)
    if len(command.encode("utf-16-le")) // 2 >= 32767:
        raise ValueError("Windows command line exceeds the UTF-16 limit")
    return argv[0], command, str(cwd)


def _environment(windows_dir: str, system_dir: str) -> str:
    # Explicit Unicode block, sorted case-insensitively; no ambient PATH,
    # search override, PYTHON*, engine settings, or parent credentials.
    return f"PATH={system_dir}\0SystemRoot={windows_dir}\0WINDIR={windows_dir}\0\0"


def _error(operation: str, code: int | None = None) -> OSError:
    if code is None:
        code = C.get_last_error()
    return OSError(code, f"{operation} failed (Win32 {code})", None, code)


def _check(result, operation):
    if not result:
        raise _error(operation)
    return result


def _bind(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = arguments
    return fn


class _Win32:
    def __init__(self):
        kernel = C.WinDLL("kernel32", use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
        for name, result, *args in (
            ("CreateJobObjectW", HANDLE, _PTR, C.c_wchar_p),
            ("SetInformationJobObject", BOOL, HANDLE, DWORD, _PTR, DWORD),
            ("QueryInformationJobObject", BOOL, HANDLE, DWORD, _PTR, DWORD, C.POINTER(DWORD)),
            ("IsProcessInJob", BOOL, HANDLE, HANDLE, C.POINTER(BOOL)),
            ("InitializeProcThreadAttributeList", BOOL, _PTR, DWORD, DWORD, C.POINTER(SIZE_T)),
            ("UpdateProcThreadAttribute", BOOL, _PTR, DWORD, SIZE_T, _PTR, SIZE_T, _PTR, _PTR),
            ("DeleteProcThreadAttributeList", None, _PTR),
            ("CreateProcessW", BOOL, C.c_wchar_p, C.POINTER(C.c_wchar), _PTR, _PTR, BOOL, DWORD,
             _PTR, C.c_wchar_p, C.POINTER(_StartupInfoEx), C.POINTER(_ProcessInfo)),
            ("OpenProcess", HANDLE, DWORD, BOOL, DWORD),
            ("QueryFullProcessImageNameW", BOOL, HANDLE, DWORD, C.POINTER(C.c_wchar), C.POINTER(DWORD)),
            ("GetProcessId", DWORD, HANDLE),
            ("GetProcessTimes", BOOL, HANDLE, *(C.POINTER(_FileTime),) * 4),
            ("ResumeThread", DWORD, HANDLE),
            ("WaitForSingleObject", DWORD, HANDLE, DWORD),
            ("TerminateProcess", BOOL, HANDLE, DWORD),
            ("TerminateJobObject", BOOL, HANDLE, DWORD),
            ("CloseHandle", BOOL, HANDLE),
            ("SetDllDirectoryW", BOOL, C.c_wchar_p),
            ("GetDllDirectoryW", DWORD, DWORD, C.POINTER(C.c_wchar)),
            ("GetErrorMode", DWORD),
            ("SetErrorMode", DWORD, DWORD),
            ("GetSystemWindowsDirectoryW", DWORD, C.POINTER(C.c_wchar), DWORD),
            ("GetSystemDirectoryW", DWORD, C.POINTER(C.c_wchar), DWORD),
            ("CreatePipe", BOOL, C.POINTER(HANDLE), C.POINTER(HANDLE), C.POINTER(_SecurityAttributes), DWORD),
            ("SetHandleInformation", BOOL, HANDLE, DWORD, DWORD),
            ("CreateFileW", HANDLE, C.c_wchar_p, DWORD, DWORD, C.POINTER(_SecurityAttributes), DWORD, DWORD, HANDLE),
            ("PeekNamedPipe", BOOL, HANDLE, _PTR, DWORD, _PTR, C.POINTER(DWORD), _PTR),
            ("ReadFile", BOOL, HANDLE, _PTR, DWORD, C.POINTER(DWORD), _PTR),
            ("GetExitCodeProcess", BOOL, HANDLE, C.POINTER(DWORD)),
        ):
            setattr(self, name, _bind(kernel, name, result, *args))

    def child_environment(self):
        # Windows propagates a nonempty SetDllDirectory override to child
        # startup. The installed launcher clears it once; still deny if any
        # code later restored/reintroduced it. Do not change it on this path.
        C.set_last_error(0)
        dll_dir = C.create_unicode_buffer(1)
        if self.GetDllDirectoryW(len(dll_dir), dll_dir) or C.get_last_error():
            raise OSError("Unverified Windows DLL search override; engine launch disabled")
        directories = []
        for fn in (self.GetSystemWindowsDirectoryW, self.GetSystemDirectoryW):
            buffer = C.create_unicode_buffer(32768)
            size = fn(buffer, len(buffer))
            if not size or size >= len(buffer):
                raise _error(fn.__name__)
            directories.append(buffer.value)
        return C.create_unicode_buffer(_environment(*directories))

    @contextmanager
    def startup_attributes(self, job, handles):
        attributes = [(_PROC_THREAD_ATTRIBUTE_JOB_LIST, (HANDLE * 1)(job))]
        if handles:
            attributes.append((_PROC_THREAD_ATTRIBUTE_HANDLE_LIST, (HANDLE * len(handles))(*handles)))
        size = SIZE_T()
        self.InitializeProcThreadAttributeList(None, len(attributes), 0, C.byref(size))
        if not size.value:
            raise _error("InitializeProcThreadAttributeList")
        storage = C.create_string_buffer(size.value)
        _check(self.InitializeProcThreadAttributeList(storage, len(attributes), 0, C.byref(size)),
               "InitializeProcThreadAttributeList")
        try:
            for attribute, values in attributes:
                _check(self.UpdateProcThreadAttribute(storage, 0, attribute, values, C.sizeof(values), None, None),
                       "UpdateProcThreadAttribute")
            yield C.cast(storage, _PTR)
        finally:
            self.DeleteProcThreadAttributeList(storage)

    def creation_time(self, process):
        creation, exit_time, kernel, user = (_FileTime() for _ in range(4))
        _check(self.GetProcessTimes(process, C.byref(creation), C.byref(exit_time),
                                    C.byref(kernel), C.byref(user)), "GetProcessTimes")
        return (creation.high << 32) | creation.low

    def active_processes(self, job):
        info = _BasicAccounting()
        _check(self.QueryInformationJobObject(job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
                                             C.byref(info), C.sizeof(info), None),
               "QueryInformationJobObject")
        return info.active

    def exit_code(self, process):
        code = DWORD()
        _check(self.GetExitCodeProcess(process, C.byref(code)), "GetExitCodeProcess")
        return code.value

    @contextmanager
    def capture_pipe(self):
        read, write = HANDLE(), HANDLE()
        security = _SecurityAttributes(C.sizeof(_SecurityAttributes), None, True)
        _check(self.CreatePipe(C.byref(read), C.byref(write), None, 0), "CreatePipe")
        try:
            # HANDLE_LIST limits what our child inherits. As with Popen's
            # handle_list, other threads must not use blanket inheritance.
            # Neither the Job nor process/reader handles are inheritable.
            with ExitStack() as startup_handles:
                startup_handles.callback(self.CloseHandle, write)
                _check(self.SetHandleInformation(write, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT),
                       "SetHandleInformation")
                nul = self.CreateFileW("NUL", _GENERIC_READ, _FILE_SHARE_READ_WRITE,
                                       C.byref(security), _OPEN_EXISTING, 0, None)
                if not nul or nul == _INVALID_HANDLE:
                    raise _error("CreateFileW(NUL)")
                startup_handles.callback(self.CloseHandle, nul)
                yield read.value, (nul, write.value), startup_handles.close
        finally:
            self.CloseHandle(read)

    def read_available(self, pipe, limit):
        """Read one chunk without waiting on a writer; None denotes pipe EOF."""
        available = DWORD()
        if not self.PeekNamedPipe(pipe, None, 0, None, C.byref(available), None):
            code = C.get_last_error()
            if code in _PIPE_CLOSED:
                return None
            raise _error("PeekNamedPipe", code)
        if not available.value:
            return b""
        size = min(available.value, limit, _OUTPUT_CHUNK_BYTES)
        buffer, read = C.create_string_buffer(size), DWORD()
        if not self.ReadFile(pipe, buffer, size, C.byref(read), None):
            code = C.get_last_error()
            if code in _PIPE_CLOSED:
                return None
            raise _error("ReadFile", code)
        return buffer[:read.value]

    def wait(self, process, ms=0):
        result = self.WaitForSingleObject(process, ms)
        if result == _WAIT_OBJECT_0:
            return True
        if result == _WAIT_TIMEOUT:
            return False
        raise _error("WaitForSingleObject")


@lru_cache(maxsize=1)
def _api():
    if os.name != "nt":
        raise OSError("Windows process management requires native Windows")
    return _Win32()


def _valid_port(port):
    return type(port) is int and 1 <= port <= 65535


_LOOPBACK = "127.0.0.1"
_LISTEN = 2
_ESTABLISHED = 5
_INSUFFICIENT_BUFFER = 122
_TCP_TABLE_OWNER_PID_ALL = 5
_MAX_TABLE_BYTES = 4 * 1024 * 1024
_IPV4_ROW = struct.Struct("<I4s2s2x4s2s2xI")
_IPV6_ROW = struct.Struct("<16s4x2s2x16s4x2s2xII")
_WIN_AF = {socket.AF_INET: 2, socket.AF_INET6: 23}


@dataclass(frozen=True, slots=True)
class _TcpRow:
    state: int
    local: tuple[str, int]
    remote: tuple[str, int]
    pid: int


def _read_rows(table: bytes, family: int):
    ipv4 = family == socket.AF_INET
    layout = _IPV4_ROW if ipv4 else _IPV6_ROW
    if len(table) < 4:
        raise OSError("Missing Windows TCP table header")
    count, = struct.unpack_from("<I", table)
    end = 4 + count * layout.size
    if end > len(table):
        raise OSError("Truncated Windows TCP table")
    for row in layout.iter_unpack(memoryview(table)[4:end]):
        if ipv4:
            state, local, lport, remote, rport, pid = row
        else:
            local, lport, remote, rport, state, pid = row
        yield _TcpRow(state, (socket.inet_ntop(family, local), int.from_bytes(lport, "big")),
                      (socket.inet_ntop(family, remote), int.from_bytes(rport, "big")), pid)


@lru_cache(maxsize=1)
def _get_tcp_table():
    if os.name != "nt":
        raise OSError("Windows TCP attribution requires native Windows")
    dll = C.WinDLL("iphlpapi", use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
    return _bind(dll, "GetExtendedTcpTable", DWORD, _PTR, C.POINTER(DWORD), BOOL, DWORD, DWORD, DWORD)


def _tcp_table(family):
    get_table = _get_tcp_table()
    args = (False, _WIN_AF[family], _TCP_TABLE_OWNER_PID_ALL, 0)
    size = DWORD()
    code = get_table(None, C.byref(size), *args)
    for _ in range(4):
        if code != _INSUFFICIENT_BUFFER or not 4 <= size.value <= _MAX_TABLE_BYTES:
            break
        capacity = size.value
        buffer = C.create_string_buffer(capacity)
        code = get_table(buffer, C.byref(size), *args)
        if code == 0 and 4 <= size.value <= capacity:
            return _read_rows(buffer[:size.value], family)
    raise _error("GetExtendedTcpTable", code)


def _mapped(address):
    return ipaddress.IPv6Address(address).ipv4_mapped


def _overlapping_listeners(rows, family, port):
    for row in rows:
        address, candidate = row.local
        if row.state != _LISTEN or candidate != port:
            continue
        if family == socket.AF_INET:
            if address in (_LOOPBACK, "0.0.0.0"):
                yield row
        # Tables do not expose IPV6_V6ONLY. Treat :: as overlapping even if
        # a particular socket is IPv6-only; include IPv4-mapped rows too.
        elif address == "::" or str(_mapped(address)) in (_LOOPBACK, "0.0.0.0"):
            yield row


def _owns_listener(rows4, rows6, port, pid):
    listeners = list(_overlapping_listeners(rows4, socket.AF_INET, port))
    return (len(listeners) == 1 and listeners[0].local == (_LOOPBACK, port)
            and listeners[0].pid == pid and not any(_overlapping_listeners(rows6, socket.AF_INET6, port)))


def peer_matches(peer, pid, live):
    try:
        if (not live() or peer.family != socket.AF_INET
                or peer.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
                or peer.proto not in (0, socket.IPPROTO_TCP)):
            return False
        client = peer.getsockname()
        server = peer.getpeername()
        if (client[0] != _LOOPBACK or server[0] != _LOOPBACK
                or not _valid_port(client[1]) or not _valid_port(server[1]) or client == server):
            return False
        rows4 = [r for r in _tcp_table(socket.AF_INET) if r.local[1] == server[1]]
        rows6 = [r for r in _tcp_table(socket.AF_INET6) if r.local[1] == server[1]]
        if not _owns_listener(rows4, rows6, server[1], pid):
            return False
        matches = [r for r in rows4 if r.local == server and r.remote == client]
        if len(matches) != 1 or matches[0].state != _ESTABLISHED or matches[0].pid != pid:
            return False
        if any(r.remote[1] == client[1] and str(_mapped(r.local[0])) == server[0]
               and str(_mapped(r.remote[0])) == client[0] for r in rows6):
            return False
        return peer.getsockname() == client and peer.getpeername() == server and live()
    except OSError:
        return False


def port_available(port: int) -> bool:
    """Check a temporary exclusive bind and metadata without contacting anyone.

    Availability is not a reservation after the temporary socket closes.
    """
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    if exclusive is None or not _valid_port(port):
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) as candidate:
            candidate.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            candidate.bind((_LOOPBACK, port))
            return all(not any(_overlapping_listeners(_tcp_table(family), family, port)) for family in _WIN_AF)
    except OSError:
        return False


class LaunchCleanupError(OSError):
    """Launch failed and cleanup could not be confirmed; retry using .process."""

    def __init__(self, process):
        super().__init__("Windows process cleanup could not be confirmed")
        self.process = process


class EngineDependencyError(OSError):
    def __init__(self):
        super().__init__(_VC_RUNTIME_HELP)


# The managed argv never enables verbose prompts, and the clean environment
# excludes logging overrides. Even then, b13504 can log request-derived text
# in exception messages. Retain known diagnostics, not arbitrary engine output.
_STARTUP_DIAGNOSTIC = re.compile(
    r"ggml_vulkan: .*"
    r"|load_backend: loaded Vulkan backend from .+"
    r"|llama_prepare_model_devices: using device [A-Za-z0-9_]+ \(.+\) \(.+\) - [0-9]+ MiB free"
    r"|load_tensors: (?:offloaded [0-9]+/[0-9]+ layers to GPU| *Vulkan[0-9]+ model buffer size += +[0-9.]+ MiB)"
    r"|llama_init_from_model: failed to allocate compute buffers"
    r"|srv +load_model: failed to load model, '.+'"
)
_LOG_DIAGNOSTIC = re.compile(
    r"load_backend: loaded CPU backend from .+"
    r"|load_tensors: +(?:CPU|CPU_Mapped|Vulkan_Host) model buffer size += +[0-9.]+ MiB"
    r"|(?:llama_context|llama_kv_cache): +[A-Za-z0-9_]+ (?:compute|KV) buffer size += +[0-9.]+ MiB"
    r"|llama_model_load_from_file_impl: error loading model: .+"
    r"|srv +[A-Za-z_]+: (?:initializing \.\.\.|loading model '.+'|model loaded|"
    r"failed to initialize HTTP server|exiting due to (?:model loading|HTTP server) error|"
    r"listening on https?://127\.0\.0\.1:[0-9]+)"
    r"|slot +print_timing: id +[0-9]+ \| task -?[0-9]+ \| +(?:graphs reused = +[0-9]+|"
    r"(?:prompt eval|eval|total) time = +[0-9.]+ ms / +[0-9]+ tokens"
    r"(?: \([0-9. ]+ ms per token, +[0-9.]+ tokens per second\))?)"
)
_SLOT_CONTEXT = re.compile(
    r"srv +load_model: initializing, n_slots = 1, n_ctx_slot = ([1-9][0-9]{0,7}), kv_unified = '(?:true|false)'"
)
# b13504 common/speculative.cpp loads the external draft after the target.
# Its path and free-form errors must never reach either snapshot.
_DFLASH_IMPL = 'DFlash implementation'
_SPEC_INITIALIZED = 'Speculative context initialized'
DFLASH_STARTUP = (DRAFT_LOADING, _DFLASH_IMPL, _SPEC_INITIALIZED)
_SPECULATIVE_DIAGNOSTICS = (
    (re.compile(r"common_speculative_init_result: loading draft model '.+'"), DRAFT_LOADING),
    (re.compile(r"common_speculative_impl_draft_dflash: adding speculative implementation 'draft-dflash2?'"), _DFLASH_IMPL),
    (re.compile(r"srv +load_model: speculative decoding context initialized"), _SPEC_INITIALIZED),
    (re.compile(r"(?:srv +load_model|common_speculative_init_result): failed to load draft model, '.*'"),
     'DFlash startup error'),
    (re.compile(r"init: requested draft size .* -- clamping to [0-9]+"), 'DFlash startup error'),
    (re.compile(r"(?:srv +load_model|common_speculative_init_result): (?:failed to create MTP context|"
                r"speculative decoding not supported by this context|"
                r"failed to initialize speculative decoding context:.*)"), 'MTP startup error'),
)
_MODEL_LOADED = re.compile(r"srv +[A-Za-z_]+: model loaded")
_VULKAN_EXCEPTION = re.compile(
    r" *what\(\): +vk::[A-Za-z0-9_:]+: (Error(?:OutOfDeviceMemory|OutOfHostMemory|DeviceLost|InitializationFailed))"
)


class _RunOutput:
    """One pipe reader, with independent first-startup and rolling snapshots."""

    def __init__(self, api, pipe):
        self._api = api
        self._pipe = pipe
        self._tail: deque[str] = deque(maxlen=_LOG_LINES)
        self._startup: list[str] = []
        self._model_loaded = False
        self._lock = threading.Lock()
        self._shutdown = threading.Event()
        self._done = threading.Event()
        self._discard = False

    def start(self, resources: ExitStack):
        # Transfer the reader only, after the parent copies of child stdio
        # have closed. From here the worker is the sole user of the handle.
        owned = resources.pop_all()
        try:
            thread = threading.Thread(target=self._read, args=(owned,), name="lmdash-windows-output", daemon=True)
            thread.start()
        except Exception as error:
            try:
                owned.close()
            finally:
                self._done.set()
            raise OSError("Could not start Windows engine output capture") from error

    def abandon(self):
        self._discard = True
        self._shutdown.set()

    def finish(self, deadline):
        self._shutdown.set()
        if not self._done.wait(max(0, deadline - time.monotonic())):
            self.abandon()  # diagnostic loss does not undo proven Job settlement

    def snapshot(self, *, startup=False) -> list[str]:
        with self._lock:
            # Read the boundary and diagnostics atomically: a rejection can
            # still be queued in the pipe when the HTTP endpoint is healthy.
            if startup and self._model_loaded:
                return [*self._startup, 'Model loaded']
            if startup and self._done.is_set():
                return [*self._startup, 'Incomplete startup evidence']
            return list(self._startup if startup else self._tail)

    def _record(self, raw):
        line = raw.decode("utf-8", errors="replace").rstrip("\r")
        if not line.isprintable():
            return
        error = _VULKAN_EXCEPTION.fullmatch(line)
        if error:
            line = f"Vulkan startup error: {error[1]}"
        context = _SLOT_CONTEXT.fullmatch(line)
        if context:
            line = f'Slot context: {context[1]}'
        speculative = next((label for pattern, label in _SPECULATIVE_DIAGNOSTICS if pattern.fullmatch(line)), None)
        if speculative:
            line = speculative
        evidence = bool(error or context or speculative or _STARTUP_DIAGNOSTIC.fullmatch(line))
        if not evidence and not _LOG_DIAGNOSTIC.fullmatch(line):
            return
        with self._lock:
            if self._model_loaded and not line.startswith('slot '):
                return
            # The server also calls the external draft context "MTP" on failure.
            if line == 'MTP startup error' and DRAFT_LOADING in self._startup:
                line = 'DFlash startup error'
            if line.startswith('llama_model_load_from_file_impl: error loading model:'):
                line = 'llama.cpp: error loading model. Check the GGUF and available memory.'
            elif line.startswith('load_backend:'):
                line = line.partition(' from ')[0]
            elif line.startswith('srv ') and "model '" in line:
                line = line.partition(" '")[0]
            elif line.startswith('srv ') and 'failed to load model,' in line:
                line = 'srv load_model: failed to load model'
            elif line.startswith('ggml_vulkan:') and not re.fullmatch(
                    r'ggml_vulkan: (?:Found [0-9]+ Vulkan devices:|loaded)', line):
                if code := re.search(r'VK_ERROR_(?:DEVICE_LOST|OUT_OF_DEVICE_MEMORY|OUT_OF_HOST_MEMORY|INITIALIZATION_FAILED)\b', line):
                    line = f'Vulkan startup error: {code[0]}'
                elif _FATAL.search(line):
                    line = 'Vulkan startup error: device failure'
                else:
                    return
            self._tail.append(line)
            if evidence and not self._model_loaded:
                if len(self._startup) < _STARTUP_LINES:
                    self._startup.append(line)
                else:
                    self._startup[-1] = 'Incomplete startup evidence'
            if _MODEL_LOADED.fullmatch(line):
                self._model_loaded = True

    def _read(self, resources):
        try:
            with resources:
                self._drain()
        except OSError:
            with self._lock:
                self._tail.append("Windows engine output capture failed.")
        finally:
            self._done.set()

    def _drain(self):
        pending = bytearray()
        oversized = False
        remaining = _OUTPUT_DRAIN_BYTES
        while not self._discard:
            # Only after settlement is an empty read sufficient to stop. Take
            # the event snapshot *before* reading so a racing last write isn't
            # mistaken for EOF. Bound the final drain even with a stray writer.
            finishing = self._shutdown.is_set()
            chunk = self._api.read_available(self._pipe, min(_OUTPUT_CHUNK_BYTES, remaining))
            if chunk is None or (not chunk and finishing):
                if pending and not oversized:
                    self._record(pending)
                return
            if not chunk:
                self._shutdown.wait(0.01)
                continue
            parts = chunk.split(b"\n")
            for i, part in enumerate(parts):
                if not oversized:
                    if len(pending) + len(part) <= _OUTPUT_LINE_BYTES:
                        pending.extend(part)
                    else:
                        pending.clear()
                        oversized = True
                if i != len(parts) - 1:
                    if pending:
                        self._record(pending)
                        pending.clear()
                    oversized = False
            if finishing:
                remaining -= len(chunk)
                if remaining <= 0:
                    return


class WindowsProcess:
    def __init__(self, api, job, process, pid):
        self.pid = pid
        self._api = api
        self._job = job
        self._process = process
        self._creation: int | None = None
        self._in_job = False
        self._stopping = False
        self._settled = False
        self._abandoned = False
        self._lock = threading.RLock()
        self._output: _RunOutput | None = None
        self._exit_code: int | None = None

    def log_lines(self) -> list[str]:
        return self._output.snapshot() if self._output else []

    def startup_lines(self) -> list[str]:
        return self._output.snapshot(startup=True) if self._output else []

    def exit_code(self) -> int | None:
        """Return the exact root's status once signaled, including after Stop."""
        with self._lock:
            if self._exit_code is None and self._process:
                try:
                    if self._api.wait(self._process):
                        self._exit_code = self._api.exit_code(self._process)
                except OSError:
                    pass  # diagnostics never establish ownership or settlement
            return self._exit_code

    def exit_detail(self) -> str | None:
        code = self.exit_code()
        if code is None:
            return None
        if code == _STATUS_DLL_NOT_FOUND:
            return _VC_RUNTIME_HELP
        return f"Windows engine exited with exit code {code}."

    def _live_identity(self) -> bool:
        return bool(
            self._job and self._process and self._in_job and self._creation and not self._stopping
            and not self._api.wait(self._process)
            and self._api.GetProcessId(self._process) == self.pid
            and self._api.creation_time(self._process) == self._creation
            and not self._api.wait(self._process)
        )

    def alive(self) -> bool:
        with self._lock:
            try:
                return self._live_identity()
            except OSError:
                return False

    def dependency_failure(self) -> str | None:
        return _VC_RUNTIME_HELP if self.exit_code() == _STATUS_DLL_NOT_FOUND else None

    def owns_listener(self, port: int) -> bool:
        if not _valid_port(port):
            return False
        with self._lock:
            try:
                return (self._live_identity()
                        and _owns_listener(_tcp_table(socket.AF_INET), _tcp_table(socket.AF_INET6), port, self.pid)
                        and self._live_identity())
            except OSError:
                return False

    def owns_connection(self, peer: socket.socket) -> bool:
        """Check the server half of this connected IPv4 loopback *client* socket."""
        with self._lock:
            return peer_matches(peer, self.pid, self._live_identity)

    def _close_handles(self):
        # Close Job first so explicit abandonment also requests kill-on-close.
        for attr in ("_job", "_process"):
            handle = getattr(self, attr)
            if handle:
                _check(self._api.CloseHandle(handle), "CloseHandle")
                setattr(self, attr, None)

    def close(self) -> None:
        """Release the handles without confirming exit; shutdown fallback only."""
        with self._lock:
            self._stopping = True
            self._abandoned = not self._settled
            if self._output:
                self._output.abandon()
            self._close_handles()

    def _wait_empty(self, deadline: float) -> None:
        while True:
            active = self._api.active_processes(self._job)
            if active == 0 and (not self._process or self._api.wait(self._process)):
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Windows Job did not settle before the deadline")
            time.sleep(min(0.02, remaining))

    def stop(self) -> None:
        """Terminate the owned tree and confirm zero active processes or raise.

        On failure the Job remains held for retry. This never uses a PID.
        """
        with self._lock:
            if self._abandoned:
                raise OSError("Windows process authority was released without confirming exit")
            self._stopping = True
            if not self._settled:
                deadline = time.monotonic() + _STOP_SECONDS
                if self._process and not self._in_job and not self._api.wait(self._process):
                    # Startup verification failed; the original root is still
                    # suspended. Use its own handle, never resolve its PID.
                    if not self._api.TerminateProcess(self._process, 1):
                        error = _error("TerminateProcess")
                        if not self._api.wait(self._process):
                            raise error
                if self._api.active_processes(self._job):
                    _check(self._api.TerminateJobObject(self._job, 1), "TerminateJobObject")
                self._wait_empty(deadline)
                self._settled = True
                self.exit_code()
                if self._output:
                    self._output.finish(deadline)
            self._close_handles()


def engine_launch_supported():
    return not getattr(sys, 'frozen', False) or _frozen_dll_cookie is not None


def prepare_frozen_launcher():
    """Installed entrypoint only, before any dashboard or tray workers start."""
    global _frozen_dll_cookie
    bundle = Path(getattr(sys, '_MEIPASS', ''))
    if not getattr(sys, 'frozen', False) or not bundle.is_absolute():
        raise OSError('Expected the installed frozen Windows launcher')
    if _frozen_dll_cookie is not None:
        raise OSError('The frozen Windows launcher is already initialized')
    if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
        raise OSError('The frozen Windows launcher must initialize before starting threads')
    api = _api()
    # PyInstaller recommends one NULL reset when none of the external programs
    # need its override. CPython extension loading uses LOAD_LIBRARY_SEARCH_*
    # flags; AddDllDirectory supports Python's _MEIPASS dependencies in this
    # process without passing the directory to an engine child.
    _check(api.SetDllDirectoryW(None), 'SetDllDirectoryW')
    # Turn loader failure popups into a native process exit code (inherited
    # error mode, not the calling thread's mode). Do not suppress shell UI.
    _frozen_dll_cookie = getattr(os, 'add_dll_directory')(str(bundle))
    api.SetErrorMode(api.GetErrorMode() | 0x0003)  # FAILCRITICALERRORS | NOGPFAULTERRORBOX


def _require_engine_launch():
    if not engine_launch_supported():
        raise OSError('Windows engine launch from this frozen dashboard entry point is not supported')


def _start(argv: tuple[str, ...], cwd: Path, *, stdio=(), prepare=None) -> WindowsProcess:
    _require_engine_launch()
    application, command, directory = _command(argv, cwd)
    api = _api()
    environment = api.child_environment()
    job = _check(api.CreateJobObjectW(None, None), "CreateJobObjectW")
    info = _ProcessInfo()
    process = None
    try:
        limits = _ExtendedLimits()
        limits.basic.flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _check(api.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                           C.byref(limits), C.sizeof(limits)), "SetInformationJobObject")
        startup = _StartupInfoEx()
        startup.startup.cb = C.sizeof(startup)
        if stdio:
            startup.startup.dwFlags = _STARTF_USESTDHANDLES
            startup.startup.hStdInput = stdio[0]
            startup.startup.hStdOutput = startup.startup.hStdError = stdio[1]
        with api.startup_attributes(job, stdio) as attributes:
            startup.attributes = attributes
            # Assign the suspended child at creation (Windows 10+ Job-list
            # attribute). A separate AssignProcessToJobObject after creation
            # leaves a suspended orphan if the dashboard dies in that gap.
            if not api.CreateProcessW(application, C.create_unicode_buffer(command), None, None,
                                      bool(stdio), _CREATE_SUSPENDED | _CREATE_NO_WINDOW
                                      | _CREATE_UNICODE_ENVIRONMENT | _EXTENDED_STARTUPINFO_PRESENT,
                                      environment, directory, C.byref(startup), C.byref(info)):
                code = C.get_last_error()
                if code in (126, 1157):  # ERROR_MOD_NOT_FOUND, ERROR_DLL_NOT_FOUND
                    raise EngineDependencyError()
                raise _error('CreateProcessW with Job assignment', code)
        process = WindowsProcess(api, job, info.hProcess, info.pid)
        member = BOOL()
        _check(api.IsProcessInJob(info.hProcess, job, C.byref(member)), "IsProcessInJob")
        if not member.value:
            raise OSError("Windows process is not in its launch Job")
        process._in_job = True
        process._creation = api.creation_time(info.hProcess)
        if api.GetProcessId(info.hProcess) != process.pid or not process._creation:
            raise OSError("Windows process identity could not be established")
        if prepare:
            prepare(process)  # Capture startup failure must not resume the child.
        previous = api.ResumeThread(info.hThread)
        if previous == 0xFFFFFFFF:
            raise _error("ResumeThread")
        if previous != 1:
            raise OSError("Unexpected suspend count for Windows launch thread")
        return process
    except BaseException:
        if process is None:
            # If CreateProcessW succeeded but an exception interrupted Python
            # before publication, the Job still contains the suspended root.
            process = WindowsProcess(api, job, info.hProcess, info.pid)
        try:
            process.stop()
        except OSError as cleanup_error:
            raise LaunchCleanupError(process) from cleanup_error
        raise
    finally:
        if info.hThread:
            api.CloseHandle(info.hThread)


def launch(argv: tuple[str, ...], cwd: Path) -> WindowsProcess:
    """Start a verified executable with bounded, per-Job diagnostics."""
    _require_engine_launch()
    api = _api()
    with ExitStack() as handles:
        pipe, stdio, release_startup_handles = handles.enter_context(api.capture_pipe())

        def prepare(process):
            release_startup_handles()
            process._output = _RunOutput(api, pipe)
            process._output.start(handles)

        return _start(argv, cwd, stdio=stdio, prepare=prepare)


def _check_probe_exit(exit_code):
    if exit_code == _STATUS_DLL_NOT_FOUND:
        raise EngineDependencyError()
    if exit_code:
        raise OSError(f'Windows probe failed with exit code {exit_code}')


def probe(argv: tuple[str, ...], cwd: Path, timeout: float = 6) -> str:
    """Run an explicit probe; return merged UTF-8 stdout/stderr on exit code 0.

    Output is capped at 256 KiB. Timeout, overflow, and nonzero exit all raise;
    Job settlement can take up to an additional five seconds on exit/failure.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Windows probe timeout must be positive and finite")
    _require_engine_launch()
    api = _api()
    deadline = time.monotonic() + timeout
    output = bytearray()

    def read_chunk(pipe):
        data = api.read_available(pipe, _PROBE_OUTPUT_BYTES - len(output) + 1)
        if not data:
            return False
        output.extend(data)
        if len(output) > _PROBE_OUTPUT_BYTES:
            raise OSError("Windows probe exceeded its output limit")
        return True

    with api.capture_pipe() as (pipe, stdio, release_startup_handles):
        process = _start(argv, cwd, stdio=stdio)
        try:
            release_startup_handles()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Windows probe timed out")
                if api.wait(process._process):
                    exit_code = api.exit_code(process._process)
                    break
                if not read_chunk(pipe):
                    time.sleep(min(0.01, remaining))
        finally:
            try:
                process.stop()
            except OSError as error:
                raise LaunchCleanupError(process) from error
        _check_probe_exit(exit_code)
        while read_chunk(pipe):
            pass  # no writers in the Job remain; drain buffered bytes only
    return output.decode("utf-8", errors="replace")
