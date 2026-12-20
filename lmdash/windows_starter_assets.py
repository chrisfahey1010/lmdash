"""Opt-in Windows CPU starter assets and shared native engine-cache guards."""

from abc import ABC, abstractmethod
from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
from dataclasses import dataclass, replace
from hashlib import sha256
import io
from pathlib import Path
import secrets
import struct
import sys
from threading import Event, Thread
from time import monotonic
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from . import starter_assets as shared
from . import windows_profile as ntfs
from .settings import CHECKOUT, UnsafeProfile

MODEL = shared.MODEL
_ENGINE_ARCHIVE = 'llama-b13504-bin-win-cpu-x64.zip'
ENGINE = WINDOWS_ENGINE = replace(
    shared.ENGINE, filename=_ENGINE_ARCHIVE,
    url=f'https://github.com/ggml-org/llama.cpp/releases/download/b13504/{_ENGINE_ARCHIVE}',
    sha256='f8647c89d4667cfcde779ac2b748cf200972604cb6e3ecda672c04af958f2226', size=27_716_421,
)
ENGINE_DIR = f'llama-{ENGINE.revision}-win-cpu-x64'
ENGINE_BIN = 'llama-server.exe'

# All 52 flat entries in the verified CPU ZIP, also present byte-for-byte in
# the b13504 Vulkan ZIP. The two stores never share installed files.
_REVIEWED_COMMON_MEMBERS = {
    'ggml-base.dll': (889856, 'fabafba32a6b6b6e535bbd20ccfcc6351344729c8474e1f370ca3b902091f3a1'),
    'ggml-cpu-alderlake.dll': (1545216, '4fde5c357d86ec6e10bb834eb4a33753da564ac14a6763165b45e1884c0a6144'),
    'ggml-cpu-cannonlake.dll': (1782784, '107d76c35b00c62f48ff9371b21b367a9c70b6de46505d70faefdae879d11c31'),
    'ggml-cpu-cascadelake.dll': (1750016, '9af2f0034f662973ce03088093d8279beeed029b4116105dac313146b6f71470'),
    'ggml-cpu-cooperlake.dll': (1759744, '70c23c6dfd20d536492cbca60c93e596d05eb1015179e07085e14e20b600a38d'),
    'ggml-cpu-haswell.dll': (1553920, '73c740a58a3c735dc5e831585af6811bc5a9669a28736143cc7156966bb9c224'),
    'ggml-cpu-icelake.dll': (1761280, '3be91255e051f3c7dfaa5946dd93ccef737b27e5e2cbab3838dd18e3d69d1de5'),
    'ggml-cpu-ivybridge.dll': (1419264, 'f5b89e54b8cd317ba552d8ebbadbf36a56e6c19818e74054253b4af5152db066'),
    'ggml-cpu-piledriver.dll': (1415168, 'c3e2d0603b55e117fe765edb207d7b27e0eb5809601b794cd368bce8bdbae3e9'),
    'ggml-cpu-sandybridge.dll': (1391616, '41f31766e34f9c964b663390b73326544eeecf26baf0454e67323a93e005ad0c'),
    'ggml-cpu-sapphirerapids.dll': (2039808, '6c2b216c9dd035333d0978ec0670f6954b0c52124b7631a76cfaa82278f33050'),
    'ggml-cpu-skylakex.dll': (1774592, '6dad67bc6db49ea269a507a6993b3f4f49d6972431f6f6e8c57abd8c75e499b6'),
    'ggml-cpu-sse42.dll': (1013760, '866b9aeca3b9a50911485350e804479e50b9d0fbb75df74a6f00951943919ef7'),
    'ggml-cpu-x64.dll': (1001472, '5795b913334b0854e22b4510ffb94ba931c7d2fb4ee0b87fe350479625e810fa'),
    'ggml-cpu-zen4.dll': (1770496, '3676c4c12b3c1df4c055a4fb968d96bd0f5cc877637d9de86450e2d0f4e0a2a9'),
    'ggml-rpc-server.exe': (121344, '2ad7220a40c7f40b0fbc7c97e70e37a3582a3aa064ee16d51cdb0ff27107e686'),
    'ggml-rpc.dll': (253952, '729ed8d93758e6daecf94243218f8c260768bcc5bb0055027d4baacf695ce6a5'),
    'ggml.dll': (78848, '5dd529a69cfdd9cc4a57c78a0cbaa82c508bd506a9c72858ed26c18f99692e5f'),
    'libomp.dll': (856064, '1e4222f195d84e7355109d778e751dfe3c085e42c947f7fe3d7853181329dd40'),
    'LICENSE-LLVM-OpenMP': (19741, 'fdad1758a9e1f9d5a81e18879b3406772115edc92c24bfa36b70c654f325e8e4'),
    'llama-batched-bench-impl.dll': (62976, 'b9074ba3f8ffab846364cdc9ae0ef062de2636601b9c1b2ef95851b1b2df4a87'),
    'llama-batched-bench.exe': (10240, 'cb824a2a93978d6c50e3d27b8c673c4f4ef5f42dfce364316a004e60300a38cd'),
    'llama-bench-impl.dll': (409088, 'e4f038d1d3788b1a23de576b86c9b3ce00e7820f9e157b640a83b97bca3848f0'),
    'llama-bench.exe': (9728, '08d2c2feeb15e19f9eb7b466b2015e0faad034cf99ac2560ca17eeb26eb857f3'),
    'llama-cli-impl.dll': (3441152, '936f9269bb6efb0803c3e038f60a12b5b39d372802ecdb84c73bd3ff4b608b28'),
    'llama-cli.exe': (9728, '7d713f836a876f204c60d32dabb6760cade1b99d0969d488f1ee48069b06a566'),
    'llama-common.dll': (8945152, 'd3c60a1559caa4a87966d2d713e9814dfade07d27bb097b144a1c70e7c1c30a4'),
    'llama-completion-impl.dll': (142848, '3c0ff84b1949c50065a312715e15ad47c5fdf4a04d8fe0e974bfb0455cccb6bf'),
    'llama-completion.exe': (10240, 'c544c9a7bc39f017f986897d4d28c24a52709863e350f08dceec9452a2aabe7a'),
    'llama-connect.exe': (11804160, 'b3d08d4e2fdc4e27722903bf7716c47b2caad6fa9790d211f172acaf0055a82b'),
    'llama-fit-params-impl.dll': (48640, 'a954fe9c184b60bec3bafc95dbd74ccdfc7b2349636ad18c9b50d439ba85027e'),
    'llama-fit-params.exe': (10240, '64e048c2c1688e3dec0207dbcc3caaf9071f2ae6629a919994d4870c72cb6445'),
    'llama-gemma3-cli.exe': (27648, '74574034b22a869e68816162740ffcb259d75ee74e7fbfdfddc2507fa8d37a80'),
    'llama-gguf-split.exe': (61952, 'aead789e1c6d540df8e572cf65bb9e5294983f78d1cc0af288b4952ca1f711a6'),
    'llama-imatrix.exe': (337920, '1eb8290f8c1f6ede5485c21a36bd4d00e45236e93ce4bdb1695b8be774c1e880'),
    'llama-llava-cli.exe': (27648, '74574034b22a869e68816162740ffcb259d75ee74e7fbfdfddc2507fa8d37a80'),
    'llama-minicpmv-cli.exe': (27648, '74574034b22a869e68816162740ffcb259d75ee74e7fbfdfddc2507fa8d37a80'),
    'llama-mtmd-cli.exe': (99840, '1d8418b94d2a2a4ef90910b703f3302adbf600c54344fd330af685ad512db2cd'),
    'llama-mtmd-debug.exe': (57856, '224a4437695363b171e48ebb7d0a1b11a54686597060fa94179ca77af5975ce0'),
    'llama-perplexity-impl.dll': (199168, '93c58ff45109cc25155b574b0e25962204f417925f029e819e5e8a7c4651a956'),
    'llama-perplexity.exe': (10240, '28ac1c65c266081d022e727b478a7d7f5ae08969e8e1f25c7f51d63275aadf12'),
    'llama-quantize-impl.dll': (175104, 'e80b0994e5e8754712174b46e748920a9614502b05e8161991b9af1fcc1783ee'),
    'llama-quantize.exe': (10240, '5e7511659ce17374764c3bcaf6bbec94e9122100d647777881f46de08170df57'),
    'llama-qwen2vl-cli.exe': (27648, '74574034b22a869e68816162740ffcb259d75ee74e7fbfdfddc2507fa8d37a80'),
    'llama-results.exe': (48640, '9bb3cbfa8da2502eac6cc4d7b087b570be1c6dbe4b22df4dc1b6b91745b5ada1'),
    'llama-server-impl.dll': (10650112, 'a2638c37743c1480b6070a673e6ed2244924e20cc0461160ecd02c0fced644ee'),
    'llama-server.exe': (10240, '6a4ddfbfd79c64297df957d0cb8b7e5d51ef626b3594a0330b34486fa1b63552'),
    'llama-tokenize.exe': (60928, '2e4f4046ec1993ca882a1e2da75f128c661b90bb0ef4e9e6d190c7775720e514'),
    'llama-tts.exe': (50176, '960cb60d49bcc72d6d9134c0a8bb162b89adcfd5d5f6dde4c3bb8d06ffa335d1'),
    'llama.dll': (4687360, '8e7f36644151ea3bd15ff5776e53a34845c2c568e08f5a5efd1a001b1a3e9be0'),
    'llama.exe': (3521024, 'ece69740f203106f5f9fc51132ab5a13a318b1cc9cb87b4c723c8a8edf0438cd'),
    'mtmd.dll': (3505664, '4980581fd06c26af8a548f794c00aff3b25cb05fae176f0c8e04bdae79ee3384'),
}

