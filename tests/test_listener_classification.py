"""Classify only private test sockets or synthetic kernel/manager metadata."""

from select import select
from shutil import copy2, which
import socket
from subprocess import CompletedProcess, Popen, TimeoutExpired

import pytest

from lmdash import endpoints
from lmdash import _listener_metadata as metadata
from lmdash.endpoints import ListenerKind, LoopbackEndpoint


PORT = 12080


@pytest.fixture
def proc(tmp_path, monkeypatch):
    root = tmp_path / "proc"
    (root / "net").mkdir(parents=True)
    monkeypatch.setattr(metadata, "_PROC", root)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "no-user-manager"))

    def systemctl(argv, **kwargs):
        if "--user" in argv:
            return CompletedProcess(argv, 1, b"", b"Failed to connect to bus: No medium found\n")
        return CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr("subprocess.run", systemctl)
    return root


def _write_tcp(proc, *inodes, table="tcp", address="0100007F", port=PORT):
    (proc / "net" / table).write_text(
        "sl local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n"
        + "".join(f"{i}: {address}:{port:04X} 00000000:0000 0A 0:0 0:0 0 1000 0 {inode}\n"
                  for i, inode in enumerate(inodes))
    )


def _starttime(pid, value):
    (pid / "stat").write_text(f"{pid.name} (name with ) and spaces) S " + "0 " * 18 + f"{value} 0\n")


def _holder(proc, pid_num, binary, *inodes):
    pid = proc / str(pid_num)
    (pid / "fd").mkdir(parents=True)
    _starttime(pid, 42)
    binary.touch()
    (pid / "exe").symlink_to(binary)
    for i, inode in enumerate(inodes):
        (pid / "fd" / str(i + 3)).symlink_to(f"socket:[{inode}]")
    return pid


def test_foreign_loopback_listener_is_never_connected():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        endpoint = LoopbackEndpoint(listener.getsockname()[1])
        assert endpoints.classify_listener(endpoint) is ListenerKind.UNIDENTIFIED
        assert not select([listener], [], [], 0)[0]


def test_bound_but_not_listening_port_is_not_a_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bound:
        bound.bind(("127.0.0.1", 0))
        endpoint = LoopbackEndpoint(bound.getsockname()[1])
        assert endpoints.classify_listener(endpoint) is ListenerKind.NOT_LISTENING


@pytest.mark.parametrize("scope,address", [
    ("--system", "127.0.0.1:{}"),
    ("--user", "0.0.0.0:{}"),
    ("--user", "[::]:{}"),
    ("--user", "[::ffff:7f00:1]:{}"),
])
def test_manager_stream_metadata_matches_selected_port_without_connecting(monkeypatch, scope, address):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]

        def systemctl(argv, **kwargs):
            assert argv[0] == "systemctl" and argv[-1] == "list-sockets"
            assert kwargs["timeout"] > 0 and kwargs["env"]["LC_ALL"] == "C"
            rows = b"/run/socket with space Stream test-unix.socket test.service\n"
            if scope in argv:
                rows += f"{address.format(port)} Stream test.socket test.service\n".encode()
            return CompletedProcess(argv, 0, rows, b"")

        monkeypatch.setattr("subprocess.run", systemctl)
        assert endpoints.classify_listener(LoopbackEndpoint(port)) is ListenerKind.SOCKET_ACTIVATED
        assert not select([listener], [], [], 0)[0]


def test_socket_metadata_ignores_other_addresses_ports_and_non_stream_types():
    rows = b"""\
/run/12080.sock          Stream   local.socket    demo.service
127.0.0.1:12081          Stream   adjacent.socket demo.service
192.0.2.1:12080          Stream   lan.socket      demo.service
[::1]:12080              Stream   ipv6.socket     demo.service
127.0.0.1:12080          Datagram udp.socket      demo.service
vsock:2:12080            Stream   vsock.socket    demo.service
"""
    assert metadata.matches_socket_listing(rows, 12080) is False


@pytest.mark.parametrize("name", ["llama-server", "ollama"])
def test_stable_inference_exe_works_without_user_manager(proc, tmp_path, name):
    _write_tcp(proc, 101)
    _holder(proc, 22, tmp_path / name, 101)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.RUNNING_SERVER


