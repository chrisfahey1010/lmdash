"""Linux metadata for a single selected IPv4 loopback port; no network probes."""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
import os
from pathlib import Path
import re
from stat import S_ISREG, S_ISSOCK
import subprocess
import sys
from time import monotonic
from typing import Callable
from urllib.parse import quote_from_bytes


_PROC = Path("/proc")
_MAX_TCP_ROWS = 32_768  # per table
_MAX_PID_ENTRIES = 8192
_MAX_FD_ENTRIES = 65_536
_INFERENCE_BASENAMES = frozenset({"llama-server", "ollama"})
_MANAGER_TIMEOUT = 0.5  # per manager; includes the metadata command
_MAX_SOCKET_LISTING = 512 * 1024
_SOCKET_ROW = re.compile(r"^(.+?)\s+(\S+)\s+\S+\.socket(?:\s+.*)?$")
_BUS_ABSENT = re.compile(
    rb"Failed to connect to (?:bus|(?:system|user) scope bus via local transport): "
    rb"(?:No medium found|No such file or directory|Connection refused|Host is down)"
)


def _proc_address(address: str) -> str:
    packed = ip_address(address).packed
    # procfs writes native-endian 32-bit words, even for IPv6.
    return "".join(f"{int.from_bytes(packed[i:i + 4], sys.byteorder):08X}"
                   for i in range(0, len(packed), 4))


_LOOPBACK_BINDS = {
    "tcp": frozenset(map(_proc_address, ("127.0.0.1", "0.0.0.0"))),
    "tcp6": frozenset(map(_proc_address, ("::", "::ffff:127.0.0.1", "::ffff:0.0.0.0"))),
}


def listener_inodes(port: int, deadline: float, *, exact_loopback: bool = False) -> frozenset[str]:
    """Inodes that could receive an IPv4 localhost connection, at exactly port."""
    inodes = set()
    for table, binds in _LOOPBACK_BINDS.items():
        if monotonic() >= deadline:
            raise TimeoutError
        try:
            stream = (_PROC / "net" / table).open(encoding="ascii")
        except FileNotFoundError:
            if table == "tcp6":  # The kernel may have IPv6 disabled.
                continue
            raise
        with stream:
            if stream.readline().split()[:2] != ["sl", "local_address"]:
                raise ValueError("Unexpected TCP metadata header")
            for index, row in enumerate(stream):
                if index >= _MAX_TCP_ROWS or monotonic() >= deadline:
                    raise TimeoutError
                fields = row.split()
                if len(fields) < 10:
                    raise ValueError("Incomplete TCP metadata row")
                address, hex_port = fields[1].split(":")
                if fields[3] == "0A" and int(hex_port, 16) == port and address in binds:
                    if exact_loopback and (table != 'tcp' or address != _proc_address('127.0.0.1')):
                        raise ValueError('Listener is not bound exclusively to IPv4 loopback')
                    inode = fields[9]
                    if not inode.isdecimal() or int(inode) <= 0:
                        raise ValueError("TCP listener inode unavailable")
                    inodes.add(inode)
    return frozenset(inodes)


def matches_socket_listing(output: bytes, port: int) -> bool:
    """Interpret unellipsized `systemctl --show-types list-sockets` rows."""
    if len(output) > _MAX_SOCKET_LISTING:
        raise ValueError("Socket metadata exceeded its size budget")
    matched = malformed = False
    for line in output.decode("utf-8", errors="surrogateescape").splitlines():
        if not line.strip():
            continue
        row = _SOCKET_ROW.fullmatch(line.strip())
        if row is None:
            malformed = True
            continue
        address, kind = row.groups()
        if kind != "Stream" or address.startswith(("/", "@", "vsock:")):
            continue
        host, sep, port_text = address.rpartition(":")
        if not sep:  # systemd may represent a wildcard by port only.
            host = "*"
        if not port_text.isascii() or not port_text.isdecimal():
            malformed = True
            continue
        if int(port_text) != port:
            continue
        if host == "*":
            matched = True
            continue
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        try:
            ip = ip_address(host)
        except ValueError:
            malformed = True
            continue
        table = "tcp6" if ip.version == 6 else "tcp"
        if _proc_address(str(ip).split("%", 1)[0]) in _LOOPBACK_BINDS[table]:
            matched = True
    if malformed and not matched:
        raise ValueError("Unrecognized socket metadata")
    return matched