# llama-server's PE imports and the dynamically selected CPU backends. The
# other tool launchers and their DLLs (including RPC) are checked but not saved.
_REVIEWED_SERVER_NAMES = frozenset(name for name in _REVIEWED_COMMON_MEMBERS if name.startswith('ggml-cpu-')) | {
    ENGINE_BIN, 'ggml-base.dll', 'ggml.dll', 'libomp.dll', 'llama-common.dll',
    'llama-server-impl.dll', 'llama.dll', 'mtmd.dll', 'LICENSE-LLVM-OpenMP',
}
_ZIP_MEMBERS = _REVIEWED_COMMON_MEMBERS
_INSTALLED_ZIP_NAMES = _REVIEWED_SERVER_NAMES

# The ZIP only ships the LLVM OpenMP license. Also retain the exact upstream
# MIT license from ENGINE.source_revision, without fetching another asset.
_MIT_LICENSE = b'''MIT License

Copyright (c) 2023-2026 The ggml authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
'''
_MIT_LICENSE_ID = (1078, '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d')


def _known_zip_extra(extra: bytes) -> bool:
    # Empty metadata or the upstream NTFS timestamp block, without other tags.
    return not extra or (len(extra) == 36 and extra[:12] == struct.pack('<HHIHH', 10, 32, 0, 1, 24))