def test_every_applicable_listener_requires_an_identified_holder(proc, tmp_path):
    _write_tcp(proc, 101)
    _write_tcp(proc, 102, table="tcp6", address="0000000000000000FFFF00000100007F")
    _holder(proc, 22, tmp_path / "ollama", 101)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.UNIDENTIFIED
    _holder(proc, 23, tmp_path / "llama-server", 102)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.RUNNING_SERVER


def test_foreign_shared_holder_is_not_overridden_by_known_holder(proc, tmp_path):
    _write_tcp(proc, 101)
    _holder(proc, 22, tmp_path / "llama-server", 101)
    _holder(proc, 23, tmp_path / "unrelated", 101)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.UNIDENTIFIED


def test_argument_and_registration_name_alone_do_not_identify_listener(proc, tmp_path):
    _write_tcp(proc, 101)
    custom = tmp_path / "custom-server"
    holder = _holder(proc, 22, custom, 101)
    (holder / "cmdline").write_bytes(b"/opt/llama-server\0--port\0" + str(PORT).encode())
    other = tmp_path / "elsewhere" / custom.name
    other.parent.mkdir()
    other.hardlink_to(custom)  # Even the same inode is not the same path.
    endpoint = LoopbackEndpoint(PORT)
    assert endpoints.classify_listener(endpoint) is ListenerKind.UNIDENTIFIED
    assert endpoints.classify_listener(endpoint, registered_binary=other) is ListenerKind.UNIDENTIFIED
    alias = tmp_path / "registered-alias"
    alias.symlink_to(custom)
    assert endpoints.classify_listener(endpoint, registered_binary=alias) is ListenerKind.RUNNING_SERVER


@pytest.mark.parametrize('registration', ['implicit_path', 'missing_file', 'explicit'])
def test_doctor_only_uses_explicit_registration_for_the_selected_listener(proc, tmp_path, monkeypatch, capsys,
                                                                        registration):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    from threading import Thread

    from lmdash.settings import Settings
    from lmdash.setup import cli

    binary = tmp_path / 'unrelated-executable'
    binary.write_text('#!/bin/sh\nexit 99\n')
    binary.chmod(0o700)
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    (bindir / 'llama-server').symlink_to(binary)
    monkeypatch.setenv('PATH', str(bindir))
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    for name in ('CONFIG', 'DATA', 'STATE'):
        monkeypatch.setenv(f'XDG_{name}_HOME', str(tmp_path / name.lower()))

    received = []

    class Models(BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.headers['Host'], self.path))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"private-model-sentinel"}]}')

        def log_message(self, format, *args):
            pass

    with HTTPServer(('127.0.0.1', 0), Models) as server, socket.socket() as unselected:
        port = server.server_port
        unselected.bind(('127.0.0.1', 0))
        unselected.listen()
        config = tmp_path / 'config/lmdash/config.toml'
        config.parent.mkdir(parents=True, mode=0o700)
        value = tmp_path / 'missing' if registration == 'missing_file' else binary
        raw = f'observe_llm_port = {port}\ncomfyui_port = {unselected.getsockname()[1]}\n'
        if registration != 'implicit_path':
            raw += f'llama_binary = {json.dumps(str(value))}\n'
        config.write_text(raw)
        config.chmod(0o600)
        assert Settings.load().binary == value  # Retain the effective legacy runtime setting.
        _write_tcp(proc, 101, port=port)
        _holder(proc, 22, binary, 101)

        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        try:
            cli(['doctor', '--json', '--check-endpoint', 'observe-llm'])
            output = capsys.readouterr().out
            checks = json.loads(output)['checks']
            assert checks.get('comfyui_port', {}).get('reason') == 'endpoint_configured_not_checked', checks
            assert not select([unselected], [], [], 0)[0]
            assert 'private-model-sentinel' not in output
            if registration == 'explicit':
                assert checks['observe_llm_port']['reason'] == 'models_listed'
                assert received == [(f'127.0.0.1:{port}', '/v1/models')]
            else:
                assert received == []
                assert checks['observe_llm_port']['reason'] == 'unidentified_listener'
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_socket_activation_wins_over_identified_inherited_fd(proc, tmp_path, monkeypatch):
    _write_tcp(proc, 101)
    _holder(proc, 22, tmp_path / "ollama", 101)

    def systemctl(argv, **kwargs):
        if "--system" in argv:
            return CompletedProcess(argv, 1, b"", b"Failed to connect to bus: Permission denied\n")
        rows = f"127.0.0.1:{PORT} Stream fixture.socket fixture.service\n".encode()
        return CompletedProcess(argv, 0, rows, b"")

    monkeypatch.setattr("subprocess.run", systemctl)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.SOCKET_ACTIVATED


