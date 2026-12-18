"""Private fixtures only: never inspect or terminate a process by a discovered PID."""

import ctypes as C
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
from types import SimpleNamespace
import time

import pytest

from lmdash import windows_process as win


native = pytest.mark.skipif(os.name != "nt", reason="requires native Windows Job/TCP APIs")
PYTHON = Path(getattr(sys, "_base_executable", sys.executable))
REPO = Path(__file__).resolve().parents[1]


def _eventually(check, timeout=12):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "fixture did not reach the expected state"
        time.sleep(0.02)


def _child(tmp_path, code):
    script = tmp_path / "owned fixture 雪.py"
    script.write_text(code, encoding="utf-8")
    return str(PYTHON), "-I", str(script)


def test_workspace_trace_binds_native_submission_to_listener(tmp_path):
    from windows_submission import trace_submissions, assert_submitted

    argv = [r'C:\Lab λ\llama-server.exe', '-m', r'C:\Models\test file.gguf', '--port', '12567']
    cwd = r'C:\Lab λ'
    receipt = {'argv': argv, 'working_directory': cwd}
    trace = tmp_path / 'private.jsonl'
    info = win._ProcessInfo()

    def create(image, command, *args):
        command.value = ''  # CreateProcessW may overwrite the command buffer.
        info.pid = 42
        return 1

    api = SimpleNamespace(CreateProcessW=create)
    trace_submissions(api, trace)
    buffer = C.create_unicode_buffer(subprocess.list2cmdline(argv))
    assert api.CreateProcessW(argv[0], buffer, None, None, True, 0, None, cwd, None, C.byref(info)) == 1
    assert_submitted(trace, receipt, 42)
    for wrong in ({'argv': argv[:-1]}, {'working_directory': r'C:\Other'}):
        with pytest.raises(AssertionError):
            assert_submitted(trace, receipt | wrong, 42)
    with pytest.raises(AssertionError):
        assert_submitted(trace, receipt, 43)


def test_command_has_explicit_image_and_literal_crt_argv():
    argv = (r"C:\engine 雪\llama-server.exe", "", "a b", "A&B|<>^!%PATH%$HOME", 'a"b', "end \\")
    image, command, cwd = win._command(argv, Path(r"C:\engine 雪"))
    assert image == argv[0]
    assert cwd == r"C:\engine 雪"
    assert command == '"C:\\engine 雪\\llama-server.exe" "" "a b" A&B|<>^!%PATH%$HOME a\\"b "end \\\\"'


@pytest.mark.parametrize(("image", "cwd"), [
    ("llama-server.exe", r"C:\engine"), (r"C:llama-server.exe", r"C:\engine"),
    (r"C:\engine\run.cmd", r"C:\engine"), (r"C:\engine\a.exe", r"C:\wrong"),
    (r"C:\engine\a.exe", r"engine"), (r"\\host\share\a.exe", r"\\host\share"),
    (r"C:\engine\..\a.exe", r"C:\engine\.."),
    (r"C:\engine\a.exe:evil.exe", r"C:\engine"),
    (r"C:\Engine\a.exe", r"C:\engine"),  # NTFS directories can be case-sensitive
])
def test_command_rejects_ambient_or_untrusted_search_inputs(image, cwd):
    with pytest.raises(ValueError):
        win._command((image,), Path(cwd))


def test_command_rejects_nul_and_oversized_utf16():
    for extra in ("not\x00literal", "🦙" * 16384):
        with pytest.raises(ValueError):
            win._command((r"C:\engine\a.exe", extra), Path(r"C:\engine"))