def _hash_copy(read, size, digest, budget, write=None):
    hashed = sha256()
    remaining = size
    while remaining:
        budget.check()
        block = read(min(remaining, shared._CHUNK))
        if not block or len(block) > remaining:
            break
        hashed.update(block)
        if write is not None:
            write(block)
        remaining -= len(block)
    verified = not remaining and not read(1) and hashed.hexdigest() == digest
    budget.check()  # The final read/hash can use the rest of the deadline.
    return verified


def _cpu_zip_metadata(entry):
    return entry.external_attr == 0x20 and entry.create_system == 0 and _known_zip_extra(entry.extra)


def _extract_engine(payload, create_file, budget):
    _extract_reviewed_zip(payload, create_file, budget, _ZIP_MEMBERS, _INSTALLED_ZIP_NAMES, _cpu_zip_metadata)


def _extract_reviewed_zip(payload, create_file, budget, members, installed_names, metadata_ok):
    with ZipFile(payload, 'r') as archive:
        entries = archive.infolist()
        if archive.comment or len(entries) != len(members):
            raise shared._Rejected('The engine archive did not match the reviewed file list.')
        seen = set()
        for entry in entries:
            budget.check()
            name = entry.orig_filename
            expected = members.get(name)
            if (expected is None or entry.filename != name or name.casefold() in seen
                    or entry.file_size != expected[0] or not metadata_ok(entry)
                    or entry.compress_type != ZIP_DEFLATED or entry.flag_bits or entry.comment):
                raise shared._Rejected('The engine archive contained an unreviewed file, size or metadata.')
            seen.add(name.casefold())
        for entry in entries:
            budget.check()
            name = entry.orig_filename
            size, digest = members[name]
            with archive.open(entry) as source:
                if name in installed_names:
                    with create_file(name) as out:
                        verified = _hash_copy(source.read, size, digest, budget, out.write)
                        if not verified:
                            raise shared._Rejected('An engine archive file failed its SHA-256 check.')
                elif not _hash_copy(source.read, size, digest, budget):
                    raise shared._Rejected('An engine archive file failed its SHA-256 check.')
        budget.check()
        with create_file('LICENSE') as out:
            out.write(_MIT_LICENSE)


