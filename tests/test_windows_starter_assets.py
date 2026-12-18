"""Portable ZIP tests and native NTFS starter storage tests."""

from contextlib import ExitStack, nullcontext
from dataclasses import replace
from hashlib import sha256
import io
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest


native = pytest.mark.skipif(sys.platform != 'win32', reason='requires native Windows NTFS')


def _budget():
    from lmdash.starter_assets import _Budget

    return _Budget(monotonic() + 10, Event())


def _entry(name, attrs=0x20, system=0):
    entry = ZipInfo(name)
    entry.create_system, entry.external_attr, entry.compress_type = system, attrs, ZIP_DEFLATED
    return entry


def _archive(entries):
    stream = io.BytesIO()
    with ZipFile(stream, 'w') as archive:
        for entry, data in entries:
            archive.writestr(entry, data)
    return stream.getvalue()


@pytest.fixture
def pair(monkeypatch):
    from lmdash import windows_starter_assets as starter

    members = {'llama-server.exe': b'fixture server', 'ggml.dll': b'fixture DLL',
               'LICENSE-LLVM-OpenMP': b'fixture license', 'llama-bench.exe': b'not installed'}
    inventory = {name: (len(data), sha256(data).hexdigest()) for name, data in members.items()}
    monkeypatch.setattr(starter, '_ZIP_MEMBERS', inventory)
    monkeypatch.setattr(starter, '_INSTALLED_ZIP_NAMES', frozenset(members) - {'llama-bench.exe'})
    archive = _archive([(_entry(name), data) for name, data in members.items()])
    model = b'fixture GGUF'
    for attr, data in (('ENGINE', archive), ('MODEL', model)):
        monkeypatch.setattr(starter, attr, replace(getattr(starter, attr), size=len(data), sha256=sha256(data).hexdigest()))
    return starter, members, archive, model


def test_windows_manifest_pins_exact_upstream_bytes_and_model():
    from lmdash import starter_assets as shared, windows_starter_assets as starter

    assert starter.WINDOWS_ENGINE.public() == {
        'id': 'llama-cpu', 'filename': 'llama-b12359-bin-win-cpu-x64.zip',
        'url': 'https://github.com/ggml-org/llama.cpp/releases/download/b12359/llama-b12359-bin-win-cpu-x64.zip',
        'source_url': 'https://github.com/ggml-org/llama.cpp/releases/tag/b12359',
        'revision': 'b12359', 'source_revision': 'b1b770d90d94cad9e9ea5b993bdbc383a522fb28',
        'sha256': '837c1655e87df3b66989f4be33a792a1399c785bf259038dc75c900096683e69',
        'size': 25097509, 'license': 'MIT',
    }
    assert starter.MODEL == shared.MODEL
    assert starter.ENGINE == starter.WINDOWS_ENGINE


def _extract(starter, archive, target):
    return starter._extract_engine(io.BytesIO(archive), lambda name: (target / name).open('xb'), _budget())


def test_extracts_only_runtime_and_licenses(tmp_path, pair):
    starter, members, archive, _ = pair

    _extract(starter, archive, tmp_path)

    installed = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert installed == {name: members[name] for name in starter._INSTALLED_ZIP_NAMES} | {'LICENSE': starter._MIT_LICENSE}
    assert sha256(installed['LICENSE']).hexdigest() == '94f29bbed6a22c35b992c5c6ebf0e7c92f13b836b90f36f461c9cf2f0f1d010d'


@pytest.mark.parametrize('bad', ['traversal', 'stream', 'backslash', 'alias', 'nul', 'duplicate', 'case-duplicate',
                                  'symlink', 'reparse', 'extra-dll', 'missing', 'oversized', 'unused-digest'])
