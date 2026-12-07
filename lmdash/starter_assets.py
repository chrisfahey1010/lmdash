"""Shared bounded starter jobs and private storage for the Linux CPU starter."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import gzip
from hashlib import sha256
from http.client import HTTPException, HTTPResponse
import io
from ipaddress import ip_address
from itertools import islice
import os
from pathlib import Path
import platform
import secrets
import shutil
import socket
import ssl
import stat
import sys
import tarfile
from threading import Event, Lock, Thread
from time import monotonic
from typing import BinaryIO, Callable, cast
from urllib.parse import urljoin, urlsplit
from zlib import error as CompressionError

from .runtime_capabilities import StarterAssetId
from .settings import _file_identity, _rename_noreplace, profile_directory


@dataclass(frozen=True)
class Asset:
    id: StarterAssetId
    filename: str
    url: str
    source_url: str
    revision: str
    source_revision: str
    sha256: str
    size: int
    license: str
    hosts: tuple[str, ...]

    def public(self) -> dict:
        result = asdict(self)
        del result['hosts']
        return result


_ENGINE_RELEASES = 'https://github.com/ggml-org/llama.cpp/releases'
_ENGINE_TAG = 'b12359'
_ENGINE_ARCHIVE = f'llama-{_ENGINE_TAG}-bin-ubuntu-x64.tar.gz'
ENGINE = Asset(
    'llama-cpu', _ENGINE_ARCHIVE, f'{_ENGINE_RELEASES}/download/{_ENGINE_TAG}/{_ENGINE_ARCHIVE}',
    f'{_ENGINE_RELEASES}/tag/{_ENGINE_TAG}', _ENGINE_TAG, 'b1b770d90d94cad9e9ea5b993bdbc383a522fb28',
    '0bc1f091e8916102b6d8f2cf944233a620e90a0f856c72d0ce41150c65c2e72e', 23311084, 'MIT',
    ('github.com', 'release-assets.githubusercontent.com'),
)
_MODEL_REPO = 'https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF'
_MODEL_REVISION = '9217f5db79a29953eb74d5343926648285ec7e67'
_MODEL_FILE = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
MODEL = Asset(
    'qwen-cpu', _MODEL_FILE, f'{_MODEL_REPO}/resolve/{_MODEL_REVISION}/{_MODEL_FILE}?download=true',
    f'{_MODEL_REPO}/tree/{_MODEL_REVISION}', _MODEL_REVISION, _MODEL_REVISION,
    '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db', 491400032, 'Apache-2.0',
    ('huggingface.co', 'us.aws.cdn.hf.co', 'cas-bridge.xethub.hf.co'),
)
ENGINE_DIR = f'llama-{ENGINE.revision}'
ENGINE_BIN = 'llama-server'
MANUAL_BINARY = f'engines/{ENGINE_DIR}/{ENGINE_BIN}'

_CHUNK = 256 * 1024
_STAGING = '.lmdash-incomplete-download'
if os.name == 'posix':
    _FILE_FLAGS = os.O_NOFOLLOW | os.O_NOCTTY | os.O_NONBLOCK

# From the checksum-verified b12359 archive. Install the text server, its
# $ORIGIN dependencies, CPU backends, and license; not the other tools or RPC.
# Install versioned libraries as regular files under their exact ELF SONAME.
_ENGINE_MEMBERS = {
    'LICENSE': (1078, '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d'),
    'libggml-base.so.1.0.0': (937456, '10abbb3b99f8f6bc661ce371f1cd53a8c8b2ea5d487f5c6c66362c6c06825572'),
    'libggml-cpu-alderlake.so': (1455560, '8b658da18abbf3e00035f094e3577308e17fe94537876e3311be17324a673913'),
    'libggml-cpu-cannonlake.so': (1614480, 'ce45be654d6a9db4fd703cb9471838b41ee446279600686acceb0220668239d0'),
    'libggml-cpu-cascadelake.so': (1630568, '79ba6d0ada8f6e687310b2f9bb4ec5e5e801c36c2df0d7df311da3c9f2f605f1'),
    'libggml-cpu-cooperlake.so': (1630640, 'ecbc9949341f86ffcb9a03ae120edde0743f17d69a935159d29099745214a102'),
    'libggml-cpu-haswell.so': (1455560, '84cd6665e5159ec4bfeab4396be4f7376eb6a900d1c85e4e9b71651712d624d4'),
    'libggml-cpu-icelake.so': (1630568, '4d2dcb98a9767959877c17313658819b902ebf795926a7d3f96b8dd693c91fa6'),
    'libggml-cpu-ivybridge.so': (1395272, 'a241343bdc775bb4b5dfbcd5a2a3b8e480483c3e7e3f85b0e3a04da13f84c2d5'),
    'libggml-cpu-piledriver.so': (1391176, 'e68c0afcc09c6f5686f1bea4d549b914f5c85e50becce3c0efacc403519d03fe'),
    'libggml-cpu-sandybridge.so': (1364536, '1a3aa7e65ccd2a01c73aea01c8d83bcff7cd4e5997dc7c408e30df6988de1052'),
    'libggml-cpu-sapphirerapids.so': (1896936, '8439c84e7a8a8cad054b742744891e3aacc4253d8a92cf7e08104f035039449d'),
    'libggml-cpu-skylakex.so': (1614480, '5a4bca5870a4fe3ed4baa9086336ae42c99c21e0e2edc3ed26ec09e688427ab9'),
    'libggml-cpu-sse42.so': (976272, '1b049bc190a616c4bf8fbb8c401d90c233d8ec352d1271440980f186f9e82eb1'),
    'libggml-cpu-x64.so': (972296, 'e848c48a412f32144b5b4db23f1650f9f3bb93a35a03df1d1dab05795011f821'),
    'libggml-cpu-zen4.so': (1630640, '652efed2a8a93680bb3bfc9ee0cd95a0689d125e5304964252dd81b7aa97561a'),
    'libggml.so.1.0.0': (51040, '405441c70127eb7fbf000ee9681a8ef9e4a540f151bed57d1475b8115b6b46d4'),
    'libllama-common.so.1.0.0': (6910288, '815245fc1f463a246c57e0a852c2a28603d83105c8796b2aec1649897ec92763'),
    'libllama-server-impl.so': (8498728, 'a2341ad7ef080e98ea20370f853f18179c5280f717c5c074a793089484083159'),
    'libllama.so.1.0.0': (5470920, '68afafad948a419d573717ff9c0de1571fcb5abd15349ddf2d2389b760a9e905'),
    'libmtmd.so.1.0.0': (2341720, 'b37cbea062e56075038662fb255c9ab2cc2f6a96f643ceb970e45648d58f51cf'),
    ENGINE_BIN: (17864, 'cf07a7d6b6d2c61064105cc0a81360cb5830aacd3d1a949b80eaea3a96fa409f'),
}
MANUAL_ENGINE = _ENGINE_MEMBERS[ENGINE_BIN]
MANUAL_MODEL = MODEL.size, MODEL.sha256
_IGNORED_FILES = frozenset('''
    ggml-rpc-server libggml-rpc.so libllama-batched-bench-impl.so libllama-bench-impl.so
    libllama-cli-impl.so libllama-completion-impl.so libllama-fit-params-impl.so
    libllama-perplexity-impl.so libllama-quantize-impl.so llama llama-batched-bench
    llama-bench llama-cli llama-completion llama-connect llama-fit-params llama-gemma3-cli
    llama-gguf-split llama-imatrix llama-llava-cli llama-minicpmv-cli llama-mtmd-cli
    llama-mtmd-debug llama-perplexity llama-quantize llama-qwen2vl-cli llama-results
    llama-tokenize llama-tts
'''.split())
_IGNORED_LINKS = {name: target for base in ('libggml', 'libggml-base', 'libllama', 'libllama-common', 'libmtmd')
                  for name, target in ((base + '.so', base + '.so.1'), (base + '.so.1', base + '.so.1.0.0'))}


class _Rejected(RuntimeError):
    """A controlled error safe to include in job status (no URLs or paths)."""


class RejectedCachedAsset(_Rejected):
    def __init__(self, asset_id: StarterAssetId):
        label = 'engine directory' if asset_id == ENGINE.id else 'model file'
        super().__init__(f'The existing starter {label} failed verification. LMDash left it untouched.')
        self.hint = {'asset_id': asset_id}


class _Cancelled(Exception):
    pass


@dataclass(frozen=True)
class _Budget:
    deadline: float
    cancelled: Event

    def check(self) -> float:
        if self.cancelled.is_set():
            raise _Cancelled
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def socket_timeout(self) -> float:
        return min(self.check(), 8)


_DNS_SLOT = Lock()


def _resolve(host: str, budget: _Budget) -> list:
    # libc DNS cannot be interrupted by a socket timeout. Bound its caller
    # and don't accumulate resolver threads if the system resolver wedges.
    if not _DNS_SLOT.acquire(blocking=False):
        raise _Rejected('The system resolver is busy. Try the download again shortly.')
    ready = Event()
    addresses: list = []

    def lookup():
        try:
            addresses.extend(socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM))
        except OSError:
            pass
        finally:
            _DNS_SLOT.release()
            ready.set()

    Thread(target=lookup, daemon=True, name='lmdash-starter-dns').start()
    limit = monotonic() + budget.socket_timeout()
    while not ready.wait(min(0.1, budget.check())):
        if monotonic() >= limit:
            raise TimeoutError
    return addresses


def _connect_tls(host: str, budget: _Budget) -> ssl.SSLSocket:
    addresses = _resolve(host, budget)
    if sys.platform == 'win32':
        context = ssl.create_default_context()  # Load Windows' local trust stores.
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations('/etc/ssl/certs/ca-certificates.crt')
    for family, kind, protocol, _, address in addresses[:16]:
        ip = ip_address(address[0])
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if ip.is_multicast or not ip.is_global:
            continue
        raw = socket.socket(family, kind, protocol)
        wrapped = None
        try:
            raw.settimeout(budget.socket_timeout())
            raw.connect(address)
            raw.settimeout(budget.socket_timeout())
            wrapped = context.wrap_socket(raw, server_hostname=host)
            return wrapped
        except ssl.SSLCertVerificationError as exc:
            raise _Rejected('The upstream HTTPS certificate could not be verified.') from exc
        except OSError:
            budget.check()
        finally:
            if wrapped is None:
                raw.close()
    raise _Rejected('Could not connect to the approved upstream download host.')


class _HTTPSReader(io.RawIOBase):
    def __init__(self, peer, budget: _Budget, size: int):
        super().__init__()
        self.peer, self.budget, self.left = peer, budget, size + 128 * 1024

    def makefile(self, _mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.left <= 0:
            raise _Rejected('The upstream response exceeded its wire limit.')
        self.peer.settimeout(self.budget.socket_timeout())
        size = self.peer.recv_into(buffer, min(self.left, len(buffer)))
        self.left -= size
        return size


def _https_chunks(asset: Asset, budget: _Budget):
    url = asset.url
    for _ in range(5):
        if not _valid_url_text(url):
            raise _Rejected('The upstream download returned an unapproved URL.')
        parts = urlsplit(url)
        if parts.scheme != 'https' or parts.netloc not in asset.hosts or parts.fragment:
            raise _Rejected('The upstream download redirected to an unapproved host or scheme.')
        # No proxy, ambient credentials, cookie jar, referrer or redirect handler.
        host = parts.netloc
        target = (parts.path or '/') + (f'?{parts.query}' if parts.query else '')
        request = (f'GET {target} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: LMDash CPU starter\r\n'
                   'Accept-Encoding: identity\r\nConnection: close\r\n\r\n').encode('ascii')
        with _connect_tls(host, budget) as peer:
            peer.settimeout(budget.socket_timeout())
            peer.sendall(request)
            source = cast(socket.socket, _HTTPSReader(peer, budget, asset.size))
            with HTTPResponse(source, method='GET') as response:
                response.begin()
                if response.headers.defects:
                    raise _Rejected('Upstream returned malformed download headers.')
                if response.status in (301, 302, 303, 307, 308):
                    locations = response.headers.get_all('Location', [])
                    if len(locations) != 1 or not _valid_url_text(locations[0]):
                        raise _Rejected('Upstream returned an invalid download redirect.')
                    url = urljoin(url, locations[0])
                    continue
                if response.status != 200:
                    raise _Rejected(f'Upstream returned HTTP {response.status}. Try again later.')
                if (response.headers.get_all('Content-Encoding', []) not in ([], ['identity'])
                        or response.headers.get_all('Transfer-Encoding', [])
                        or response.headers.get_all('Content-Length', []) != [str(asset.size)]):
                    raise _Rejected('Upstream did not advertise the pinned download size and encoding.')
                remaining = asset.size
                while remaining:
                    budget.check()
                    chunk = response.read(min(_CHUNK, remaining))
                    if not chunk:
                        raise _Rejected('The upstream download ended early. Try again.')
                    remaining -= len(chunk)
                    yield chunk
                return
    raise _Rejected('The upstream download exceeded its redirect limit.')


def _valid_url_text(value: str) -> bool:
    return bool(value) and len(value) <= 16384 and all(33 <= ord(char) <= 126 and char != '\\' for char in value)


def _soname(name: str) -> str:
    return name.removesuffix('.0.0') if name.endswith('.so.1.0.0') else name


class _ArchiveReader:
    def __init__(self, source, budget: _Budget):
        self.source, self.budget, self.remaining = source, budget, 60 * 1024 * 1024

    def read(self, size: int) -> bytes:
        self.budget.check()
        if not 0 <= size <= self.remaining:
            raise _Rejected('The engine archive exceeded its unpacked size limit.')
        chunk = self.source.read(size)
        self.remaining -= len(chunk)
        return chunk


def _extract_engine(stage: int, budget: _Budget) -> None:
    os.mkdir(ENGINE_DIR, 0o700, dir_fd=stage)
    output = os.open(ENGINE_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=stage)
    try:
        seen, copied = set(), set()
        with os.fdopen(os.open('payload', os.O_RDONLY | _FILE_FLAGS, dir_fd=stage), 'rb') as payload:
            with gzip.GzipFile(fileobj=payload) as decompressed:
                stream = _ArchiveReader(decompressed, budget)
                with tarfile.open(fileobj=cast(BinaryIO, stream), mode='r|') as archive:
                    for member in archive:
                        budget.check()
                        if len(seen) >= 64 or member.name in seen or member.pax_headers or member.issparse():
                            raise _Rejected('The engine archive contained unexpected metadata or duplicate members.')
                        seen.add(member.name)
                        if member.name == ENGINE_DIR and member.isdir() and not member.size:
                            continue
                        name = member.name.removeprefix(ENGINE_DIR + '/')
                        if name == member.name or '/' in name or name in ('', '.', '..'):
                            raise _Rejected('The engine archive contained an unexpected path.')
                        if member.issym() and not member.size and _IGNORED_LINKS.get(name) == member.linkname:
                            continue  # The exact upstream aliases are recognized but never created.
                        if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                            raise _Rejected('The engine archive contained an unexpected member type.')
                        if name in _IGNORED_FILES and 0 <= member.size <= 10 * 1024 * 1024:
                            continue
                        if name not in _ENGINE_MEMBERS or member.size != _ENGINE_MEMBERS[name][0]:
                            raise _Rejected('The engine archive did not match the reviewed file list.')
                        source = archive.extractfile(member)
                        if source is None:
                            raise _Rejected('The engine archive was incomplete.')
                        with source, os.fdopen(os.open(_soname(name), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS,
                                                       0o700 if name == ENGINE_BIN else 0o600, dir_fd=output), 'wb') as file:
                            hashed = sha256()
                            while block := source.read(_CHUNK):
                                budget.check()
                                file.write(block)
                                hashed.update(block)
                            if hashed.hexdigest() != _ENGINE_MEMBERS[name][1]:
                                raise _Rejected('An engine file failed its SHA-256 check.')
                            file.flush()
                            os.fsync(file.fileno())
                        copied.add(name)
                if copied != _ENGINE_MEMBERS.keys() or ENGINE_DIR not in seen:
                    raise _Rejected('The engine archive was missing reviewed files.')
        os.fsync(output)
    finally:
        os.close(output)


def _regular(directory: int, name: str) -> tuple[int, tuple[int, ...]]:
    fd = os.open(name, os.O_RDONLY | _FILE_FLAGS, dir_fd=directory)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o7077):
        os.close(fd)
        raise _Rejected('Starter storage already contains a file that LMDash cannot safely use.')
    return fd, _file_identity(info)


def _signature(directory: int, name: str, size: int) -> tuple[int, ...]:
    fd, identity = _regular(directory, name)
    os.close(fd)
    if identity[4] != size:
        raise _Rejected('An existing starter file does not match the pinned download.')
    return identity


def _verify_file(directory: int, name: str, size: int, digest: str, budget: _Budget) -> tuple[int, ...]:
    fd, identity = _regular(directory, name)
    with os.fdopen(fd, 'rb') as file:
        if identity[4] != size:
            raise _Rejected('An existing starter file does not match the pinned download.')
        hashed = sha256()
        remaining = size
        while remaining:
            budget.check()
            chunk = file.read(min(_CHUNK, remaining))
            if not chunk:
                break
            hashed.update(chunk)
            remaining -= len(chunk)
        verified = not remaining and hashed.hexdigest() == digest and _file_identity(os.fstat(fd)) == identity
        # The last read or hash can use up the budget, even with no next chunk.
        budget.check()
        if not verified:
            raise _Rejected('An existing starter file failed verification. LMDash did not replace it.')
    return identity


class StarterAssets:
    """One opt-in background job per profile; no work until an explicit action."""

    def __init__(self, data: Path, *, chunks=None):
        self.root = data / 'starter-assets'
        self._chunks = chunks
        self._lock = Lock()
        self._job: dict | None = None
        self._cancel = Event()
        self._shutting_down = False

    @staticmethod
    def supported() -> bool:
        return platform.system() == 'Linux' and platform.machine() == 'x86_64'

    @staticmethod
    def _assets() -> tuple[Asset, Asset]:
        return ENGINE, MODEL

    _unsupported = 'This CPU starter requires Linux on a 64-bit Intel or AMD processor.'

    @property
    def engine_path(self) -> Path:
        return self.root / ENGINE_DIR / ENGINE_BIN

    @property
    def model_path(self) -> Path:
        return self.root / MODEL.filename

    def _target_name(self, asset_id: StarterAssetId) -> str:
        return ENGINE_DIR if asset_id == ENGINE.id else MODEL.filename

    @contextmanager
    def _existing(self, root: int, asset_id: StarterAssetId):
        # The fixed destination itself must exist before turning a failure into
        # recovery advice. Do not follow aliases at that name.
        os.stat(self._target_name(asset_id), dir_fd=root, follow_symlinks=False)
        try:
            yield
        except TimeoutError:
            raise
        except (OSError, _Rejected):
            raise RejectedCachedAsset(asset_id) from None

    def engine_signature(self, budget: _Budget | None = None) -> tuple:
        with (profile_directory(self.root, private=True) as root, self._existing(root, ENGINE.id),
              profile_directory(self.engine_path.parent, private=True) as directory):
            with os.scandir(directory) as entries:
                names = {entry.name for entry in islice(entries, len(_ENGINE_MEMBERS) + 1)}
            if names != {_soname(name) for name in _ENGINE_MEMBERS}:
                raise _Rejected('The starter engine directory does not contain exactly the expected files.')
            signatures = tuple(
                _verify_file(directory, _soname(name), size, digest, budget) if budget else
                _signature(directory, _soname(name), size)
                for name, (size, digest) in _ENGINE_MEMBERS.items()
            )
            if not signatures[tuple(_ENGINE_MEMBERS).index(ENGINE_BIN)][5] & stat.S_IXUSR:
                raise _Rejected('The starter engine is not executable.')
            return signatures

    def model_signature(self, budget: _Budget | None = None) -> tuple:
        with profile_directory(self.root, private=True) as directory, self._existing(directory, MODEL.id):
            if budget is not None:
                return _verify_file(directory, MODEL.filename, MODEL.size, MODEL.sha256, budget)
            return _signature(directory, MODEL.filename, MODEL.size)

    def verify_engine(self, budget: _Budget | None = None) -> tuple:
        return self.engine_signature(budget or _Budget(monotonic() + 10, Event()))

    def verify_model(self) -> tuple:
        return self.model_signature(_Budget(monotonic() + 15, Event()))

    def recovery_location(self, asset_id: StarterAssetId) -> dict[str, str]:
        # Recheck the explicit request rather than resolving a stale hint or an
        # arbitrary path. No binary execution and no changes to either asset.
        try:
            if asset_id == ENGINE.id:
                self.verify_engine()
            else:
                self.verify_model()
        except RejectedCachedAsset:
            if str(self.root).isprintable():
                return {'asset_id': asset_id, 'folder': str(self.root), 'name': self._target_name(asset_id)}
        except (OSError, ValueError):
            pass
        raise _Rejected('No rejected starter asset could be confirmed. Choose Check again before retrying.')

    def job(self) -> dict | None:
        with self._lock:
            return self._job.copy() if self._job is not None else None

    def start(self, ids: list[str]) -> dict:
        assets = {asset.id: asset for asset in self._assets()}
        if not ids or len(ids) > len(assets) or any(key not in assets for key in ids) or len(set(ids)) != len(ids):
            raise ValueError('Choose distinct built-in CPU starter asset IDs.')
        if not self.supported():
            raise RuntimeError(self._unsupported)
        selected = tuple(assets[key] for key in ids)
        with self._lock:
            if self._shutting_down:
                raise RuntimeError('LMDash is quitting. Reopen it before downloading the starter.')
            if self._job and self._job['state'] in ('downloading', 'cancelling'):
                raise RuntimeError('A CPU starter download is already in progress.')
            self._cancel = Event()
            self._job = {'id': secrets.token_hex(16), 'state': 'downloading', 'received': 0,
                         'total': sum(asset.size for asset in selected), 'error': None}
            self._start_worker(selected, self._cancel)
            return self._job.copy()

    def _start_worker(self, selected, cancelled):
        Thread(target=self._run, args=(selected, cancelled), daemon=True, name='lmdash-starter-download').start()

    def guard_shutdown(self, close_run_gate: Callable[[], None]) -> None:
        with self._lock:
            if self._job and self._job['state'] in ('downloading', 'cancelling'):
                raise RuntimeError('A starter download is still active. Wait for it, or cancel it in Setup and retry Quit.')
            close_run_gate()
            self._shutting_down = True

    def cancel(self, job_id: str) -> dict:
        with self._lock:
            if self._job is None or self._job['id'] != job_id:
                raise RuntimeError('This download changed. Refresh before cancelling.')
            if self._job['state'] == 'downloading':
                self._cancel.set()
                self._job['state'] = 'cancelling'
            return self._job.copy()

    def _progress(self, size: int) -> None:
        with self._lock:
            assert self._job is not None
            self._job['received'] += size

    def _run(self, selected: tuple[Asset, ...], cancelled: Event) -> None:
        failed = 'The starter download was interrupted or could not be saved. Check your connection and available disk space, then try again.'
        state, error = 'failed', failed
        recovery = None
        try:
            if cancelled.is_set():
                raise _Cancelled
            with self._job_root() as root:
                for asset in selected:
                    # A slow first asset does not eat into the next one's budget.
                    # Use the same deadline through verification and engine extraction.
                    minutes = 10 if asset.id == ENGINE.id else 45
                    budget = _Budget(monotonic() + minutes * 60, cancelled)
                    budget.check()
                    self._install(root, asset, budget)
        except _Cancelled:
            state = 'cancelled'
        except TimeoutError:
            state, error = 'failed', 'The starter download timed out. Try again.'
        except RejectedCachedAsset as exc:
            error, recovery = str(exc), exc.hint
        except _Rejected as exc:
            state, error = 'failed', str(exc)
        except (OSError, ValueError, HTTPException, tarfile.TarError, EOFError, CompressionError):
            pass
        else:
            state, error = 'complete', None
        finally:
            with self._lock:
                assert self._job is not None
                if cancelled.is_set():
                    state, error, recovery = 'cancelled', None, None
                self._job.update(state=state, error=error)
                if recovery is not None:
                    self._job['recovery'] = recovery

    @contextmanager
    def _job_root(self):
        import fcntl

        with profile_directory(self.root, create=True, private=True) as root:
            try:
                fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise _Rejected('Another LMDash process is downloading to this profile.') from exc
            # This name is reserved under the private, locked starter directory.
            # A process exit can leave it behind; never follow aliases when cleaning up.
            self._clean_staging(root)
            yield root

    @staticmethod
    def _clean_staging(root: int) -> None:
        try:
            info = os.stat(_STAGING, dir_fd=root, follow_symlinks=False)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise _Rejected('Starter staging is not a private directory. LMDash left it untouched.')
        shutil.rmtree(_STAGING, dir_fd=root)

    def _install(self, root: int, asset: Asset, budget: _Budget) -> None:
        engine = asset.id == ENGINE.id
        target = self._target_name(asset.id)
        try:
            os.stat(target, dir_fd=root, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if engine:
                self.verify_engine(budget)
            else:
                with self._existing(root, asset.id):
                    _verify_file(root, target, asset.size, asset.sha256, budget)
            self._progress(asset.size)
            return
        os.mkdir(_STAGING, 0o700, dir_fd=root)
        try:
            stage = os.open(_STAGING, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
            try:
                self._download(stage, asset, budget)
                if engine:
                    _extract_engine(stage, budget)
                source = ENGINE_DIR if engine else 'payload'
                with profile_directory(self.root, private=True) as current:
                    if not os.path.samestat(os.fstat(current), os.fstat(root)):
                        raise _Rejected('Starter storage changed during the download.')
                with self._lock:
                    budget.check()
                    # Atomic rename without replacement, even if a target appeared during transfer.
                    _rename_into(stage, source, root, target)
                os.fsync(root)
            finally:
                os.close(stage)
        finally:
            self._clean_staging(root)

    def _download(self, stage: int, asset: Asset, budget: _Budget) -> None:
        fd = os.open('payload', os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS, 0o600, dir_fd=stage)
        with os.fdopen(fd, 'wb') as file:
            self._download_into(file.write, asset, budget)
            file.flush()
            os.fsync(file.fileno())

    def _download_into(self, write: Callable[[bytes], int], asset: Asset, budget: _Budget) -> None:
        hashed, remaining = sha256(), asset.size
        for chunk in (self._chunks or _https_chunks)(asset, budget):
            budget.check()
            remaining -= len(chunk)
            if remaining < 0:
                raise _Rejected('The upstream download exceeded the pinned size.')
            write(chunk)
            hashed.update(chunk)
            self._progress(len(chunk))
        if remaining:
            raise _Rejected('The upstream download ended early. Try again.')
        if hashed.hexdigest() != asset.sha256:
            raise _Rejected('The upstream download failed its SHA-256 check. No unverified files were installed.')


def _rename_into(stage: int, source: str, root: int, target: str) -> None:
    # The existing no-clobber rename supports descriptor-relative source paths.
    # stage is checked against that name so a renamed staging directory cannot publish.
    if not os.path.samestat(os.fstat(stage), os.stat(_STAGING, dir_fd=root, follow_symlinks=False)):
        raise _Rejected('Starter staging changed during the download.')
    try:
        _rename_noreplace(root, f'{_STAGING}/{source}', target)
    except FileExistsError as exc:
        raise _Rejected('A starter destination appeared during the download. It was not replaced.') from exc