@dataclass(frozen=True)
class _Directory:
    handle: W.HANDLE
    native: str
    sid: str

    def child(self, name, **options):
        return ntfs._open(name, parent=self.handle, **options)

    def path(self, name):
        return self.native + '\\' + name

    def check(self, handle, name, *, directory=False):
        info = ntfs._file_info(handle, self.path(name), directory=directory)
        ntfs._check_acl(handle, self.sid, directory=directory)
        return info

    def directory(self, stack, name, *, disposition=ntfs._OPEN, descriptor=None, access=0,
                  share=ntfs._SHARE_READ):
        handle = stack.enter_context(self.child(
            name, access=access | ntfs._READ_DATA | ntfs._TRAVERSE | ntfs._READ_CONTROL,
            share=share, disposition=disposition, mkdir=True, descriptor=descriptor,
        ))
        self.check(handle, name, directory=True)
        return _Directory(handle, self.path(name), self.sid)


def _directory_names(directory, budget):
    # Enumerate the held directory itself, not a drive-letter path or re-opened
    # alias. FileNamesInformation has a 12-byte prefix and UTF-16 filename.
    query = ntfs._apis()[2].NtQueryDirectoryFile
    query.restype = W.LONG
    query.argtypes = (W.HANDLE, W.HANDLE, C.c_void_p, C.c_void_p, C.POINTER(ntfs._IoStatusBlock),
                      C.c_void_p, W.ULONG, C.c_int, W.BOOLEAN, C.c_void_p, W.BOOLEAN)
    buf = C.create_string_buffer(4096)
    io_status = ntfs._IoStatusBlock()
    restart = True
    while True:
        if budget is not None:
            budget.check()
        status = query(directory.handle, None, None, None, C.byref(io_status), buf, len(buf), 12,
                       False, None, restart)
        if status & 0xFFFFFFFF == 0x80000006:  # STATUS_NO_MORE_FILES
            return
        ntfs._check_nt(status)
        restart = False
        size = io_status.information
        if not 12 <= size <= len(buf):
            raise UnsafeProfile('Could not read the exact Windows starter directory inventory.')
        offset = 0
        while True:
            next_entry, _, length = struct.unpack_from('<III', buf, offset)
            start = offset + 12
            if not length or length % 2 or start + length > size:
                raise UnsafeProfile('Could not read the exact Windows starter directory inventory.')
            name = buf[start:start + length].decode('utf-16-le', errors='surrogatepass')
            if name not in ('.', '..'):
                yield name
            if next_entry == 0:
                break
            if next_entry < 12 + length or offset + next_entry + 12 > size:
                raise UnsafeProfile('Could not read the exact Windows starter directory inventory.')
            offset += next_entry