def test_zip_rejects_changes_even_to_uninstalled_members(tmp_path, pair, bad):
    starter, members, _, _ = pair
    entries = [(_entry(name), data) for name, data in members.items()]
    if bad in ('traversal', 'stream', 'backslash', 'alias', 'case-duplicate', 'extra-dll'):
        names = {'traversal': '../escape', 'stream': 'ggml.dll:stream', 'backslash': r'..\escape',
                 'alias': 'ggml.dll. ', 'case-duplicate': 'GGML.DLL', 'extra-dll': 'unreviewed.dll'}
        entries.append((_entry(names[bad]), b'foreign'))
    elif bad == 'nul':
        entries[1] = (_entry('ggml.dllx'), members['ggml.dll'])
    elif bad == 'duplicate':
        entries.append(entries[1])
    elif bad == 'symlink':
        entries[1] = (_entry('ggml.dll', 0xA1FF << 16, 3), members['ggml.dll'])
    elif bad == 'reparse':
        entries[1] = (_entry('ggml.dll', 0x420), members['ggml.dll'])
    elif bad == 'missing':
        entries.pop()
    elif bad == 'oversized':
        entries[1] = (_entry('ggml.dll'), b'!' * 100_000)
    elif bad == 'unused-digest':
        entries[-1] = (entries[-1][0], b'!' * len(entries[-1][1]))
    if bad == 'duplicate':
        with pytest.warns(UserWarning, match='Duplicate name'):
            archive = _archive(entries)
    else:
        archive = _archive(entries)
    if bad == 'nul':
        archive = archive.replace(b'ggml.dllx', b'ggml.dll\0')
    with pytest.raises(RuntimeError, match='archive|reviewed|SHA-256'):
        _extract(starter, archive, tmp_path)
    assert not (tmp_path.parent / 'escape').exists()
    assert not (tmp_path / 'unreviewed.dll').exists()


def test_actual_upstream_zip_round_trip(tmp_path):
    from lmdash import windows_starter_assets as starter

    archive = os.environ.get('LMDASH_WINDOWS_STARTER_ZIP')
    if not archive:
        pytest.skip('set LMDASH_WINDOWS_STARTER_ZIP to the original b12359 ZIP')
    body = Path(archive).read_bytes()
    assert (len(body), sha256(body).hexdigest()) == (starter.WINDOWS_ENGINE.size, starter.WINDOWS_ENGINE.sha256)

    _extract(starter, body, tmp_path)

    files = {file.name: file.read_bytes() for file in tmp_path.iterdir()}
    assert {name for name in files if name.endswith('.exe')} == {'llama-server.exe'}
    assert {'ggml.dll', 'libomp.dll', 'LICENSE', 'LICENSE-LLVM-OpenMP'} <= files.keys()
    assert len(starter._ZIP_MEMBERS) == 52
    assert len(files) == 24
    for name, data in files.items():
        if name != 'LICENSE':
            assert (len(data), sha256(data).hexdigest()) == starter._ZIP_MEMBERS[name]


def _finished(manager) -> dict:
    until = monotonic() + 5
    while monotonic() < until:
        if (job := manager.job()) and job['state'] not in ('downloading', 'cancelling'):
            return job
        sleep(0.01)
    raise AssertionError(f'Job did not settle: {manager.job()}')


def test_manager_constructor_and_job_validation_are_passive(tmp_path):
    from lmdash.windows_starter_assets import WindowsStarterAssets

    manager = WindowsStarterAssets(tmp_path / 'not created')
    assert manager.job() is None
    assert manager.engine_path.name == 'llama-server.exe'
    assert manager.model_path.name == 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
    assert manager.engine_path.is_relative_to(tmp_path) and manager.model_path.is_relative_to(tmp_path)
    with pytest.raises(ValueError, match='distinct built-in'):
        manager.start(['made-up'])
    assert not list(tmp_path.iterdir())


def test_metadata_mismatch_cannot_issue_recovery_after_deadline(monkeypatch):
    from lmdash import starter_assets as shared, windows_starter_assets as starter

    clock = [0]
    monkeypatch.setattr(shared, 'monotonic', lambda: clock[0])
    info = SimpleNamespace(size_high=0, size_low=10)
    monkeypatch.setattr(starter.ntfs, '_identity', lambda _: (1,))

    def check(*_args):
        clock[0] = 2
        return info

    directory = SimpleNamespace(child=lambda *_, **__: nullcontext(1), check=check)
    with ExitStack() as stack, pytest.raises(TimeoutError):
        starter.WindowsStarterAssets._signature(stack, directory, 'llama-server.exe', (11, ''),
                                                 shared._Budget(1, Event()))


