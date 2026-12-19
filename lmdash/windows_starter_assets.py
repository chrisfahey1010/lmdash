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
_ENGINE_ARCHIVE = 'llama-b12359-bin-win-cpu-x64.zip'
ENGINE = WINDOWS_ENGINE = replace(
    shared.ENGINE, filename=_ENGINE_ARCHIVE,
    url=f'https://github.com/ggml-org/llama.cpp/releases/download/b12359/{_ENGINE_ARCHIVE}',
    sha256='837c1655e87df3b66989f4be33a792a1399c785bf259038dc75c900096683e69', size=25_097_509,
)
ENGINE_DIR = f'llama-{ENGINE.revision}-win-cpu-x64'
ENGINE_BIN = 'llama-server.exe'

# All 52 flat entries in the verified CPU ZIP, also present byte-for-byte in
# the b12359 Vulkan ZIP. The two stores never share installed files.
_B12359_COMMON_MEMBERS = {
    'ggml-base.dll': (832000, '20e4986ec6fd88eb61630433ff172e08885f8fecfbd0c1960a5d55c8854019e3'),
    'ggml-cpu-alderlake.dll': (1459200, 'f4bd2a5bd4c99669a5efcbc0edf5326c6f51cf556c3301ae5c8fc2994b913440'),
    'ggml-cpu-cannonlake.dll': (1692160, 'b6a69981682c6e9dfb5fefcfc3677b9e17c112c3c33fc9d59405daa618e63304'),
    'ggml-cpu-cascadelake.dll': (1666048, '488337fb896ac54ec8a74a5e8163b48d8ec4c8e082da4bbb62ebe52139d3b3d8'),
    'ggml-cpu-cooperlake.dll': (1675264, '7d30660f15d288d6da7c1d99ae8418c46f61d1d5036e0082aad6fbf4e461d2bb'),
    'ggml-cpu-haswell.dll': (1464320, '26dbcf80225fe3c56aa750501247cebdc99b791f323c33d0d8fcd2ed7c4bafcb'),
    'ggml-cpu-icelake.dll': (1672192, '0a35f7a655bb74ce2d64cbb64e6817b17f62964b060c6a503d3267b2133199bc'),
    'ggml-cpu-ivybridge.dll': (1345536, '2e83b2aa5ad108445a599fcdd46fafcb227a3d2d66743994434b0bcaacb5a714'),
    'ggml-cpu-piledriver.dll': (1338880, '851474816a574847b264e018de02410f5905359934c2fa2411f7ff3d7706620c'),
    'ggml-cpu-sandybridge.dll': (1314304, '86b1c9114249492b8d39a1a3d9f9717c8969334a4bd12c279b91248a553cb254'),
    'ggml-cpu-sapphirerapids.dll': (1952256, 'b049b5672c3c246bb320ec011c735981628a9369687cfd64a4628c5bad238b3b'),
    'ggml-cpu-skylakex.dll': (1686016, '183413744426f596c67fb206daf2cab17d666e22076e4a6b9a25d301de871d85'),
    'ggml-cpu-sse42.dll': (937472, '5b2f04b3ab1e76b09d887c496eb61b09a0ee4fc77b28c0602e45411906946ccd'),
    'ggml-cpu-x64.dll': (930304, '375434294cb7d22de0bf5da68fe67569fb5f8ca2c11e925850c8be3f52d052fe'),
    'ggml-cpu-zen4.dll': (1681920, 'dae5d12772f0213b6d70a3c4db032146b504dea32b1b35bbcc9dff769edf57f7'),
    'ggml-rpc-server.exe': (117248, '7906482c2d5e3414128027fdb686e623810874361b9de1a88d6307bdf1e02c16'),
    'ggml-rpc.dll': (234496, '2e23f2c0782f5e61428dcc98b905d80fd28c3b9b70304b75c53490c13e1b76d4'),
    'ggml.dll': (78848, '92b081cfb031e2efe5cd2a8c71c872e8a92cb1d4a43619ad6614dc30ad357b80'),
    'libomp.dll': (768000, 'a12116ba72d1d6820407cf30be23da04ce79d6bb8a71a5ee71759c5a1faa6f1c'),
    'LICENSE-LLVM-OpenMP': (19741, 'fdad1758a9e1f9d5a81e18879b3406772115edc92c24bfa36b70c654f325e8e4'),
    'llama-batched-bench-impl.dll': (62464, '85d22b25ca93b0cb313d69a05b945bf7775940d1074adff45bd0103cc4e070d7'),
    'llama-batched-bench.exe': (9728, '974412d639276c492e175a670a8bb09fc9c79eeb85e55c645a07c7a1ae3e8078'),
    'llama-bench-impl.dll': (406016, 'a95e01d0445dfeea1ecc64633adeba15189b02a6a1b6f04e003a654d4b7c6a31'),
    'llama-bench.exe': (9728, '0330f44af741f79f6abd1be26b899e55ed129241927a8bacdd2a2f293a000eee'),
    'llama-cli-impl.dll': (3398656, '67ede23b0e9abd29bbfdd5440df5085c55727344f77d1b8959bcec26fa67f813'),
    'llama-cli.exe': (9728, 'a4d649a308ce2fed0b6ca3f37df7619560624bcd55d26206835dec3ed86c83ab'),
    'llama-common.dll': (8507904, 'a0e0b993dede7c95eb1ca79cdcc2a003f2f79ff59fc129cb46ec5daac80fd057'),
    'llama-completion-impl.dll': (139264, 'f81f830e1e862a955cccbcc64bb24239794251a548b8d0a6147d33db16f25463'),
    'llama-completion.exe': (9728, '6d2307f83c00985e7105737b7e3e2e37cba4063b1bbdd789c96ef17bb2850c18'),
    'llama-connect.exe': (11473920, '9f2bdd778f96971995a80add8d6b2478c156f799933337a19dbf80cdaad21b1d'),
    'llama-fit-params-impl.dll': (48128, 'b2f8f12f59f7176adc0269a94dde0bc42209ad8d8ea853917695a304dfbf99f1'),
    'llama-fit-params.exe': (9728, '1ea5c78d2d4aaf2081b09c03d83d3864e241d037e434906f9fc5e889fba025a8'),
    'llama-gemma3-cli.exe': (27648, 'ff8b136d5453a7b7eb843a05d72a7d0961263d9e60e706bf392f20e97032821a'),
    'llama-gguf-split.exe': (61952, '096fa81179f12dec159ea4ace5df056305f1aa7e6d642f8fd51214ccdb945009'),
    'llama-imatrix.exe': (254976, 'ebf45c280fb0cfacf0eb93d52e0211d0aaaf1605187632a2456cd7cfe5d9f83d'),
    'llama-llava-cli.exe': (27648, 'ff8b136d5453a7b7eb843a05d72a7d0961263d9e60e706bf392f20e97032821a'),
    'llama-minicpmv-cli.exe': (27648, 'ff8b136d5453a7b7eb843a05d72a7d0961263d9e60e706bf392f20e97032821a'),
    'llama-mtmd-cli.exe': (97792, '609cd70a580ed6c8401c208003d83fa151110a8d556d881c842c372a406d3b7a'),
    'llama-mtmd-debug.exe': (56832, '2c4cd8795c8af6284f09e37c3e48dc39bbeb0478e2249e18551458e29925edcd'),
    'llama-perplexity-impl.dll': (198144, '14862a589913098cb341c7588783cba38053f774f2ec9933374f5609a542dd07'),
    'llama-perplexity.exe': (9728, '288779eb5664d3a2e799cb244ecd026b2d5d6fdcdfbf22da598cfe4999f7c6a8'),
    'llama-quantize-impl.dll': (141312, '4007bb641487b7baa431ba120eefb6240d0c7c1930c3908aa4587c8f4fdb6fa3'),
    'llama-quantize.exe': (9728, 'a06664ce55936ce41330ad2d485a6c48f93c4dda6454aa54201d68390164f16a'),
    'llama-qwen2vl-cli.exe': (27648, 'ff8b136d5453a7b7eb843a05d72a7d0961263d9e60e706bf392f20e97032821a'),
    'llama-results.exe': (47616, '5753d3ff0cbb0801a933e95caf0e93cb9432c6f2c6988ce9064acdcc0d5ff571'),
    'llama-server-impl.dll': (10343424, 'c81c23738405831cacda737e64ce8f08870d4f44beb63e3aa9515b3ad2e4286e'),
    'llama-server.exe': (9728, '38c5affb81c9a8f88f5538c7d11bc445e13bc46a2c6eda05694b8b31a8d45995'),
    'llama-tokenize.exe': (59904, '43c535d461c8d083d2afaf5048c7cf5ac4023c27724cf3faba1939f2cc5c6ea6'),
    'llama-tts.exe': (47104, 'e63d82173a8801b7de074b42bcd088779036c40e4ec0bb0f6e32e3f72d742145'),
    'llama.dll': (3868672, '17b0063b06c4561f46929a809a60bf60c857783bb22f593528145cc1e1108d7d'),
    'llama.exe': (105984, 'a6a7f3c019f109fea420be864b9aa8f4d6e891d98d467ea5247b45d347f92fef'),
    'mtmd.dll': (2244096, '558d7c41475cc6f54d6da41eea23876cd35cfd2e9d8f2b3e637b8c49c9928ed5'),
}

# llama-server's PE imports and the dynamically selected CPU backends. The
# other tool launchers and their DLLs (including RPC) are checked but not saved.
_B12359_SERVER_NAMES = frozenset(name for name in _B12359_COMMON_MEMBERS if name.startswith('ggml-cpu-')) | {
    ENGINE_BIN, 'ggml-base.dll', 'ggml.dll', 'libomp.dll', 'llama-common.dll',
    'llama-server-impl.dll', 'llama.dll', 'mtmd.dll', 'LICENSE-LLVM-OpenMP',
}
_ZIP_MEMBERS = _B12359_COMMON_MEMBERS
_INSTALLED_ZIP_NAMES = _B12359_SERVER_NAMES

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
