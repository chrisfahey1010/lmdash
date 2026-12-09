"""Portable archive and job tests for the separate Windows Vulkan cache."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from hashlib import sha256
import io
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from test_windows_starter_assets import _archive, _budget, _entry, _finished, native, native_profile, pair


def test_vulkan_cache_is_passive_and_independent_of_starter(tmp_path):
    from lmdash.windows_starter_assets import ENGINE, MODEL, WindowsStarterAssets
    from lmdash.windows_workspace_assets import VULKAN_ENGINE, WindowsVulkanAssets

    data = tmp_path / 'data'
    starter = WindowsStarterAssets(data)
    vulkan = WindowsVulkanAssets(data)
    assert WindowsVulkanAssets.asset is vulkan.asset is VULKAN_ENGINE
    assert VULKAN_ENGINE.public() == {
        'id': 'llama-vulkan', 'filename': 'llama-b12359-bin-win-vulkan-x64.zip',
        'url': 'https://github.com/ggml-org/llama.cpp/releases/download/b12359/llama-b12359-bin-win-vulkan-x64.zip',
        'source_url': 'https://github.com/ggml-org/llama.cpp/releases/tag/b12359',
        'revision': 'b12359', 'source_revision': 'b1b770d90d94cad9e9ea5b993bdbc383a522fb28',
        'sha256': 'e8d18c6e4210cca87e7307c2ea78363ac8d158e4e1397358ec96ab70b53a0d5e',
        'size': 38090643, 'license': 'MIT',
    }
    assert vulkan.engine_path == data / 'workspace-assets' / 'llama-b12359-win-vulkan-x64' / 'llama-server.exe'
    assert not vulkan.engine_path.is_relative_to(starter.root)
    for forbidden in ([], [ENGINE.id], [MODEL.id], [VULKAN_ENGINE.id, ENGINE.id], [VULKAN_ENGINE.id] * 2):
        with pytest.raises(ValueError, match='Vulkan'):
            vulkan.start(forbidden)
    with pytest.raises(ValueError):
        starter.start([VULKAN_ENGINE.id])
    assert starter.job() is vulkan.job() is None
    assert not data.exists()


def test_actual_vulkan_zip_round_trip(tmp_path):
    from lmdash.windows_workspace_assets import VULKAN_ENGINE, WindowsVulkanAssets

    archive = os.environ.get('LMDASH_WINDOWS_VULKAN_ZIP', '')
    if not archive:
        pytest.skip('set LMDASH_WINDOWS_VULKAN_ZIP to the original b12359 Vulkan ZIP')
    body = Path(archive).read_bytes()
    assert (len(body), sha256(body).hexdigest()) == (VULKAN_ENGINE.size, VULKAN_ENGINE.sha256)
    manager = WindowsVulkanAssets(tmp_path)
    manager._extract_zip(io.BytesIO(body), lambda name: (tmp_path / name).open('xb'), _budget())
    files = {path.name: path for path in tmp_path.iterdir()}
    assert len(files) == 25
    assert {name for name in files if name.endswith('.exe')} == {'llama-server.exe'}
    assert {'ggml-vulkan.dll', 'ggml.dll', 'libomp.dll', 'LICENSE', 'LICENSE-LLVM-OpenMP'} <= files.keys()
    assert {'ggml-rpc.dll', 'vulkan-1.dll', 'MSVCP140.dll'}.isdisjoint(files)
    assert not any(name.startswith('llama-bench') for name in files)


@pytest.fixture
def gpu_zip(monkeypatch):
    from lmdash import windows_workspace_assets as vulkan

    files = {'llama-server.exe': b'text server', 'ggml-vulkan.dll': b'vulkan', 'llama-bench.exe': b'unused'}
    inventory = {name: (len(data), sha256(data).hexdigest()) for name, data in files.items()}
    monkeypatch.setattr(vulkan, '_ZIP_MEMBERS', inventory)
    monkeypatch.setattr(vulkan, '_INSTALLED_ZIP_NAMES', frozenset(files) - {'llama-bench.exe'})
    entries = []
    for name, data in files.items():
        if name == 'ggml-vulkan.dll':
            entry = _entry(name)
            entry.extra = bytes.fromhex('0a0020000000000001001800') + bytes(24)
        else:
            entry = _entry(name, attrs=0x81A40000, system=3)
            entry.extra = bytes.fromhex('55540500031ce2f66a75780b000104e903000004e9030000')
        entries.append((entry, data))
    body = _archive(entries)
    monkeypatch.setattr(vulkan.WindowsVulkanAssets, 'asset',
                        replace(vulkan.VULKAN_ENGINE, size=len(body), sha256=sha256(body).hexdigest()))
    return vulkan, files, entries, body


@pytest.mark.parametrize('change', ['missing', 'extra', 'tamper-unused', 'wrong-dos-metadata', 'wrong-unix-metadata'])
def test_vulkan_zip_rejects_unreviewed_members_or_metadata(tmp_path, gpu_zip, change):
    from lmdash.starter_assets import _Rejected

    vulkan, _, entries, _ = gpu_zip
    if change == 'missing':
        entries.pop()
    elif change == 'extra':
        entries.append((_entry('vulkan-1.dll'), b'unreviewed loader'))
    elif change == 'tamper-unused':
        entries[-1] = (entries[-1][0], b'wrong!')
    elif change == 'wrong-dos-metadata':
        entries[1][0].external_attr = 0x420  # Reparse point.
    else:
        entries[0][0].external_attr = 0xA1FF0000  # Unix symlink.
    manager = vulkan.WindowsVulkanAssets(tmp_path)
    with pytest.raises(_Rejected, match='archive'):
        manager._extract_zip(io.BytesIO(_archive(entries)), lambda name: (tmp_path / name).open('xb'), _budget())
    assert not (tmp_path / 'vulkan-1.dll').exists()
    assert not (tmp_path / 'llama-bench.exe').exists()
    assert not (tmp_path / 'LICENSE').exists()


def test_interrupted_vulkan_download_publishes_no_files_or_recovery(tmp_path, monkeypatch, gpu_zip):
    vulkan, _, _, body = gpu_zip

    class MissingEngine:
        def directory(self, *_args, **options):
            assert not options  # Cache lookup only; interrupted transfer must not stage or publish.
            raise FileNotFoundError

    manager = vulkan.WindowsVulkanAssets(tmp_path, chunks=lambda *_: iter([body[:10]]))
    monkeypatch.setattr(manager, 'supported', lambda: True)
    monkeypatch.setattr(manager, '_root', lambda **_: nullcontext(MissingEngine()))
    try:
        manager.start([vulkan.VULKAN_ENGINE.id])
        result = _finished(manager)
        assert result['state'] == 'failed' and 'ended early' in result['error']
        assert result['received'] == 10 and 'recovery' not in result
        assert not list(tmp_path.iterdir())
    finally:
        manager.close()


def test_vulkan_and_cpu_downloads_have_separate_jobs_and_shutdown_gates(tmp_path, monkeypatch, pair, gpu_zip):
    starter, _, cpu_body, _ = pair
    vulkan, _, _, gpu_body = gpu_zip

    class MissingEngine:
        def directory(self, *_args, **options):
            assert not options
            raise FileNotFoundError

    def chunks(body, started, resume):
        def download(_asset, _budget):
            yield body[:10]
            started.set()
            assert resume.wait(5)
            yield body[10:]
        return download

    cpu_ready, gpu_ready, cpu_resume, gpu_resume = Event(), Event(), Event(), Event()
    cpu = starter.WindowsStarterAssets(tmp_path, chunks=chunks(cpu_body, cpu_ready, cpu_resume))
    gpu = vulkan.WindowsVulkanAssets(tmp_path, chunks=chunks(gpu_body, gpu_ready, gpu_resume))
    for manager in (cpu, gpu):
        monkeypatch.setattr(manager, 'supported', lambda: True)
        monkeypatch.setattr(manager, '_root', lambda **_: nullcontext(MissingEngine()))
    cpu_ids, gpu_ids = [starter.ENGINE.id], [vulkan.VULKAN_ENGINE.id]
    try:
        cpu_job, gpu_job = cpu.start(cpu_ids), gpu.start(gpu_ids)
        assert cpu_ready.wait(5) and gpu_ready.wait(5)
        assert cpu_job['id'] != gpu_job['id']
        with pytest.raises(RuntimeError, match='download changed'):
            gpu.cancel(cpu_job['id'])
        assert gpu.cancel(gpu_job['id'])['state'] == 'cancelling'
        gpu.begin_shutdown()
        gpu_resume.set()
        gpu.close()
        assert gpu.job()['state'] == 'cancelled'
        assert cpu.job()['state'] == 'downloading'
        with pytest.raises(RuntimeError, match='quitting'):
            gpu.start(gpu_ids)
        cpu.begin_shutdown()
        cpu_resume.set()
        cpu.close()
        assert cpu.job()['state'] == 'cancelled'
        assert not list(tmp_path.iterdir())
    finally:
        cpu_resume.set()
        gpu_resume.set()
        cpu.close()
        gpu.close()


@pytest.fixture
def portable_cache(monkeypatch, tmp_path, gpu_zip):
    """Replace only Win32 handles/queries; use the real cache checks and hashing."""
    from lmdash import windows_starter_assets as starter

    vulkan, _, _, body = gpu_zip
    manager = vulkan.WindowsVulkanAssets(tmp_path)
    engine = manager.engine_path.parent
    engine.mkdir(parents=True)
    manager._extract_zip(io.BytesIO(body), lambda name: (engine / name).open('xb'), _budget())

    class LocalDirectory:
        def __init__(self, path):
            self.path = path

        def directory(self, _stack, name):
            path = self.path / name
            if not path.is_dir():
                raise FileNotFoundError
            return LocalDirectory(path)

        @contextmanager
        def child(self, name, **_options):
            with (self.path / name).open('rb') as stream:
                yield stream

        def check(self, _handle, name):
            info = (self.path / name).stat()
            return SimpleNamespace(size_high=0, size_low=info.st_size, identity=(info.st_ino, info.st_mtime_ns))

    monkeypatch.setattr(starter, '_directory_names', lambda directory, _: (path.name for path in directory.path.iterdir()))
    monkeypatch.setattr(starter, '_NativeFile', lambda stream: stream)
    monkeypatch.setattr(starter.ntfs, '_identity', lambda info: info.identity)
    monkeypatch.setattr(manager, '_root', lambda **_: nullcontext(LocalDirectory(manager.root)))
    return vulkan, manager


@pytest.mark.parametrize('change', ['missing', 'extra', 'same-size-edit'])
def test_vulkan_hold_rejects_cache_changes_and_leaves_it_untouched(portable_cache, change):
    from lmdash.starter_assets import RejectedCachedAsset

    vulkan, manager = portable_cache
    assert manager.engine_signature() == manager.verify_engine()
    engine = manager.engine_path.parent
    dll = engine / 'ggml-vulkan.dll'
    if change == 'missing':
        dll.unlink()
    elif change == 'extra':
        (engine / 'vulkan-1.dll').write_bytes(b'foreign')
    else:
        dll.write_bytes(b'!' * dll.stat().st_size)
        assert manager.engine_signature()  # Metadata alone is never verification.
    before = {path.name: path.read_bytes() for path in engine.iterdir()}
    with pytest.raises(RejectedCachedAsset) as exc, manager.hold_engine():
        pytest.fail('the changed cache was granted to a caller')
    assert exc.value.hint == {'asset_id': vulkan.VULKAN_ENGINE.id}
    assert 'Vulkan engine' in str(exc.value) and str(engine) not in str(exc.value)
    assert manager.recovery_location(vulkan.VULKAN_ENGINE.id) == {
        'asset_id': vulkan.VULKAN_ENGINE.id, 'folder': str(manager.root), 'name': engine.name,
    }
    assert {path.name: path.read_bytes() for path in engine.iterdir()} == before


@native
def test_native_vulkan_installs_separately_and_holds_its_backend(native_profile, pair, gpu_zip):
    starter, _, cpu_body, model = pair
    vulkan, files, _, gpu_body = gpu_zip
    downloads = []

    def gpu_chunks(asset, _budget):
        downloads.append(asset.id)
        yield gpu_body

    cpu = starter.WindowsStarterAssets(native_profile.paths.data,
                                       chunks=lambda asset, _: iter([cpu_body if asset.id == starter.ENGINE.id else model]))
    gpu = vulkan.WindowsVulkanAssets(native_profile.paths.data, chunks=gpu_chunks)
    gpu_id = vulkan.VULKAN_ENGINE.id
    try:
        gpu.start([gpu_id])
        assert _finished(gpu)['state'] == 'complete', gpu.job()
        assert not cpu.root.exists()
        cpu.start([starter.ENGINE.id, starter.MODEL.id])
        assert _finished(cpu)['state'] == 'complete', cpu.job()
        starter_signatures = cpu.verify_engine(), cpu.verify_model()
        dll = gpu.engine_path.with_name('ggml-vulkan.dll')
        with gpu.hold_engine() as signature:
            assert signature == gpu.engine_signature()
            assert dll.read_bytes() == files[dll.name]
            with pytest.raises(OSError):
                dll.open('rb+').close()
            with pytest.raises(OSError):
                gpu.engine_path.parent.rename(gpu.root / 'moved')
        gpu.start([gpu_id])
        assert _finished(gpu)['state'] == 'complete', gpu.job()
        assert downloads == [gpu_id]
        assert starter_signatures == (cpu.verify_engine(), cpu.verify_model())
        assert not cpu.engine_path.with_name(dll.name).exists()
    finally:
        gpu.close()
        cpu.close()