@pytest.mark.parametrize('matches', [True, False])
def test_final_hash_timeout_overrides_both_verdicts(tmp_path, monkeypatch, matches):
    from lmdash import starter_assets as shared, windows_starter_assets as starter

    expected = b'fixture'
    path = tmp_path / 'data'
    path.write_bytes(expected if matches else b'?' * len(expected))
    clock = [0]
    monkeypatch.setattr(shared, 'monotonic', lambda: clock[0])

    class DelayedSHA256:
        def __init__(self):
            self.digest = sha256()

        def update(self, block):
            self.digest.update(block)
            clock[0] = 2

        def hexdigest(self):
            return self.digest.hexdigest()

    digest = sha256(expected).hexdigest()
    with monkeypatch.context() as delayed, path.open('rb') as stream:
        delayed.setattr(starter, 'sha256', DelayedSHA256)
        with pytest.raises(TimeoutError):
            starter._hash_copy(stream.read, len(expected), digest, shared._Budget(1, Event()))
    with path.open('rb') as stream:
        assert starter._hash_copy(stream.read, len(expected), digest, shared._Budget(3, Event())) is matches


@pytest.fixture
def native_profile(tmp_path):
    from lmdash.windows_profile import open_profile

    with open_profile(tmp_path / 'Profile – 模型') as profile:
        yield profile


@native
def test_native_job_installs_and_reuses_pair_without_hashing_during_passive_status(native_profile, pair, monkeypatch):
    from lmdash import starter_assets as shared

    starter, members, archive, model = pair
    downloaded = []

    def chunks(asset, _budget):
        downloaded.append(asset.id)
        yield archive if asset.id == starter.ENGINE.id else model

    manager = starter.WindowsStarterAssets(native_profile.paths.data, chunks=chunks)
    engine_id, model_id = starter.ENGINE.id, starter.MODEL.id
    for check in (manager.engine_signature, manager.model_signature):
        with pytest.raises(FileNotFoundError):
            check()
    assert not manager.root.exists()

    manager.start([engine_id, model_id])
    result = _finished(manager)
    assert result['state'] == 'complete', result
    assert result['received'] == result['total'] == len(archive) + len(model)
    assert manager.engine_path.read_bytes() == members['llama-server.exe']
    assert manager.model_path.read_bytes() == model
    assert set(manager.root.iterdir()) == {manager.engine_path.parent, manager.model_path}
    engine, model_sig = manager.verify_engine(), manager.verify_model()
    with monkeypatch.context() as passive:
        for module in (starter, shared):
            passive.setattr(module, 'sha256', lambda: pytest.fail('passive signature read the file contents'))
        assert (manager.engine_signature(), manager.model_signature()) == (engine, model_sig)
    manager.start([engine_id, model_id])
    assert _finished(manager)['state'] == 'complete'
    assert downloaded == [engine_id, model_id]
    assert (manager.verify_engine(), manager.verify_model()) == (engine, model_sig)


@pytest.fixture
def native_pair(native_profile, pair):
    starter, _, archive, model = pair
    engine_id, model_id = starter.ENGINE.id, starter.MODEL.id
    manager = starter.WindowsStarterAssets(native_profile.paths.data,
                                           chunks=lambda asset, _: iter([archive if asset.id == engine_id else model]))
    manager.start([engine_id, model_id])
    job = _finished(manager)
    assert job['state'] == 'complete', job
    return starter, manager