def test_child_environment_does_not_include_parent_variables(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\ambient")
    monkeypatch.setenv("PYTHONPATH", r"C:\ambient")
    monkeypatch.setenv("SystemRoot", r"C:\spoofed")
    monkeypatch.setenv("GGML_BACKEND_PATH", r"C:\ambient")
    assert win._environment(r"D:\Windows", r"D:\Windows\System32") == (
        "PATH=D:\\Windows\\System32\0SystemRoot=D:\\Windows\0WINDIR=D:\\Windows\0\0"
    )


def test_frozen_launch_fails_closed_before_loading_native_code(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(OSError, match="frozen"):
        win.launch((r"C:\engine\a.exe",), Path(r"C:\engine"))


@native
def test_native_argv_env_and_cwd(tmp_path, monkeypatch):
    output = tmp_path / "argv.json"
    argv = _child(tmp_path, """
import json, os, pathlib, sys, time
pathlib.Path(sys.argv[1]).write_text(json.dumps([sys.argv[2:], os.getcwd(), os.getenv('LMDASH_AMBIENT'), os.environ['PATH']]))
time.sleep(120)
""")
    monkeypatch.setenv("LMDASH_AMBIENT", "not passed")
    args = ("", "雪 and spaces", "A&B|<>^!%PATH%$HOME", 'a"b', "end \\")
    child = win.launch((*argv, str(output), *args), PYTHON.parent)
    try:
        def read():
            try:
                return json.loads(output.read_text())
            except (FileNotFoundError, json.JSONDecodeError):
                return None

        _eventually(read)
        values = read()
        assert values is not None
        seen, cwd, ambient, path = values
        assert tuple(seen) == args
        assert Path(cwd).samefile(PYTHON.parent)
        assert ambient is None
        assert Path(path).name.lower() == "system32" and ";" not in path
        assert child.pid > 0 and child.alive()
    finally:
        child.stop()
    assert not child.alive()
    child.stop()


@native
def test_native_assignment_denial_never_runs_child(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    argv = _child(tmp_path, "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()")
    api = win._api()
    startup = api.startup_attributes
    # Give the real kernel job-list attribute a query-only handle. Assignment
    # requires JOB_OBJECT_ASSIGN_PROCESS and must fail before a child can run.
    duplicate_handle = C.WinDLL("kernel32", use_last_error=True).DuplicateHandle
    duplicate_handle.argtypes = [win.HANDLE, win.HANDLE, win.HANDLE, C.POINTER(win.HANDLE), win.DWORD, win.BOOL, win.DWORD]
    duplicate_handle.restype = win.BOOL
    current_process = C.WinDLL("kernel32").GetCurrentProcess
    current_process.restype = win.HANDLE
    duplicates = []

    def denied(job, handles):
        reduced = win.HANDLE()
        current = current_process()
        assert duplicate_handle(current, job, current, C.byref(reduced), 0x0004, False, 0)
        duplicates.append(reduced)
        return startup(reduced, handles)

    with monkeypatch.context() as patch:
        patch.setattr(api, "startup_attributes", denied)
        try:
            with pytest.raises(OSError):
                win.launch((*argv, str(marker)), PYTHON.parent)
        finally:
            for handle in duplicates:
                api.CloseHandle(handle)
    assert duplicates and not marker.exists()


@native
def test_native_resume_failure_terminates_assigned_suspended_root(tmp_path, monkeypatch):
    marker = tmp_path / "ran"
    argv = _child(tmp_path, "import pathlib, sys; pathlib.Path(sys.argv[1]).touch()")
    api = win._api()
    settled = []
    query = api.active_processes

    def fail_resume(_thread):
        C.set_last_error(5)
        return 0xFFFFFFFF

    def track_settlement(job):
        active = query(job)
        settled.append(active)
        return active

    with monkeypatch.context() as patch:
        patch.setattr(api, "ResumeThread", fail_resume)
        patch.setattr(api, "active_processes", track_settlement)
        with pytest.raises(OSError, match="ResumeThread"):
            win.launch((*argv, str(marker)), PYTHON.parent)
    assert settled and settled[-1] == 0 and not marker.exists()


@native
def test_native_child_drains_both_streams_until_exit(tmp_path):
    argv = _child(tmp_path, """
import sys
assert sys.stdin.buffer.read() == b''
sys.stdout.buffer.write(b'ggml_vulkan: Found 1 Vulkan devices:\\r\\n')
sys.stdout.buffer.flush()
sys.stderr.buffer.write(b'llama_prepare_model_devices: using device Vulkan0 (Fixture \\xff) (unknown id) - 4096 MiB free\\r\\n')
sys.stderr.buffer.flush()
sys.stdout.buffer.write(b'x' * (512 * 1024) + b'\\n')
sys.stdout.buffer.flush()
sys.stderr.buffer.write(b'load_tensors: offloaded 9/9 layers to GPU\\n')
sys.stderr.buffer.flush()
sys.stdout.buffer.write(b'load_tensors:     Vulkan0 model buffer size = 128.00 MiB')
sys.stdout.buffer.flush()
raise SystemExit(7)
""")
    child = win.launch(argv, PYTHON.parent)
    try:
        _eventually(lambda: child.exit_code() == 7)
        child.stop()
        assert child.startup_lines() == [*child.log_lines(), 'Incomplete startup evidence']
        assert child.log_lines() == [
            "ggml_vulkan: Found 1 Vulkan devices:",
            "llama_prepare_model_devices: using device Vulkan0 (Fixture \ufffd) (unknown id) - 4096 MiB free",
            "load_tensors: offloaded 9/9 layers to GPU",
            "load_tensors:     Vulkan0 model buffer size = 128.00 MiB",
        ]
        assert child.exit_code() == 7 and not child.alive()
    finally:
        child.stop()


@native
def test_native_process_handles_are_not_inheritable(tmp_path):
    argv = _child(tmp_path, "import time; time.sleep(120)")
    process = win.launch(argv, PYTHON.parent)
    try:
        get_flags = C.WinDLL("kernel32", use_last_error=True).GetHandleInformation
        get_flags.argtypes = [win.HANDLE, C.POINTER(win.DWORD)]
        get_flags.restype = win.BOOL
        for handle in (process._job, process._process):
            flags = win.DWORD()
            assert get_flags(handle, C.byref(flags))
            assert not (flags.value & 1)
    finally:
        process.stop()


class _ExitTracker:
    """Take a wait-only reference to the exact fixture descendant while it lives."""

    def __init__(self, pid):
        import _winapi

        self.api = _winapi
        self.handle = _winapi.OpenProcess(0x00100000, False, pid)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.api.CloseHandle(self.handle)

    def dead(self, timeout_ms=0):
        return self.api.WaitForSingleObject(self.handle, timeout_ms) == 0


@pytest.mark.parametrize("exit_mode", ["stop", "stop-after-root-exit", "force-dashboard-exit"])
@native
def test_native_job_settles_descendants_leaves_unrelated_sentinel(tmp_path, exit_mode):
    descendant_pid = tmp_path / "descendant.pid"
    root_pid = tmp_path / "root.pid"
    release_root = tmp_path / "release-root"
    argv = _child(tmp_path, """
import os, pathlib, subprocess, sys, time
p = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(120)'])
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
pathlib.Path(sys.argv[2]).write_text(str(p.pid))
deadline = time.monotonic() + 120
while time.monotonic() < deadline and not pathlib.Path(sys.argv[3]).exists():
    time.sleep(0.02)
""")
    argv = (*argv, str(root_pid), str(descendant_pid), str(release_root))
    with subprocess.Popen([str(PYTHON), "-I", "-c", "import time; time.sleep(120)"]) as sentinel:
        launcher = None
        child = None
        try:
            if exit_mode == "force-dashboard-exit":
                # This is an isolated synthetic dashboard; no PID file adoption.
                launcher = subprocess.Popen([str(PYTHON), "-I", "-c", """
import pathlib, sys, time
sys.path.insert(0, sys.argv[1])
from lmdash.windows_process import launch
run = launch(tuple(sys.argv[2:]), pathlib.Path(sys.argv[2]).parent)
time.sleep(120)
""", str(REPO), *argv])
            else:
                child = win.launch(argv, PYTHON.parent)
            root_id, descendant_id = _number_marker(root_pid), _number_marker(descendant_pid)
            if child is not None:
                assert root_id == child.pid
            with _ExitTracker(root_id) as root, _ExitTracker(descendant_id) as descendant:
                assert not root.dead() and not descendant.dead()
                if launcher is not None:
                    launcher.kill()
                    launcher.wait(timeout=12)
                    assert root.dead(12000) and descendant.dead(12000)
                else:
                    assert child is not None
                    if exit_mode == "stop-after-root-exit":
                        release_root.touch()
                        assert root.dead(12000) and not descendant.dead() and not child.alive()
                    child.stop()
                    assert root.dead()
                    # Stop confirms the Job has no active processes. A retained
                    # descendant handle can signal after the accounting update,
                    # especially when the root had already exited. Require the
                    # independent exit evidence within a fixed deadline.
                    assert descendant.dead(5000), 'The owned descendant process did not exit after Stop.'
                assert sentinel.poll() is None
        finally:
            if launcher is not None:
                if launcher.poll() is None:
                    launcher.kill()
                launcher.wait(timeout=12)
            if child is not None:
                child.stop()
            if sentinel.poll() is None:
                sentinel.terminate()
            sentinel.wait(timeout=12)


def _row4(state, local, remote, pid):
    return b"".join((
        struct.pack("<I", state), socket.inet_aton(local[0]), struct.pack("!H", local[1]), b"\x11\xff",
        socket.inet_aton(remote[0]), struct.pack("!H", remote[1]), b"\x98\x77", struct.pack("<I", pid),
    ))


def _row6(state, local, remote, pid):
    def endpoint(addr, port):
        return socket.inet_pton(socket.AF_INET6, addr) + b"\0" * 4 + struct.pack("!H", port) + b"\xff" * 2

    return endpoint(*local) + endpoint(*remote) + struct.pack("<II", state, pid)


def _table(*rows):
    return struct.pack("<I", len(rows)) + b"".join(rows)


LOOP = "127.0.0.1"
LISTEN_PORT = 32121
CLIENT_PORT = 42312
LIVE_PID = 42


def test_tcp_tables_use_native_layout_network_octets_and_low_port_word():
    ipv4 = _row4(5, (LOOP, LISTEN_PORT), (LOOP, CLIENT_PORT), LIVE_PID)
    ipv6 = _row6(2, ("::", LISTEN_PORT), ("::", 0), LIVE_PID)
    v4, = win._read_rows(_table(ipv4), socket.AF_INET)
    v6, = win._read_rows(_table(ipv6), socket.AF_INET6)
    assert (v4.state, v4.local, v4.remote, v4.pid) == (5, (LOOP, LISTEN_PORT), (LOOP, CLIENT_PORT), LIVE_PID)
    assert (v6.state, v6.local, v6.remote, v6.pid) == (2, ("::", LISTEN_PORT), ("::", 0), LIVE_PID)
    for malformed in (b"", b"\xff" * 4, _table(ipv4)[:-1]):
        with pytest.raises(OSError):
            list(win._read_rows(malformed, socket.AF_INET))


def test_native_job_structure_sizes_on_64_bit_python():
    if C.sizeof(C.c_void_p) != 8:
        pytest.skip("64-bit Windows ABI")
    assert C.sizeof(win._ProcessInfo) == 24
    assert C.sizeof(win._StartupInfo) == 104
    assert C.sizeof(win._StartupInfoEx) == 112
    assert C.sizeof(win._BasicAccounting) == 48
    assert C.sizeof(win._BasicLimits) == 64
    assert C.sizeof(win._ExtendedLimits) == 144


def _fixture_identity():
    api = SimpleNamespace(wait=lambda _: False, GetProcessId=lambda _: LIVE_PID, creation_time=lambda _: 12345,
                          exit_code=lambda _: 0)
    process = win.WindowsProcess(api, 1, 2, LIVE_PID)
    process._creation = 12345
    process._in_job = True
    return process, api


def _listen(address=LOOP, port=LISTEN_PORT, pid=LIVE_PID):
    return _row4(2, (address, port), ("0.0.0.0", 0), pid)


def _snapshots(monkeypatch, ipv4, ipv6=()):
    tables = {socket.AF_INET: _table(*ipv4), socket.AF_INET6: _table(*ipv6)}
    monkeypatch.setattr(win, "_tcp_table", lambda family: win._read_rows(tables[family], family))


@pytest.mark.parametrize("conflict", ["wrong owner", "duplicate", "IPv4 wildcard", "IPv6 wildcard", "mapped IPv4", "mapped wildcard"])
def test_listener_requires_one_exact_row_and_no_wildcard_overlap(monkeypatch, conflict):
    process, _ = _fixture_identity()
    _snapshots(monkeypatch, [_listen(), _listen("127.0.0.2", pid=71), _listen("0.0.0.0", 31453)])
    assert process.owns_listener(LISTEN_PORT)
    v4, v6 = [_listen()], []
    if conflict == "wrong owner":
        v4 = [_listen(pid=71)]
    elif conflict == "duplicate":
        v4.append(_listen())
    elif conflict == "IPv4 wildcard":
        v4.append(_listen("0.0.0.0"))
    else:
        addr = {"IPv6 wildcard": "::", "mapped IPv4": "::ffff:127.0.0.1", "mapped wildcard": "::ffff:0.0.0.0"}[conflict]
        v6.append(_row6(2, (addr, LISTEN_PORT), ("::", 0), 71))
    _snapshots(monkeypatch, v4, v6)
    assert not process.owns_listener(LISTEN_PORT)


def test_listener_fails_closed_when_identity_or_table_changes(monkeypatch):
    process, api = _fixture_identity()
    times = iter([12345, 12346])
    api.creation_time = lambda _: next(times)
    _snapshots(monkeypatch, [_listen()])
    assert not process.owns_listener(LISTEN_PORT)
    api.creation_time = lambda _: 12345

    def denied(_family):
        raise OSError("mock TCP metadata permission failure")

    monkeypatch.setattr(win, "_tcp_table", denied)
    assert not process.owns_listener(LISTEN_PORT)


def test_connected_socket_checks_reversed_exact_established_tuple(monkeypatch):
    process, _ = _fixture_identity()
    with socket.socket() as listener:
        listener.bind((LOOP, 0))
        listener.listen()
        port = listener.getsockname()[1]
        with socket.create_connection((LOOP, port), timeout=2) as client:
            accepted, _ = listener.accept()
            with accepted:
                server = client.getpeername()
                local = client.getsockname()
                listen_row = _listen(port=port)
                client_row = _row4(5, local, server, LIVE_PID)
                server_row = _row4(5, server, local, LIVE_PID)
                _snapshots(monkeypatch, [listen_row, client_row, server_row])
                assert process.owns_connection(client)
                assert not process.owns_connection(accepted)
                for other in ([], [_row4(5, server, local, 71)], [_row4(6, server, local, LIVE_PID)],
                              [_row4(5, server, ("127.0.0.2", local[1]), LIVE_PID)], [server_row, server_row]):
                    _snapshots(monkeypatch, [listen_row, client_row, *other])
                    assert not process.owns_connection(client)
                v6 = _row6(5, ("::ffff:127.0.0.1", port), ("::ffff:127.0.0.1", local[1]), 71)
                _snapshots(monkeypatch, [listen_row, client_row, server_row], [v6])
                assert not process.owns_connection(client)
        assert not process.owns_connection(client)


_SERVER = """
import pathlib, socket, sys, time
address, marker = sys.argv[1:]
family = socket.AF_INET6 if ':' in address else socket.AF_INET
with socket.socket(family, socket.SOCK_STREAM) as server:
    if family == socket.AF_INET6:
        server.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    server.bind((address, 0))
    server.listen()
    pathlib.Path(marker).write_text(str(server.getsockname()[1]))
    client, _ = server.accept()
    with client:
        time.sleep(120)
"""


def _number_marker(marker):
    def read():
        try:
            return int(marker.read_text())
        except (FileNotFoundError, ValueError):
            return None

    _eventually(read)
    result = read()
    assert result is not None
    return result


@native
def test_native_listener_connection_and_foreign_negative(tmp_path):
    marker = tmp_path / "owned.port"
    foreign_marker = tmp_path / "foreign.port"
    argv = _child(tmp_path, _SERVER)
    child = win.launch((*argv, LOOP, str(marker)), PYTHON.parent)
    try:
        foreign = win.launch((*argv, LOOP, str(foreign_marker)), PYTHON.parent)
        try:
            port, foreign_port = _number_marker(marker), _number_marker(foreign_marker)
            assert not win.port_available(port) and not win.port_available(foreign_port)
            assert child.owns_listener(port) and foreign.owns_listener(foreign_port)
            assert not child.owns_listener(foreign_port)
            with socket.create_connection((LOOP, port), timeout=2) as owned_client:
                _eventually(lambda: child.owns_connection(owned_client))
                assert not foreign.owns_connection(owned_client)
            with socket.create_connection((LOOP, foreign_port), timeout=2) as unknown_client:
                _eventually(lambda: foreign.owns_connection(unknown_client))
                assert not child.owns_connection(unknown_client)
        finally:
            foreign.stop()
    finally:
        child.stop()
    assert not child.owns_listener(port)


@native
@pytest.mark.parametrize("address", ["0.0.0.0", "::"])
def test_native_wildcard_is_not_ownable_even_when_pid_matches(tmp_path, address):
    marker = tmp_path / "owned.port"
    argv = _child(tmp_path, _SERVER)
    child = win.launch((*argv, address, str(marker)), PYTHON.parent)
    try:
        port = _number_marker(marker)
        assert child.alive()
        assert not child.owns_listener(port)
        assert not win.port_available(port)
    finally:
        child.stop()
    _eventually(lambda: win.port_available(port))


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_probe_requires_a_positive_finite_timeout(timeout):
    with pytest.raises(ValueError, match="timeout"):
        win.probe((r"C:\engine\a.exe",), Path(r"C:\engine"), timeout=timeout)


def test_probe_drains_buffered_output_only_after_confirming_job_empty(monkeypatch):
    actions = []
    chunks = iter([b"first\r\n", b"second\xff\r\n", b""])

    @contextmanager
    def pipe():
        yield 1, (2, 3), lambda: actions.append("release stdio")

    def read(_pipe, _limit):
        assert actions == ["release stdio", "confirmed empty"]
        return next(chunks)

    api = SimpleNamespace(capture_pipe=pipe, wait=lambda _: True, exit_code=lambda _: 0, read_available=read)
    process = SimpleNamespace(_process=1, stop=lambda: actions.append("confirmed empty"))
    monkeypatch.setattr(win, "_api", lambda: api)
    monkeypatch.setattr(win, "_start", lambda _argv, _cwd, *, stdio: process)
    assert win.probe((r"C:\engine\a.exe",), Path(r"C:\engine")).splitlines() == ["first", "second\ufffd"]


def test_launch_drains_high_output_and_keeps_private_text_out(monkeypatch):
    process, api = _fixture_identity()
    releases = []
    vulkan = [
        "ggml_vulkan: Found 1 Vulkan devices:",
        "llama_prepare_model_devices: using device Vulkan0 (Fixture \ufffd) (unknown id) - 4096 MiB free",
        "load_tensors: offloaded 33/33 layers to GPU",
        "load_tensors:      Vulkan0 model buffer size = 1024.00 MiB",
    ]
    first = "\r\n".join([*vulkan, "srv  server_run_i: model loaded", ""]).encode()
    first = first.replace(b"\xef\xbf\xbd", b"\xff")
    final = "slot print_timing: id  0 | task 1 |    graphs reused =       1234"
    reader, writer = socket.socketpair()
    with reader, writer:
        reader.setblocking(False)
        writer.settimeout(5)

        @contextmanager
        def pipe():
            try:
                yield reader, (2, 3), lambda: releases.append("child stdio")
            finally:
                releases.append("reader")

        def read(sock, limit):
            assert releases == ["child stdio"]
            try:
                return sock.recv(min(limit, 17)) or None
            except BlockingIOError:
                return b""

        api.capture_pipe = pipe
        api.read_available = read
        api.CloseHandle = lambda _: True
        monkeypatch.setattr(win, "_api", lambda: api)
        monkeypatch.setattr(win, "_start", lambda *_args, stdio, prepare: prepare(process) or process)
        child = win.launch((r"C:\engine\a.exe",), Path(r"C:\engine"))
        try:
            writer.sendall(first)
            _eventually(lambda: child.startup_lines() == [*vulkan, 'Model loaded'])
            writer.sendall(b"srv   log_server_r: request: PRIVATE-PROMPT\ncontinuation PRIVATE-PROMPT\n"
                           b'srv  operator(): got exception: {"message":"PRIVATE-PROMPT"}\n')
            writer.sendall(b"x" * (32 * 1024) + vulkan[2].encode() + b"\n")
            marker = "slot print_timing: id  0 | task 1 |    graphs reused =          1"
            writer.sendall(marker.encode() + b"\n")
            _eventually(lambda: child.log_lines()[-1:] == [marker])
            tail = child.log_lines()
            assert not any("PRIVATE-PROMPT" in line for line in tail)
            assert tail.count(vulkan[2]) == 1  # oversized line's suffix wasn't treated as evidence
            writer.sendall((b"slot print_timing: id  0 | task 1 |    graphs reused =          0\r\n") * 5000)
            writer.sendall(final.encode())  # final line arrives without a newline
            writer.shutdown(socket.SHUT_WR)
            _eventually(lambda: releases == ["child stdio", "reader"])
            tail = child.log_lines()
            assert tail[-1] == final and 1 < len(tail) <= 200
            assert vulkan[2] not in tail
            assert child.startup_lines() == [*vulkan, 'Model loaded']
            tail.clear()
            assert child.log_lines()[-1] == final
        finally:
            writer.close()
            process.close()


def test_stop_drains_last_output_and_preserves_the_root_exit_code(monkeypatch):
    process, api = _fixture_identity()
    first_read = threading.Event()
    root_exited = threading.Event()
    pipe_closed = threading.Event()
    chunks = iter([b"srv  server_run_i: exiting due to model loading error", b""])
    closed = []

    @contextmanager
    def pipe():
        try:
            yield 4, (2, 3), lambda: None
        finally:
            pipe_closed.set()

    def read(_pipe, _limit):
        first_read.set()
        return next(chunks, b"") if root_exited.is_set() else b""

    api.capture_pipe = pipe
    api.read_available = read
    api.wait = lambda _: root_exited.is_set()
    api.exit_code = lambda _: 259  # actual exit status can equal STILL_ACTIVE
    api.active_processes = lambda _: 0
    api.CloseHandle = lambda handle: closed.append(handle) or True
    monkeypatch.setattr(win, "_api", lambda: api)
    monkeypatch.setattr(win, "_start", lambda *_args, stdio, prepare=None: (prepare and prepare(process)) or process)
    child = win.launch((r"C:\engine\a.exe",), Path(r"C:\engine"))
    try:
        assert first_read.wait(2)
        assert child.exit_code() is None and child.exit_detail() is None
        root_exited.set()
        child.stop()
        assert pipe_closed.is_set() and closed == [1, 2]
        assert child.exit_code() == 259
        assert child.exit_detail() == "Windows engine exited with exit code 259."
        assert child.log_lines() == ["srv  server_run_i: exiting due to model loading error"]
    finally:
        child.close()


def test_reader_start_failure_never_resumes_child_and_keeps_unsettled_job(monkeypatch):
    calls = []

    @contextmanager
    def startup_attributes(job, handles):
        assert job == 1 and handles == (4, 5)
        yield None

    @contextmanager
    def capture_pipe():
        try:
            yield 6, (4, 5), lambda: calls.append("parent stdio released")
        finally:
            calls.append("reader closed")

    def create(_application, _command, _pa, _ta, inherit, flags, _env, _dir, startup, info):
        assert inherit and flags & win._CREATE_SUSPENDED
        s = startup._obj.startup
        assert s.dwFlags & win._STARTF_USESTDHANDLES
        assert (s.hStdInput, s.hStdOutput, s.hStdError) == (4, 5, 5)
        info._obj.hProcess, info._obj.hThread, info._obj.pid = 2, 3, LIVE_PID
        return True

    def is_member(_process, _job, member):
        member._obj.value = 1
        return True

    def no_thread(_thread):
        raise RuntimeError("cannot start fixture reader")

    api = SimpleNamespace(
        child_environment=lambda: None, CreateJobObjectW=lambda *_: 1, SetInformationJobObject=lambda *_: True,
        startup_attributes=startup_attributes, capture_pipe=capture_pipe, CreateProcessW=create,
        IsProcessInJob=is_member, GetProcessId=lambda _: LIVE_PID, creation_time=lambda _: 12345,
        ResumeThread=lambda _: pytest.fail("unmonitored child was resumed"), wait=lambda _: False,
        active_processes=lambda _: 1, TerminateJobObject=lambda *_: calls.append("terminate job") or True,
        CloseHandle=lambda handle: calls.append(handle) or True, exit_code=lambda _: 1,
    )
    monkeypatch.setattr(win, "_api", lambda: api)
    monkeypatch.setattr(threading.Thread, "start", no_thread)
    monkeypatch.setattr(win, "_STOP_SECONDS", 0)
    with pytest.raises(win.LaunchCleanupError) as error:
        win.launch((r"C:\engine\a.exe",), Path(r"C:\engine"))
    process = error.value.process
    try:
        assert calls == ["parent stdio released", "reader closed", "terminate job", 3]
        assert isinstance(error.value.__cause__, TimeoutError)
        assert not process.alive()
        api.active_processes = lambda _: 0
        api.wait = lambda _: True
        process.stop()
        assert calls[-2:] == [1, 2]
    finally:
        process.close()


def test_startup_snapshot_includes_placement_conflicts_and_allocation_errors():
    output = win._RunOutput(None, None)
    messages = [
        "llama_prepare_model_devices: using device CPU (Unexpected CPU) (unknown id) - 1024 MiB free",
        "llama_init_from_model: failed to allocate compute buffers",
    ]
    for line in messages:
        output._record(line.encode())
    assert output.snapshot(startup=True) == messages


def test_b12359_startup_capture_proves_offload_and_keeps_driver_failures():
    from lmdash.windows_vulkan import VulkanDevice, hardware_offload

    device = VulkanDevice('Vulkan0', 'Radeon RX 7900 XTX (RADV NAVI31)', 24576)
    # Placement lines captured from the checksum-verified Ubuntu b12359
    # Vulkan binary on an RX 7900 XTX; not native Windows qualification.
    actual = [
        'llama_prepare_model_devices: using device Vulkan0 (Radeon RX 7900 XTX (RADV NAVI31)) (0000:03:00.0) - 22611 MiB free',
        'load_tensors: offloaded 31/31 layers to GPU',
        'load_tensors:      Vulkan0 model buffer size =    98.87 MiB',
    ]
    output = win._RunOutput(None, None)
    for line in actual:
        output._record((line + '\r').encode())
    assert hardware_offload(output.snapshot(startup=True), device).state == 'verified'
    output._record(b'ggml_vulkan: device lost on Vulkan0')
    assert hardware_offload(output.snapshot(startup=True), device).state == 'invalid'


def test_b12359_vulkan_exception_is_retained_without_freeform_payload():
    from lmdash.windows_vulkan import VulkanDevice, hardware_offload

    output = win._RunOutput(None, None)
    output._record(b'  what():  vk::Device::allocateMemory: ErrorOutOfDeviceMemory')
    output._record(b'  what():  request error with PRIVATE-PROMPT and VK_ERROR_DEVICE_LOST')
    assert output.snapshot() == ['Vulkan startup error: ErrorOutOfDeviceMemory']
    assert hardware_offload(output.snapshot(startup=True), VulkanDevice('Vulkan0', 'Radeon test', 4096)).state == 'invalid'


def test_stop_timeout_keeps_authority_for_retry(monkeypatch):
    process, api = _fixture_identity()
    stopped, closed = [], []
    api.active_processes = lambda _: 2
    api.TerminateJobObject = lambda job, _: stopped.append(job) or True
    api.CloseHandle = lambda handle: closed.append(handle) or True
    monkeypatch.setattr(win, "_STOP_SECONDS", 0)
    with pytest.raises(TimeoutError):
        process.stop()
    assert stopped == [1] and closed == [] and not process.alive()
    api.active_processes = lambda _: 0
    api.wait = lambda _: True
    process.stop()
    process.stop()
    process.close()
    assert stopped == [1] and closed == [1, 2]


def test_close_is_not_proof_of_settlement():
    process, api = _fixture_identity()
    closed = []
    api.CloseHandle = lambda handle: closed.append(handle) or True
    process.close()
    process.close()
    assert closed == [1, 2] and not process.alive()
    with pytest.raises(OSError, match="without confirming exit"):
        process.stop()


@native
def test_native_probe_captures_both_streams_and_rejects_nonzero_exit(tmp_path):
    argv = _child(tmp_path, """
import sys
print('version', flush=True)
print('help', file=sys.stderr, flush=True)
raise SystemExit(int(sys.argv[1]))
""")
    assert win.probe((*argv, "0"), PYTHON.parent, 10).splitlines() == ["version", "help"]
    with pytest.raises(OSError, match="exit code 7"):
        win.probe((*argv, "7"), PYTHON.parent, 10)


@native
def test_native_probe_capture_limit_terminates_writer(tmp_path):
    argv = _child(tmp_path, """
import sys, time
while True:
    sys.stdout.buffer.write(b'x' * 8192)
    sys.stdout.buffer.flush()
""")
    with pytest.raises(OSError, match="output limit"):
        win.probe(argv, PYTHON.parent, 10)


@native
def test_native_probe_timeout_cleans_up_job(tmp_path):
    argv = _child(tmp_path, "import time; time.sleep(120)")
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        win.probe(argv, PYTHON.parent, timeout=0.1)
    assert time.monotonic() - start < 10

@pytest.mark.parametrize('message', ['speculative decoding not supported by this context',
                                     'failed to initialize speculative decoding context: PRIVATE',
                                     'failed to create MTP context'])
def test_speculation_failure_is_retained_without_raw_message(message):
    output = win._RunOutput(None, None)
    output._record(('srv    load_model: ' + message).encode())
    output._record(b'srv    main: model loaded')
    output._record(b'srv    load_model: failed to create MTP context')
    assert output.snapshot(startup=True) == ['MTP startup error', 'Model loaded']
    assert 'PRIVATE' not in str(output.snapshot())

def test_truncated_placement_evidence_cannot_hide_an_mtp_failure():
    output = win._RunOutput(None, None)
    for _ in range(win._STARTUP_LINES):
        output._record(b'ggml_vulkan: loaded')
    output._record(b'srv    load_model: failed to create MTP context')
    assert 'Incomplete startup evidence' in output.snapshot(startup=True)


def test_loader_diagnostic_drops_raw_exception_and_late_text():
    output = win._RunOutput(None, None)
    output._record(b'llama_model_load_from_file_impl: error loading model: PRIVATE TEXT')
    output._record(b'srv  server_run_i: model loaded')
    output._record(b'ggml_vulkan: PRIVATE TEXT')
    assert 'PRIVATE' not in str(output.snapshot()) and 'error loading model' in str(output.snapshot())


def test_windows_startup_never_keeps_paths_or_freeform_backend_errors():
    output = win._RunOutput(None, None)
    for message in (b'load_backend: loaded CPU backend from PRIVATE',
                    b'load_backend: loaded Vulkan backend from PRIVATE',
                    b"srv    load_model: loading model 'PRIVATE'",
                    b"srv    load_model: failed to load model, 'PRIVATE'",
                    b'ggml_vulkan: VK_ERROR_DEVICE_LOST: PRIVATE'):
        output._record(message)
    for startup in (False, True):
        lines = output.snapshot(startup=startup)
        assert 'PRIVATE' not in str(lines)
        assert 'failed to load model' in str(lines) and 'VK_ERROR_DEVICE_LOST' in str(lines)