@dataclass(frozen=True)
class _NativeFile:
    handle: W.HANDLE

    def read(self, length):
        buf, count = C.create_string_buffer(length), W.DWORD()
        ntfs._check(ntfs._apis()[0].ReadFile(self.handle, buf, length, C.byref(count), None))
        return buf[:count.value]

    def write(self, raw):
        count = W.DWORD()
        ntfs._check(ntfs._apis()[0].WriteFile(self.handle, raw, len(raw), C.byref(count), None))
        if count.value != len(raw):
            raise OSError('Could not write the complete starter file.')
        return count.value

    def flush(self):
        ntfs._check(ntfs._apis()[0].FlushFileBuffers(self.handle))


def _delete(handle):
    delete = W.BOOL(True)
    ntfs._check(ntfs._apis()[0].SetFileInformationByHandle(handle, 4, C.byref(delete), C.sizeof(delete)))


def _rename_sibling(handle, name):
    # FILE_RENAME_INFORMATION with a null RootDirectory and a simple name
    # renames within the current, held directory. No path lookup or clobber.
    class Rename(C.Structure):
        _fields_ = [('replace', W.BOOLEAN), ('root', W.HANDLE), ('length', W.ULONG),
                    # Include the ABI's fixed struct tail padding, not only the name.
                    ('name', W.WCHAR * (len(name) + 2))]

    rename = Rename(False, None, len(name.encode('utf-16-le')), name)
    status = ntfs._apis()[2].NtSetInformationFile(handle, C.byref(ntfs._IoStatusBlock()),
                                                  C.byref(rename), C.sizeof(rename), 10)
    try:
        ntfs._check_nt(status)
    except FileExistsError as exc:
        raise shared._Rejected('A starter destination appeared during the download. It was not replaced.') from exc


class _Stage:
    def __init__(self, directory):
        self.directory = directory
        self.files = {}

    @contextmanager
    def file(self, name):
        with ntfs._private_descriptor(self.directory.sid) as acl, self.directory.child(
            name, access=ntfs._GENERIC_WRITE | ntfs._READ_CONTROL | ntfs._DELETE,
            share=0, disposition=ntfs._CREATE, descriptor=acl,
        ) as handle:
            try:
                self.directory.check(handle, name)
                out = _NativeFile(handle)
                yield out
                out.flush()
                # Stable NTFS volume/index/creation identity for exact cleanup.
                self.files[name] = ntfs._identity(self.directory.check(handle, name))[:5]
            except BaseException:
                _delete(handle)
                raise

    def discard(self):
        # Do not sweep or recurse into anything left by another process.
        for name, identity in self.files.items():
            with self.directory.child(name, access=ntfs._READ_CONTROL | ntfs._DELETE, share=0) as handle:
                if ntfs._identity(self.directory.check(handle, name))[:5] != identity:
                    raise UnsafeProfile('Starter staging changed during the download.')
                _delete(handle)
        _delete(self.directory.handle)