@native
def test_native_guards_hold_engine_dll_model_and_directories_until_release(native_pair):
    _, manager = native_pair
    dll = manager.engine_path.with_name('ggml.dll')
    engine, model = manager.verify_engine(), manager.verify_model()

    with manager.hold_engine() as signature:
        assert signature == engine
        with pytest.raises(OSError):
            dll.open('rb+').close()
    with manager.hold_pair() as signatures:
        assert signatures == (engine, model)
        for path in (manager.engine_path, dll, manager.model_path):
            assert path.read_bytes()
            with pytest.raises(OSError):
                path.open('rb+').close()
            with pytest.raises(OSError):
                path.rename(path.with_name('moved'))
        for directory in (manager.root, manager.root.parent, dll.parent):
            with pytest.raises(OSError):
                directory.rename(directory.with_name('moved'))
    with manager.model_path.open('rb+'):
        pass


@native
@pytest.mark.parametrize('asset', ['engine', 'model'])
def test_native_explicit_verify_rejects_equal_size_edits_without_clobbering_peer(native_pair, asset):
    from lmdash.starter_assets import RejectedCachedAsset

    starter, manager = native_pair
    if asset == 'engine':
        path = manager.engine_path.with_name('ggml.dll')
        peer = manager.model_path
        asset_id = starter.ENGINE.id
    else:
        path, peer = manager.model_path, manager.engine_path
        asset_id = starter.MODEL.id
    modified = b'?' * path.stat().st_size
    peer_bytes = peer.read_bytes()
    path.write_bytes(modified)
    assert getattr(manager, f'{asset}_signature')()
    with pytest.raises(RejectedCachedAsset) as error:
        getattr(manager, f'verify_{asset}')()
    assert error.value.hint == {'asset_id': asset_id} and str(manager.root) not in str(error.value)
    recovery = manager.recovery_location(asset_id)
    assert recovery == {'asset_id': asset_id, 'folder': str(manager.root),
                        'name': manager.engine_path.parent.name if asset == 'engine' else path.name}
    assert path.read_bytes() == modified and peer.read_bytes() == peer_bytes


@native
def test_native_refuses_hardlinks_aliased_directory_and_unexpected_dll(native_pair):
    from lmdash.starter_assets import RejectedCachedAsset

    _, manager = native_pair
    extra = manager.engine_path.with_name('other.dll')
    extra.write_bytes(b'foreign')
    with pytest.raises(RejectedCachedAsset):
        manager.engine_signature()
    extra.unlink()
    alias = manager.root / 'alias.gguf'
    os.link(manager.model_path, alias)
    with pytest.raises(RejectedCachedAsset):
        manager.model_signature()
    alias.unlink()
    directory = manager.engine_path.parent
    directory.rename(directory.with_name('different'))
    directory = directory.with_name('different')
    directory.rename(directory.with_name(manager.engine_path.parent.name.upper()))
    with pytest.raises(RejectedCachedAsset):
        manager.engine_signature()


@native
def test_native_never_traverses_starter_root_junction(tmp_path, native_profile, pair):
    from lmdash.settings import UnsafeProfile

    starter, _, _, model = pair
    manager = starter.WindowsStarterAssets(native_profile.paths.data,
                                           chunks=lambda *_: pytest.fail('storage rejected before download'))
    target = tmp_path / 'unrelated'
    target.mkdir()
    sentinel = target / manager.model_path.name
    sentinel.write_bytes(model)
    cmd = Path(os.environ['SystemRoot']) / 'System32' / 'cmd.exe'
    subprocess.run([cmd, '/d', '/c', 'mklink', '/J', manager.root, target],
                   capture_output=True, check=True, timeout=20)
    try:
        with pytest.raises(UnsafeProfile):
            manager.model_signature()
        manager.start([starter.MODEL.id])
        job = _finished(manager)
        assert job['state'] == 'failed' and 'recovery' not in job
        assert list(target.iterdir()) == [sentinel] and sentinel.read_bytes() == model
    finally:
        manager.root.rmdir()