def _manager_absent(marker: Path) -> bool:
    try:
        marker.stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    return False


def _runtime_dir() -> Path:
    path = Path(os.environ.get('XDG_RUNTIME_DIR', ''))
    return path if path.is_absolute() else Path('/run/user') / str(os.getuid())


def _manager_env(runtime: Path) -> dict[str, str]:
    return {'PATH': os.defpath, 'LC_ALL': 'C', 'SYSTEMD_COLORS': '0', 'XDG_RUNTIME_DIR': str(runtime)}


def user_manager_environment() -> dict[str, str]:
    """Pin manager clients to the existing local user manager socket."""
    runtime = _runtime_dir()
    marker = runtime / 'systemd/private'
    info = marker.lstat()
    if not S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
        raise OSError('User manager is unavailable')
    env = _manager_env(runtime)
    env['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + quote_from_bytes(os.fsencode(marker))
    return env


def local_manager_connect_failed(diagnostic: str) -> bool:
    """Recognize connection setup errors, not failure to receive a method reply."""
    return _BUS_ABSENT.fullmatch(diagnostic.encode('utf-8')) is not None


def user_systemctl(args: list[str], *, timeout: float) -> subprocess.CompletedProcess:
    """Contact only the existing local user manager, not a generic session bus."""
    return subprocess.run(['systemctl', '--user', '--no-pager', '--no-ask-password', *args],
                          env=user_manager_environment(), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          errors='replace', timeout=timeout, check=False)


def socket_activated(port: int) -> bool:
    """Inspect local manager socket listings; a known match wins over errors."""
    runtime_dir = _runtime_dir()
    # No ambient bus addresses, ssh transports, pagers, or executable lookup
    # outside the system directories. Only local manager IPC, never the port.
    env = _manager_env(runtime_dir)
    markers = {"--system": Path("/run/systemd/system"), "--user": runtime_dir / "systemd" / "private"}
    incomplete = False
    for scope, marker in markers.items():
        try:
            command_env = env.copy()
            if scope == "--user":
                # systemctl normally uses this direct socket. If that fails,
                # don't let it ask a generic session bus to activate services.
                command_env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + quote_from_bytes(os.fsencode(marker))
            argv = ["systemctl", scope, "--no-pager", "--no-ask-password", "--no-legend",
                    "--plain", "--full", "--show-types", "--all", "list-sockets"]
            try:
                result = subprocess.run(argv, env=command_env, stdin=subprocess.DEVNULL, capture_output=True,
                                        timeout=_MANAGER_TIMEOUT, check=False)
            except FileNotFoundError:
                if _manager_absent(marker):
                    continue
                raise
            if result.returncode:
                last_line = result.stderr.rstrip().rpartition(b"\n")[2]
                # Older clients report E2BIG for a Unix path that cannot fit
                # in sun_path (108 bytes including the terminator on Linux).
                overlong = (scope == '--user' and len(os.fsencode(marker)) >= 108
                            and last_line == b'Failed to connect to bus: Argument list too long')
                if (_BUS_ABSENT.fullmatch(last_line) or overlong) and _manager_absent(marker):
                    continue
                incomplete = True
            elif matches_socket_listing(result.stdout, port):
                return True
        except (OSError, ValueError, subprocess.TimeoutExpired):
            incomplete = True
    if incomplete:
        raise ValueError("Socket activation could not be ruled out")
    return False


def socket_activation_excluded(port: int) -> bool:
    """Compatibility probes must not treat incomplete metadata as permission."""
    try:
        return not socket_activated(port)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


@dataclass(frozen=True, slots=True)
class _Executable:
    path: Path
    device: int
    inode: int


def _registered_exe(binary: Path | None) -> _Executable | None:
    if binary is None or not binary.is_absolute():
        return None
    try:
        resolved = binary.resolve(strict=True)
        info = resolved.stat()
    except (OSError, RuntimeError):  # Absent path, or a symlink loop on Python 3.11/3.12.
        return None
    return _Executable(resolved, info.st_dev, info.st_ino) if S_ISREG(info.st_mode) else None


def _process_identity(pid: Path, *, allow_deleted: bool = False) -> tuple[int, _Executable]:
    with (pid / "stat").open("rb") as stream:
        row = stream.read(4096)
    # The process name in parentheses may itself contain spaces and ')'.
    prefix, sep, fields = row.rpartition(b") ")
    parts = fields.split()
    if not sep or prefix.partition(b" (")[0] != os.fsencode(pid.name) or len(parts) <= 19:
        raise ValueError("Incomplete process identity")
    started = int(parts[19])  # starttime is field 22, counting pid and comm.
    link = pid / "exe"
    path = link.readlink()
    info = link.stat()
    if (not path.is_absolute() or not S_ISREG(info.st_mode)
            or (path.name.endswith(" (deleted)") and not (allow_deleted and info.st_nlink == 0))):
        raise ValueError("Unidentifiable process executable")
    return started, _Executable(path, info.st_dev, info.st_ino)


def _fd_matches(fds: dict[Path, str], deadline: float) -> bool:
    for fd, target in fds.items():
        if monotonic() >= deadline:
            raise TimeoutError
        if os.readlink(fd) != target:
            return False
    return True


@dataclass(frozen=True, slots=True)
class _Holder:
    pid: Path
    identity: tuple[int, _Executable]
    fds: dict[Path, str]

    def stable(self, deadline: float) -> bool:
        return (monotonic() < deadline and _process_identity(self.pid) == self.identity
                and _fd_matches(self.fds, deadline) and _process_identity(self.pid) == self.identity)


HolderCheck = Callable[[Path, Path], bool]


def identified_holders(port: int, inodes: frozenset[str], binary: Path | None, deadline: float,
                       *, identify: HolderCheck | None = None) -> bool:
    """Require at least one stable approved holder per selected listener inode."""
    registered = _registered_exe(binary)
    targets = {f"socket:[{inode}]" for inode in inodes}
    covered: set[str] = set()
    holders: list[_Holder] = []
    seen_fds = 0
    with os.scandir(_PROC) as pids:
        for index, entry in enumerate(pids):
            if index >= _MAX_PID_ENTRIES or monotonic() >= deadline:
                raise TimeoutError
            if not entry.name.isascii() or not entry.name.isdecimal():
                continue
            pid = Path(entry.path)
            fds: dict[Path, str] = {}
            try:
                with os.scandir(pid / "fd") as links:
                    for link in links:
                        seen_fds += 1
                        if seen_fds > _MAX_FD_ENTRIES or monotonic() >= deadline:
                            raise TimeoutError
                        try:
                            target = os.readlink(link.path)
                        except (FileNotFoundError, PermissionError):
                            continue
                        if target in targets:
                            fds[Path(link.path)] = target
            except (FileNotFoundError, PermissionError):
                pass  # Unrelated/inaccessible PIDs need not be inspectable.
            if not fds:
                continue
            # These exact fds must still belong to the same PID generation and
            # executable object on both sides of the re-read. Any visible
            # foreign holder vetoes the result, including a shared descriptor.
            holder = _Holder(pid, _process_identity(pid), fds)
            executable = holder.identity[1]
            if identify is not None:
                if pid.stat().st_uid != os.geteuid() or not identify(pid, executable.path):
                    return False
            elif executable.path.name not in _INFERENCE_BASENAMES and executable != registered:
                return False
            if not holder.stable(deadline):
                return False
            holders.append(holder)
            covered.update(fds.values())
    return (covered == targets and listener_inodes(port, deadline) == inodes
            and all(holder.stable(deadline) and (identify is None or (
                holder.pid.stat().st_uid == os.geteuid() and identify(holder.pid, holder.identity[1].path)
            )) for holder in holders))