def test_user_manager_query_cannot_fall_back_to_session_bus(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "tcp:host=127.0.0.1,port=11222")

    def systemctl(argv, *, env, **kwargs):
        if "--user" in argv:
            assert env["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={tmp_path}/systemd/private"
        else:
            assert "DBUS_SESSION_BUS_ADDRESS" not in env
        return CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr("subprocess.run", systemctl)
    assert not metadata.socket_activated(PORT)


@pytest.mark.parametrize('existing_marker', [False, True])
def test_overlong_private_bus_address_still_requires_absent_manager(tmp_path, monkeypatch, existing_marker):
    runtime = tmp_path / ('nested' * 20)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(runtime))
    if existing_marker:
        (runtime / 'systemd').mkdir(parents=True)
        (runtime / 'systemd/private').touch()

    def systemctl(argv, **kwargs):
        if '--user' in argv:
            return CompletedProcess(argv, 1, b'', b'Failed to connect to bus: Argument list too long\n')
        return CompletedProcess(argv, 0, b'', b'')

    monkeypatch.setattr('subprocess.run', systemctl)
    assert metadata.socket_activation_excluded(PORT) is not existing_marker


@pytest.mark.parametrize("change", ["exe-inode", "pid-start", "fd"])
def test_process_identity_change_after_socket_resnapshot_fails_closed(proc, tmp_path, monkeypatch, change):
    _write_tcp(proc, 101)
    binary = tmp_path / "ollama"
    holder = _holder(proc, 22, binary, 101)
    read_tcp = metadata.listener_inodes
    reads = 0

    def replace_identity_after_resnapshot(port, deadline):
        nonlocal reads
        inodes = read_tcp(port, deadline)
        reads += 1
        if reads == 2:
            if change == "exe-inode":
                binary.rename(tmp_path / "previous-inode")
                binary.touch()
            elif change == "pid-start":
                _starttime(holder, 43)
            else:
                fd = holder / "fd" / "3"
                fd.unlink()
                fd.symlink_to("socket:[102]")
        return inodes

    monkeypatch.setattr(metadata, "listener_inodes", replace_identity_after_resnapshot)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.UNIDENTIFIED
    assert reads == 2


def test_registered_exe_can_be_attributed_by_real_procfs(tmp_path, monkeypatch):
    sleep = which("sleep")
    if sleep is None:
        pytest.skip("needs a local executable to hold the private listener")
        return
    binary = tmp_path / "test-registered-binary"
    copy2(sleep, binary)
    monkeypatch.setattr("subprocess.run", lambda argv, **kw: CompletedProcess(argv, 0, b"", b""))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        endpoint = LoopbackEndpoint(listener.getsockname()[1])
        with Popen([str(binary), "5"], pass_fds=(listener.fileno(),)) as child:
            listener.close()  # The fixture executable is now the only holder.
            try:
                assert endpoints.classify_listener(endpoint, registered_binary=binary) is ListenerKind.RUNNING_SERVER
            finally:
                child.terminate()


@pytest.mark.parametrize("failure", ["denied", "timeout", "malformed"])
def test_failed_manager_inspection_is_not_the_same_as_absent(proc, tmp_path, monkeypatch, failure):
    _write_tcp(proc, 101)
    _holder(proc, 22, tmp_path / "ollama", 101)

    def systemctl(argv, **kwargs):
        if "--system" in argv:
            return CompletedProcess(argv, 0, b"", b"")
        if failure == "denied":
            return CompletedProcess(argv, 1, b"", b"Failed to connect to bus: Permission denied\n")
        if failure == "timeout":
            raise TimeoutExpired(argv, kwargs["timeout"])
        return CompletedProcess(argv, 0, b"unparseable socket metadata\n", b"")

    monkeypatch.setattr("subprocess.run", systemctl)
    assert endpoints.classify_listener(LoopbackEndpoint(PORT)) is ListenerKind.UNIDENTIFIED