@native
def test_native_cancelled_model_leaves_verified_engine_untouched(native_profile, pair):
    starter, _, archive, model = pair
    engine_id, model_id = starter.ENGINE.id, starter.MODEL.id
    requests = []
    copying, resume = Event(), Event()

    def chunks(asset, _budget):
        requests.append(asset.id)
        if asset.id == engine_id:
            yield archive
        elif requests.count(model_id) == 1:
            yield model[:1]
            copying.set()
            assert resume.wait(5)
            yield model[1:]
        else:
            yield model

    manager = starter.WindowsStarterAssets(native_profile.paths.data, chunks=chunks)
    active = manager.start([engine_id, model_id])
    try:
        assert copying.wait(5), manager.job()
        with pytest.raises(RuntimeError, match='still active'):
            manager.guard_shutdown(lambda: pytest.fail('shutdown accepted active download'))
        assert manager.cancel(active['id'])['state'] == 'cancelling'
    finally:
        resume.set()
    assert _finished(manager)['state'] == 'cancelled'
    assert list(manager.root.iterdir()) == [manager.engine_path.parent]
    signature = manager.verify_engine()
    manager.start([engine_id, model_id])
    assert _finished(manager)['state'] == 'complete'
    assert requests == [engine_id, model_id, model_id]
    assert manager.verify_engine() == signature and manager.model_path.read_bytes() == model


@native
def test_native_target_appearing_during_download_is_never_replaced(native_profile, pair):
    starter, _, _, model = pair

    def chunks(_asset, _budget):
        manager.model_path.write_bytes(b'other contents')
        yield model

    manager = starter.WindowsStarterAssets(native_profile.paths.data, chunks=chunks)
    manager.start([starter.MODEL.id])
    job = _finished(manager)
    assert job['state'] == 'failed', job
    assert manager.model_path.read_bytes() == b'other contents'
    assert list(manager.root.iterdir()) == [manager.model_path]


def test_offline_import_reviews_only_pinned_files(tmp_path, pair, monkeypatch):
    from contextlib import nullcontext
    starter, members, _, _ = pair
    store = starter.WindowsStarterAssets(tmp_path / 'data')
    monkeypatch.setattr(starter.ntfs, 'hold_local_directory', nullcontext)
    monkeypatch.setattr(starter.ntfs, 'hold_local_file', nullcontext)
    for name, data in members.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / 'untrusted.dll').write_bytes(b'never copy')
    review = store.local_engine(tmp_path, None)
    assert set(review['files']) == set(members) - {'llama-bench.exe'}
    assert not store.root.exists()
    (tmp_path / 'ggml.dll').write_bytes(b'x' * len(members['ggml.dll']))
    with pytest.raises(ValueError, match='ggml.dll'):
        store.local_engine(tmp_path, review['review_id'])
    assert not store.root.exists()


@native
def test_offline_import_installs_private_reviewed_copy(native_profile, tmp_path, pair):
    starter, members, _, _ = pair
    store = starter.WindowsStarterAssets(native_profile.paths.data)
    for name, data in members.items():
        (tmp_path / name).write_bytes(data)
    review = store.local_engine(tmp_path, None)
    store.local_engine(tmp_path, review['review_id'])
    signature = store.verify_engine()
    assert store.local_engine(tmp_path, review['review_id']) == review
    assert store.verify_engine() == signature and not (store.engine_path.parent / 'llama-bench.exe').exists()
    assert store.engine_path.read_bytes() == members['llama-server.exe']


def test_reapplying_offline_import_verifies_existing_cache_without_replacing_it(tmp_path, monkeypatch, pair):
    starter, members, _, _ = pair
    store = starter.WindowsStarterAssets(tmp_path / 'data')
    monkeypatch.setattr(starter.ntfs, 'hold_local_directory', nullcontext)
    monkeypatch.setattr(starter.ntfs, 'hold_local_file', nullcontext)
    for name, data in members.items():
        (tmp_path / name).write_bytes(data)
    review = store.local_engine(tmp_path, None)
    budgets = []
    monkeypatch.setattr(store, 'verify_engine', lambda budget=None: budgets.append(budget) or ('verified',))
    monkeypatch.setattr(store, '_root', lambda **kwargs: pytest.fail('must not publish again'))
    assert store.local_engine(tmp_path, review['review_id']) == review
    assert len(budgets) == 1 and budgets[0] is not None