class _WindowsAssetStore(shared.StarterAssets, ABC):
    """Pinned asset store within the native, private dashboard profile.

    The dashboard profile lock serializes cooperating processes. Held handles
    block ordinary writes/renames of approved files and directory replacement;
    as with the profile, this isn't a security boundary against the same user.
    """

    _engine_dir: str

    @staticmethod
    @abstractmethod
    def _engine_files() -> dict[str, tuple[int, str]]:
        """Return the installed inventory in stable signature order."""

    @staticmethod
    @abstractmethod
    def _rejected_engine() -> shared.RejectedCachedAsset:
        """Report confirmed cache rejection without disclosing a path."""

    @staticmethod
    @abstractmethod
    def _extract_zip(payload, create_file, budget):
        """Validate all ZIP members and stage the reviewed server runtime."""

    def __init__(self, data, *, chunks=None):
        super().__init__(data, chunks=chunks)
        self._worker: Thread | None = None

    def _start_worker(self, selected, cancelled):
        # Base start() holds the download mutex. An old worker, if any, has
        # already published a terminal state and has no work left to do.
        if self._worker is not None:
            self._worker.join()
        worker = Thread(target=self._run, args=(selected, cancelled), name='lmdash-starter-download', daemon=False)
        worker.start()
        self._worker = worker

    def begin_shutdown(self):
        with self._lock:
            self._shutting_down = True
            if self._job and self._job['state'] == 'downloading':
                self._cancel.set()
                self._job['state'] = 'cancelling'

    def close(self):
        self.begin_shutdown()
        if self._worker is not None:
            self._worker.join()  # Don't release the profile while NTFS cleanup is still running.

    @staticmethod
    def supported() -> bool:
        if sys.platform != 'win32' or not hasattr(C, 'WinDLL'):
            return False
        kernel = ntfs._apis()[0]
        query = getattr(kernel, 'IsWow64Process2', None)
        if query is None:
            return False
        query.argtypes, query.restype = (W.HANDLE, C.POINTER(W.USHORT), C.POINTER(W.USHORT)), W.BOOL
        process, native = W.USHORT(), W.USHORT()
        return bool(query(kernel.GetCurrentProcess(), C.byref(process), C.byref(native))
                    and process.value == 0 and native.value == 0x8664)  # UNKNOWN (not emulated), AMD64

    @property
    def engine_path(self) -> Path:
        return self.root / self._engine_dir / ENGINE_BIN

    @contextmanager
    def _root(self, *, create=False):
        ntfs._apis()
        drive, *parts = ntfs._local_parts(self.root)
        profile = self.root.parent.parent
        if len(parts) < 3 or profile.is_relative_to(CHECKOUT) or CHECKOUT.is_relative_to(profile):
            raise UnsafeProfile('Asset storage must be inside a private LMDash profile outside the app directory.')
        profile_parts, data_name, root_name = parts[:-2], parts[-2], parts[-1]
        sid = ntfs._user_sid()
        with ExitStack() as stack:
            parent, native = ntfs._directories(stack, drive, profile_parts[:-1])
            chain = _Directory(parent, native, sid)
            directory = chain.directory(stack, profile_parts[-1]).directory(stack, data_name)
            if create:
                with ntfs._private_descriptor(sid, directory=True) as acl:
                    root = directory.directory(stack, root_name, disposition=ntfs._OPEN_IF, descriptor=acl)
            else:
                root = directory.directory(stack, root_name)
            yield root

    @staticmethod
    def _signature(stack, directory, name, expected, budget):
        if budget is not None:
            budget.check()
        handle = stack.enter_context(directory.child(name, access=ntfs._READ_DATA | ntfs._READ_CONTROL,
                                                     share=ntfs._SHARE_READ))
        info = directory.check(handle, name)
        identity = ntfs._identity(info)
        if budget is not None:
            budget.check()
        if (info.size_high << 32 | info.size_low) != expected[0]:
            raise shared._Rejected('An existing file does not match the pinned download.')
        if budget is not None:
            valid = _hash_copy(_NativeFile(handle).read, expected[0], expected[1], budget)
            unchanged = identity == ntfs._identity(directory.check(handle, name))
            budget.check()
            if not valid or not unchanged:
                raise shared._Rejected('An existing file failed its SHA-256 check.')
        return identity

    def _engine_signature(self, stack, root, budget):
        try:
            directory = root.directory(stack, self._engine_dir)
        except (NotADirectoryError, UnsafeProfile):
            if budget is not None:
                budget.check()
            raise self._rejected_engine() from None
        try:
            expected = self._engine_files()
            expected['LICENSE'] = _MIT_LICENSE_ID
            remaining = set(expected)
            for name in _directory_names(directory, budget):
                if name not in remaining:
                    raise shared._Rejected('The engine directory contains an unreviewed entry.')
                remaining.remove(name)
            if remaining:
                raise shared._Rejected('The engine directory is missing a reviewed file.')
            return tuple(self._signature(stack, directory, name, spec, budget) for name, spec in expected.items())
        except (FileNotFoundError, UnsafeProfile, shared._Rejected):
            if budget is not None:
                budget.check()
            raise self._rejected_engine() from None

    def engine_signature(self, budget=None) -> tuple:
        with ExitStack() as stack:
            return self._engine_signature(stack, stack.enter_context(self._root()), budget)

    @contextmanager
    def hold_engine(self, budget=None):
        """Rehash and yield the engine signature; hold the EXE, DLLs and directories."""
        with ExitStack() as stack:
            yield self._engine_signature(stack, stack.enter_context(self._root()),
                                         budget or shared._Budget(monotonic() + 10, Event()))

    def _job_root(self):
        return self._root(create=True)

    def _reuse(self, signature, root, asset, budget):
        with ExitStack() as stack:
            try:
                signature(stack, root, budget)
            except FileNotFoundError:
                return False
            self._progress(asset.size)
            return True

    @staticmethod
    def _stage_name():
        return f'.lmdash-download-{secrets.token_hex(16)}'

    def _install_engine(self, root, asset, budget):
        if not self._reuse(self._engine_signature, root, asset, budget):
            self._install_zip(root, self._stage_name(), self._engine_dir, asset, budget)

    def _install_zip(self, root, temporary, name, asset, budget):
        # The compressed ZIP is capped at its pinned size. Only the extracted
        # reviewed runtime is staged on NTFS; published directories are complete.
        with io.BytesIO() as payload:
            self._download_into(payload.write, asset, budget)
            budget.check()
            payload.seek(0)
            with self._stage_engine(root, temporary, name, budget) as stage:
                try:
                    self._extract_zip(payload, stage.file, budget)
                except BadZipFile as exc:
                    raise shared._Rejected('The pinned Windows engine archive could not be read.') from exc

    @contextmanager
    def _stage_engine(self, root, temporary, name, budget):
        with ExitStack() as stack, ntfs._private_descriptor(root.sid, directory=True) as acl:
            directory = root.directory(stack, temporary, disposition=ntfs._CREATE, descriptor=acl,
                                       access=ntfs._DELETE, share=0)
            stage = _Stage(directory)
            published = False
            try:
                yield stage
                with self._lock:
                    budget.check()
                    if self._shutting_down:
                        raise RuntimeError('LMDash is quitting.')
                    _rename_sibling(directory.handle, name)
                published = True
            finally:
                if not published:
                    stage.discard()

    def matches_local_server(self, binary: Path) -> bool:
        """Filter a held launcher only. The DLLs still require full import review."""
        size, digest = self._engine_files()[ENGINE_BIN]
        if binary.stat().st_size != size:
            return False
        with binary.open('rb') as stream:
            return sha256(stream.read(size + 1)).hexdigest() == digest

    def local_engine(self, path, review_id):
        """Import only pinned bytes; never execute or load DLLs from the supplied path."""
        files = self._engine_files()
        budget = shared._Budget(monotonic() + 30, Event())
        with ExitStack() as held:
            source = held.enter_context(ntfs.hold_local_directory(path))
            identities = []
            for name, (size, digest) in files.items():
                try:
                    file = held.enter_context(ntfs.hold_local_file(source / name))
                    info = file.stat()
                    with file.open('rb') as stream:
                        if not _hash_copy(stream.read, size, digest, budget):
                            raise ValueError(f'{name} does not match {self._engine_dir}.')
                except OSError as exc:
                    raise ValueError(f'Cannot verify {name}. Choose an extracted {self._engine_dir} folder.') from exc
                identities.append((name, digest, info.st_dev, info.st_ino, info.st_mtime_ns))
            key = sha256(repr((str(source), str(self.engine_path), identities)).encode()).hexdigest()
            if review_id is not None:
                if review_id != key:
                    raise RuntimeError('The installation changed. Review it again.')
                with self._lock:
                    if self._shutting_down or self._job and self._job['state'] in ('downloading', 'cancelling'):
                        raise RuntimeError('Engine cache is busy. Retry after the download finishes.')
                try:
                    # Replaying an approved import is a no-op only for an intact cache.
                    self.verify_engine(budget)
                except FileNotFoundError:
                    self._copy_local_engine(source, files, budget)
                    self.verify_engine(budget)
            return {'directory': str(source), 'build': self._engine_dir, 'files': list(files), 'review_id': key}

    def _copy_local_engine(self, source, files, budget):
        with self._root(create=True) as root:
            with self._stage_engine(root, self._stage_name(), self._engine_dir, budget) as stage:
                for name, (size, digest) in files.items():
                    with (source / name).open('rb') as stream, stage.file(name) as out:
                        if not _hash_copy(stream.read, size, digest, budget, out.write):
                            raise RuntimeError('Installation changed during import.')
                with stage.file('LICENSE') as out:
                    out.write(_MIT_LICENSE)


class WindowsStarterAssets(_WindowsAssetStore):
    """Pinned Windows CPU starter engine and model."""

    _unsupported = 'This CPU starter requires native Windows x64 on Intel or AMD.'
    _engine_dir = ENGINE_DIR

    @staticmethod
    def _assets():
        return ENGINE, MODEL

    @staticmethod
    def _engine_files():
        return {name: _ZIP_MEMBERS[name] for name in sorted(_INSTALLED_ZIP_NAMES)}

    @staticmethod
    def _rejected_engine():
        return shared.RejectedCachedAsset(ENGINE.id)

    @staticmethod
    def _extract_zip(payload, create_file, budget):
        _extract_engine(payload, create_file, budget)

    @property
    def model_path(self) -> Path:
        return self.root / MODEL.filename

    def _target_name(self, asset_id):
        return ENGINE_DIR if asset_id == ENGINE.id else MODEL.filename

    def _model_signature(self, stack, root, budget):
        try:
            return self._signature(stack, root, MODEL.filename, (MODEL.size, MODEL.sha256), budget)
        except (UnsafeProfile, shared._Rejected):
            if budget is not None:
                budget.check()
            raise shared.RejectedCachedAsset(MODEL.id) from None

    def model_signature(self, budget=None) -> tuple:
        with ExitStack() as stack:
            return self._model_signature(stack, stack.enter_context(self._root()), budget)

    @contextmanager
    def hold_model(self, budget=None):
        """Rehash and yield the model signature; hold the model and directories."""
        with ExitStack() as stack:
            yield self._model_signature(stack, stack.enter_context(self._root()),
                                        budget or shared._Budget(monotonic() + 15, Event()))

    @contextmanager
    def hold_pair(self, budget=None):
        """Yield (engine signature, model signature), holding both until exit."""
        with self.hold_engine(budget) as engine, self.hold_model(budget) as model:
            yield engine, model

    def recovery_location(self, asset_id):
        if asset_id not in (ENGINE.id, MODEL.id):
            raise ValueError('Choose a built-in CPU starter asset ID.')
        return super().recovery_location(asset_id)

    def _install(self, root, asset, budget):
        if asset.id == ENGINE.id:
            self._install_engine(root, asset, budget)
        elif not self._reuse(self._model_signature, root, asset, budget):
            self._install_model(root, self._stage_name(), MODEL.filename, asset, budget)

    def _install_model(self, root, temporary, name, asset, budget):
        with ntfs._private_descriptor(root.sid) as acl, root.child(
            temporary, access=ntfs._GENERIC_WRITE | ntfs._READ_CONTROL | ntfs._DELETE,
            share=0, disposition=ntfs._CREATE, descriptor=acl,
        ) as handle:
            published = False
            try:
                root.check(handle, temporary)
                destination = _NativeFile(handle)
                self._download_into(destination.write, asset, budget)
                destination.flush()
                with self._lock:
                    budget.check()
                    _rename_sibling(handle, name)
                published = True
            finally:
                if not published:
                    _delete(handle)
