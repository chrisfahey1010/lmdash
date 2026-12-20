"""The CPU starter is opt-in and accepts only the reviewed upstream assets."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from dataclasses import replace
from hashlib import sha256
import io
from itertools import chain
import json
import os
from select import select
import shutil
import socket
import subprocess
import sys
import tarfile
from threading import Event, Thread
from time import monotonic, sleep

import pytest

from test_engine import CORE_FLAGS, STARTER_FLAGS, fake_build
from test_library import gguf
from test_onboarding import listener, spare_port
from test_setup_api import backend_for, client_for, profile


def test_manifest_is_the_pinned_cpu_pair():
    from lmdash.starter_assets import ENGINE, MODEL

    assert ENGINE.public() == {
        'id': 'llama-cpu', 'filename': 'llama-b13504-bin-ubuntu-x64.tar.gz',
        'url': 'https://github.com/ggml-org/llama.cpp/releases/download/b13504/llama-b13504-bin-ubuntu-x64.tar.gz',
        'source_url': 'https://github.com/ggml-org/llama.cpp/releases/tag/b13504',
        'revision': 'b13504', 'source_revision': '53e4a1aa6f88a40e9046d23f43b28e9d6c32b8ee',
        'sha256': '651c6e2004520c31a3dd2ef6dd37cf89c5ce434c28249bb85bc88e287000e354',
        'size': 24788858, 'license': 'MIT',
    }
    assert MODEL.public() == {
        'id': 'qwen-cpu', 'filename': 'Qwen3.5-0.8B-Q4_K_M.gguf',
        'url': 'https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/resolve/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c/Qwen3.5-0.8B-Q4_K_M.gguf?download=true',
        'source_url': 'https://huggingface.co/unsloth/Qwen3.5-0.8B-MTP-GGUF/tree/cf8a611f6ed2c2060046219a19f12cd3d5ecd67c',
        'revision': 'cf8a611f6ed2c2060046219a19f12cd3d5ecd67c',
        'source_revision': 'cf8a611f6ed2c2060046219a19f12cd3d5ecd67c',
        'sha256': 'ac7c9d7a1b3e3695bb3bd50f8ceaa97f9c93e99ccc3d3d1a620301b6dd6d3d86',
        'size': 549698976, 'license': 'Apache-2.0',
    }
    control = Path(__file__).resolve().parents[1] / 'packaging/deb/control'
    assert 'libgomp1' in next(line for line in control.read_text().splitlines() if line.startswith('Depends: '))


def finished(assets) -> dict:
    until = monotonic() + 4
    while monotonic() < until:
        job = assets.job()
        if job is not None and job['state'] not in ('downloading', 'cancelling'):
            return job
        sleep(0.01)
    raise AssertionError('Starter job did not settle')


@pytest.fixture
def model_fixture(monkeypatch):
    import lmdash.starter_assets as starter
    data = b'the pinned test bytes'
    monkeypatch.setattr(starter, 'MODEL', replace(starter.MODEL, size=len(data), sha256=sha256(data).hexdigest()))
    return starter, data


@pytest.fixture
def timed_model_fixture(monkeypatch):
    from lmdash import starter_assets as starter

    data = b'GGUF' * 100
    monkeypatch.setattr(starter, 'MODEL', replace(starter.MODEL, size=len(data), sha256=sha256(data).hexdigest()))
    return starter, data


@pytest.fixture
def engine_archive_fixture(monkeypatch):
    from lmdash import starter_assets as starter

    binary = b'synthetic-llama-server'
    monkeypatch.setattr(starter, '_ENGINE_MEMBERS', {starter.ENGINE_BIN: (len(binary), sha256(binary).hexdigest())})
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as tar:
        directory = tarfile.TarInfo(starter.ENGINE_DIR)
        directory.type = tarfile.DIRTYPE
        tar.addfile(directory)
        member = tarfile.TarInfo(f'{starter.ENGINE_DIR}/{starter.ENGINE_BIN}')
        member.size = len(binary)
        tar.addfile(member, io.BytesIO(binary))
    data = archive.getvalue()
    monkeypatch.setattr(starter, 'ENGINE', replace(starter.ENGINE, size=len(data), sha256=sha256(data).hexdigest()))
    return data, binary


@pytest.fixture
def download_clock(monkeypatch):
    from lmdash import starter_assets as starter

    class Clock:
        now = 0

        def __call__(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(starter, 'monotonic', clock)
    return clock


@pytest.fixture
def delay_final_hash(monkeypatch, download_clock):
    from lmdash import starter_assets as starter

    def delay(*, size, seconds):
        # Use a real file and SHA-256. Only the last update advances time.
        monkeypatch.setattr(starter, '_CHUNK', size - 1)
        chunks = []

        class TimedHash:
            def __init__(self):
                self.digest = sha256()

            def update(self, chunk):
                self.digest.update(chunk)
                chunks.append(len(chunk))
                if len(chunk) == 1:
                    download_clock.now += seconds

            def hexdigest(self):
                return self.digest.hexdigest()

        monkeypatch.setattr(starter, 'sha256', TimedHash)
        return chunks

    return delay


@pytest.fixture
def timed_downloads(monkeypatch, download_clock):
    from lmdash import starter_assets as starter

    responses, requests = {}, []

    class Peer:
        def __init__(self, size, packets):
            header = f'HTTP/1.1 200 OK\r\nContent-Length: {size}\r\n\r\n'.encode()
            self.packets = iter(chain([(0, header)], packets))

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            pass

        def settimeout(self, timeout):
            self.timeout = timeout

        def sendall(self, request):
            requests.append(request)

        def recv_into(self, buffer, size):
            delay, data = next(self.packets, (0, b''))
            download_clock.now += min(delay, self.timeout)
            if delay >= self.timeout:
                raise TimeoutError
            assert len(data) <= size
            buffer[:len(data)] = data
            return len(data)

    def connect(host, _budget):
        return Peer(*responses[host].pop(0))

    monkeypatch.setattr(starter, '_connect_tls', connect)
    return responses, requests


def _throttle(data, packets, delay):
    assert len(data) >= packets
    for i in range(packets):
        yield delay, data[i * len(data) // packets:(i + 1) * len(data) // packets]


def test_throttled_pair_gets_a_fresh_deadline_for_each_asset(
        tmp_path, engine_archive_fixture, timed_model_fixture, timed_downloads, download_clock):
    starter, model = timed_model_fixture
    archive, binary = engine_archive_fixture
    responses, _ = timed_downloads
    responses[starter.ENGINE.hosts[0]] = [(len(archive), _throttle(archive, 80, 7))]
    responses[starter.MODEL.hosts[0]] = [(len(model), _throttle(model, 360, 7))]
    assets = starter.StarterAssets(tmp_path / 'data')

    assets.start([starter.ENGINE.id, starter.MODEL.id])

    # Engine takes 560s and model takes 2520s, with no socket idle over 7s.
    outcome = finished(assets)
    assert (outcome['state'], outcome['error']) == ('complete', None)
    assert download_clock.now == 3080
    assert outcome['received'] == outcome['total'] == len(archive) + len(model)
    assert assets.engine_path.read_bytes() == binary
    assert assets.model_path.read_bytes() == model
    assert set(assets.root.iterdir()) == {assets.engine_path.parent, assets.model_path}


def test_model_socket_idle_limit_stays_short_after_a_slow_engine(
        tmp_path, engine_archive_fixture, model_fixture, timed_downloads, download_clock):
    starter, model = model_fixture
    archive, binary = engine_archive_fixture
    responses, _ = timed_downloads
    responses[starter.ENGINE.hosts[0]] = [(len(archive), _throttle(archive, 85, 7))]
    responses[starter.MODEL.hosts[0]] = [(len(model), [(0, model[:1]), (9, model[1:])])]
    assets = starter.StarterAssets(tmp_path / 'data')

    assets.start([starter.ENGINE.id, starter.MODEL.id])

    outcome = finished(assets)
    assert (outcome['state'], outcome['error']) == ('failed', 'The starter download timed out. Try again.')
    assert download_clock.now == 595 + 8
    assert assets.engine_path.read_bytes() == binary
    assert list(assets.root.iterdir()) == [assets.engine_path.parent]


@pytest.mark.parametrize('interrupt', ['deadline', 'cancel'])
def test_engine_extraction_stops_without_publishing(
        tmp_path, monkeypatch, engine_archive_fixture, timed_model_fixture, timed_downloads, download_clock, interrupt):
    starter, model = timed_model_fixture
    archive, _ = engine_archive_fixture
    responses, _ = timed_downloads
    responses[starter.MODEL.hosts[0]] = [(len(model), _throttle(model, 90, 7))]
    responses[starter.ENGINE.hosts[0]] = [(len(archive), _throttle(archive, 85, 7))]
    assets = starter.StarterAssets(tmp_path / 'data')
    extracting, resume = Event(), Event()
    extractfile = tarfile.TarFile.extractfile

    def pause_extraction(tar, member):
        extracting.set()
        assert resume.wait(4)
        return extractfile(tar, member)

    monkeypatch.setattr(tarfile.TarFile, 'extractfile', pause_extraction)
    job = assets.start([starter.MODEL.id, starter.ENGINE.id])
    try:
        if not extracting.wait(2):
            pytest.fail(f'Engine extraction never started: {assets.job()}')
        assert download_clock.now == 630 + 595
        if interrupt == 'cancel':
            assert assets.cancel(job['id'])['state'] == 'cancelling'
        else:
            download_clock.now += 5  # The engine's own ten minutes run out in extraction.
    finally:
        resume.set()

    outcome = finished(assets)
    expected = ('cancelled', None) if interrupt == 'cancel' else ('failed', 'The starter download timed out. Try again.')
    assert (outcome['state'], outcome['error']) == expected
    assert assets.model_path.read_bytes() == model
    assert list(assets.root.iterdir()) == [assets.model_path]


def test_model_deadline_discards_partial_and_retry_fetches_only_the_model(
        tmp_path, monkeypatch, engine_archive_fixture, timed_model_fixture, timed_downloads, download_clock):
    starter, model = timed_model_fixture
    archive, binary = engine_archive_fixture
    responses, requests = timed_downloads
    responses[starter.ENGINE.hosts[0]] = [(len(archive), [(0, archive)])]
    responses[starter.MODEL.hosts[0]] = [(len(model), _throttle(model, 400, 7)), (len(model), [(0, model)])]
    # Write several chunks to staging before the tiny throttled response times out.
    monkeypatch.setattr(starter, '_CHUNK', 16)
    assets = starter.StarterAssets(tmp_path / 'data')
    selected = [starter.ENGINE.id, starter.MODEL.id]

    assets.start(selected)

    timeout = finished(assets)
    assert (timeout['state'], timeout['error']) == ('failed', 'The starter download timed out. Try again.')
    assert download_clock.now == 2700
    assert len(archive) < timeout['received'] < timeout['total']
    assert list(assets.root.iterdir()) == [assets.engine_path.parent]
    engine_before = assets.engine_path.stat()
    assert assets.engine_path.read_bytes() == binary

    assets.start(selected)

    retry = finished(assets)
    assert retry['state'] == 'complete'
    assert retry['received'] == retry['total'] == len(archive) + len(model)
    assert os.path.samestat(assets.engine_path.stat(), engine_before)
    assert assets.model_path.read_bytes() == model
    assert set(assets.root.iterdir()) == {assets.engine_path.parent, assets.model_path}
    assert len(requests) == 3 and requests[1] == requests[2]
    assert b'\r\nrange:' not in requests[2].lower()


def test_unknown_asset_and_duplicate_ids_are_rejected_without_network_or_storage(tmp_path, model_fixture):
    starter, _ = model_fixture
    assets = starter.StarterAssets(tmp_path / 'data', chunks=lambda *_: pytest.fail('Unexpected download'))
    assert assets.job() is None
    for ids in ([], ['https://example.invalid/a'], [starter.MODEL.id, starter.MODEL.id]):
        with pytest.raises(ValueError, match='built-in'):
            assets.start(ids)
    assert not (tmp_path / 'data').exists()


@pytest.mark.parametrize('bad', ['interrupted', 'short', 'checksum', 'oversize', 'cancel'])
def test_failed_download_cleans_staging_and_retry_publishes_exact_bytes(tmp_path, model_fixture, bad):
    starter, data = model_fixture
    started, release = Event(), Event()
    calls = []

    def chunks(asset, budget):
        calls.append(asset.id)
        if len(calls) > 1:
            yield data
        elif bad == 'oversize':
            yield data + b'!'
        elif bad == 'checksum':
            yield bytes(asset.size)
        else:
            yield data[:3]
            if bad == 'interrupted':
                raise OSError('connection reset')
            if bad == 'cancel':
                started.set()
                assert release.wait(2)
                yield data[3:]

    assets = starter.StarterAssets(tmp_path / 'data', chunks=chunks)
    job = assets.start([starter.MODEL.id])
    if bad == 'cancel':
        try:
            assert started.wait(2)
            with pytest.raises(RuntimeError):
                assets.cancel('not-this-job')
            assert assets.cancel(job['id'])['state'] == 'cancelling'
        finally:
            release.set()
    outcome = finished(assets)
    assert outcome['state'] == ('cancelled' if bad == 'cancel' else 'failed')
    assert list(assets.model_path.parent.iterdir()) == []
    assets.start([starter.MODEL.id])
    assert finished(assets)['state'] == 'complete'
    assert assets.model_path.read_bytes() == data
    assert assets.model_path.stat().st_mode & 0o777 == 0o600
    assert list(assets.model_path.parent.iterdir()) == [assets.model_path]


@pytest.mark.parametrize('existing', ['correct', 'other', 'symlink'])
def test_existing_model_is_reused_or_left_untouched(tmp_path, model_fixture, existing):
    starter, data = model_fixture
    assets = starter.StarterAssets(tmp_path / 'data', chunks=lambda *_: pytest.fail('Unexpected download'))
    path = assets.model_path
    path.parent.mkdir(parents=True, mode=0o700)
    target = tmp_path / 'unrelated'
    if existing == 'symlink':
        target.write_bytes(data)
        path.symlink_to(target)
    else:
        path.write_bytes(data if existing == 'correct' else b'unrelated')
        path.chmod(0o600)
    before = path.lstat()
    assets.start([starter.MODEL.id])
    assert finished(assets)['state'] == ('complete' if existing == 'correct' else 'failed')
    assert path.lstat() == before
    if existing == 'symlink':
        assert path.readlink() == target


@pytest.mark.parametrize('matches_digest', [True, False], ids=['correct-digest', 'wrong-digest'])
def test_cached_verification_times_out_during_final_hash(tmp_path, model_fixture, delay_final_hash, matches_digest):
    starter, data = model_fixture
    assets = starter.StarterAssets(tmp_path / 'data')
    path = assets.model_path
    path.parent.mkdir(parents=True, mode=0o700)
    cached = data if matches_digest else b'!' * len(data)
    path.write_bytes(cached)
    path.chmod(0o600)
    before = starter._file_identity(path.stat())
    chunks = delay_final_hash(size=len(data), seconds=16)  # Model verification has 15 seconds.

    with pytest.raises(TimeoutError):
        assets.verify_model()

    assert chunks == [len(data) - 1, 1]
    assert starter._file_identity(path.stat()) == before
    assert path.read_bytes() == cached


def test_normal_quit_refuses_until_cancel_has_cleaned_staging(profile, model_fixture, monkeypatch):
    from lmdash.__main__ import assemble
    from lmdash import starter_assets
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    starter, data = model_fixture
    copying, release = Event(), Event()

    def chunks(asset, budget):
        yield data[:1]
        copying.set()
        assert release.wait(3)
        yield data[1:]

    monkeypatch.setattr(Supervisor, 'detect', lambda: Supervisor('user_manager_unavailable'))
    monkeypatch.setattr(starter_assets, '_https_chunks', chunks)
    backend = assemble(Settings.load())
    assets = backend.setup.starter_access()
    job = assets.start([starter.MODEL.id])
    try:
        assert copying.wait(3)
        assert list(assets.root.iterdir())  # Incomplete staging exists.
        with pytest.raises(RuntimeError, match='download'):
            backend.runs.begin_shutdown()
        assert not backend.runs._shutting_down
        assert assets.cancel(job['id'])['state'] == 'cancelling'
        with pytest.raises(RuntimeError, match='download'):
            backend.runs.begin_shutdown()
    finally:
        release.set()
    assert finished(assets)['state'] == 'cancelled'
    assert list(assets.root.iterdir()) == []
    backend.runs.begin_shutdown()
    assert backend.runs._shutting_down
    with pytest.raises(RuntimeError, match='quitting'):
        assets.start([starter.MODEL.id])


@pytest.mark.parametrize('redirect,accepted', [
    ('https://us.aws.cdn.hf.co/path?upstream-signature=yes', True),
    ('https://cas-bridge.xethub.hf.co/path', True),
    ('http://us.aws.cdn.hf.co/path', False),
    ('https://huggingface.co.evil.test/path', False),
    ('https://user@huggingface.co/path', False),
    ('https://huggingface.co:8443/path', False),
    ('https://127.0.0.1/path', False),
    ('https://release-assets.githubusercontent.com/path', False),
])
def test_https_redirect_only_to_reviewed_exact_hosts(monkeypatch, model_fixture, redirect, accepted):
    starter, data = model_fixture
    requests = []

    class ScriptedPeer:
        def __init__(self, wire):
            self.wire = io.BytesIO(wire)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.wire.close()

        def settimeout(self, _remaining):
            pass

        def sendall(self, request):
            requests.append(request)

        def recv_into(self, buffer, size):
            return self.wire.readinto(memoryview(buffer)[:size])

    def connect(host, budget):
        assert budget.check() > 0
        if host == 'huggingface.co':
            return ScriptedPeer(f'HTTP/1.1 302 Found\r\nLocation: {redirect}\r\n\r\n'.encode())
        return ScriptedPeer(f'HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\n\r\n'.encode() + data)

    monkeypatch.setattr(starter, '_connect_tls', connect)
    budget = starter._Budget(monotonic() + 2, Event())
    if accepted:
        assert b''.join(starter._https_chunks(starter.MODEL, budget)) == data
    else:
        with pytest.raises(RuntimeError, match='unapproved'):
            list(starter._https_chunks(starter.MODEL, budget))
    assert len(requests) == (2 if accepted else 1)
    assert all(b'Authorization:' not in request and b'Cookie:' not in request for request in requests)


def test_https_reader_enforces_total_deadline_on_a_trickle():
    from lmdash import starter_assets as starter

    reader, writer = socket.socketpair()
    stop = Event()

    def trickle():
        try:
            while not stop.wait(0.025):
                writer.sendall(b'.')
        except OSError:
            pass

    thread = Thread(target=trickle)
    thread.start()
    with reader, writer:
        try:
            start = monotonic()
            budget = starter._Budget(start + 0.2, Event())
            with starter._HTTPSReader(reader, budget, 64).makefile('rb') as stream:
                with pytest.raises(TimeoutError):
                    stream.read(64)
            assert monotonic() - start < 1
        finally:
            stop.set()
            thread.join(1)


@pytest.mark.parametrize('extra', [None, 'traversal', 'link', 'duplicate', 'sparse', 'oversize'])
def test_engine_unpack_publishes_only_the_reviewed_regular_files(tmp_path, monkeypatch, extra):
    import lmdash.starter_assets as starter
    binary = b'synthetic-llama-server'
    members = {'llama-server': (len(binary), sha256(binary).hexdigest())}
    monkeypatch.setattr(starter, '_ENGINE_MEMBERS', members)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as tar:
        def add(name, data=b'', kind=tarfile.REGTYPE, link=''):
            info = tarfile.TarInfo(name)
            info.type, info.size, info.linkname, info.mode = kind, len(data), link, 0o4777
            tar.addfile(info, io.BytesIO(data))
        prefix = starter.ENGINE_DIR
        add(prefix, kind=tarfile.DIRTYPE)
        add(f'{prefix}/llama-server', binary + (b'!' if extra == 'oversize' else b''))
        if extra == 'traversal':
            add(f'{prefix}/../escape', b'escape')
        elif extra == 'link':
            add(f'{prefix}/foreign', kind=tarfile.SYMTYPE, link='/tmp/unrelated')
        elif extra == 'duplicate':
            add(f'{prefix}/llama-server', binary)
        elif extra == 'sparse':
            add(f'{prefix}/LICENSE', kind=tarfile.GNUTYPE_SPARSE)
    body = archive.getvalue()
    monkeypatch.setattr(starter, 'ENGINE', replace(starter.ENGINE, size=len(body), sha256=sha256(body).hexdigest()))
    assets = starter.StarterAssets(tmp_path / 'data', chunks=lambda *_: iter([body]))
    assets.start([starter.ENGINE.id])
    assert finished(assets)['state'] == ('failed' if extra else 'complete')
    assert not (assets.root / 'escape').exists()
    if extra:
        assert list(assets.root.iterdir()) == []
    else:
        assert list(assets.engine_path.parent.iterdir()) == [assets.engine_path]
        assert assets.engine_path.read_bytes() == binary
        assert assets.engine_path.stat().st_mode & 0o7777 == 0o700
        assets.verify_engine()
        assets.engine_path.write_bytes(bytes(len(binary)))
        with pytest.raises(RuntimeError, match='verification'):
            assets.verify_engine()


def test_blank_setup_and_recheck_expose_manifest_without_network_or_engine_probe(profile, monkeypatch):
    from lmdash import setup, starter_assets
    from lmdash.settings import Settings

    def forbidden(*_args):
        pytest.fail('Ordinary setup must not download or execute an engine')

    monkeypatch.setattr(starter_assets, '_https_chunks', forbidden)
    monkeypatch.setattr(setup, '_confirm_binary', forbidden)
    settings = Settings.load()
    with listener() as (sock, port):
        backend = backend_for(settings, default_port=port)
        with client_for(backend, settings) as client:
            for result in (client.get('/api/setup/status'), client.post('/api/setup/recheck', json={})):
                assert result.is_success, result.text
                state = result.json()['starter']
                assert state['engine']['id'] == 'llama-cpu' and state['model']['id'] == 'qwen-cpu'
                assert not state['engine_downloaded'] and not state['model_downloaded']
                assert state['launch'] is None
            for data in ({'asset_ids': ['unknown']}, {'asset_ids': ['llama-cpu'], 'path': '/tmp/other'}):
                assert client.post('/api/setup/starter/download', json=data).status_code == 422
            assert client.get('/api/setup/starter/job').json() is None
        assert not select([sock], [], [], 0)[0]
    assert not (settings.data / 'starter-assets').exists()


@pytest.fixture
def local_starter(profile, monkeypatch):
    from lmdash import engine, starter_assets as starter
    from lmdash.settings import Settings

    settings = Settings.load()
    assets = starter.StarterAssets(settings.data)
    assets.root.mkdir(parents=True, mode=0o700)
    assets.engine_path.parent.mkdir(mode=0o700)
    marker = profile / 'approved compatibility calls'
    binary = fake_build(assets.engine_path, CORE_FLAGS + STARTER_FLAGS +
                        ['--device', '--no-kv-offload', '--no-op-offload', '--no-mmproj', '--reasoning'],
                        version=engine.STARTER_VERSION, marker=marker)
    binary.write_text(binary.read_text().replace('/usr/bin/env python3', sys.executable, 1))
    binary.chmod(0o700)
    path = gguf(assets.model_path, layers=1, tensors=('blk.24.nextn.eh_proj.weight',))
    path.chmod(0o600)
    monkeypatch.setattr(starter, '_ENGINE_MEMBERS', {binary.name: (binary.stat().st_size, sha256(binary.read_bytes()).hexdigest())})
    monkeypatch.setattr(starter, 'MODEL', replace(starter.MODEL, size=path.stat().st_size,
                                                sha256=sha256(path.read_bytes()).hexdigest()))
    return settings, assets, marker


def test_new_starter_download_preserves_previous_model_and_presets(local_starter, monkeypatch):
    from lmdash import starter_assets as starter

    settings, assets, marker = local_starter
    payload = assets.model_path.read_bytes()
    assets.model_path.unlink()
    old = gguf(assets.root / 'qwen2.5-0.5b-instruct-q4_k_m.gguf', arch='qwen2')
    old.chmod(0o600)
    before = (starter._file_identity(old.stat()), old.read_bytes())
    library = backend_for(settings, default_port=spare_port()).library
    previous = library.add(str(old))
    library.save_preset(previous['id'], 'My CPU settings', {'alias': 'Keep me', 'context': 3072, 'gpu_layers': '0'})
    presets = library.presets(previous['id'])
    fetched = []

    def fetch(asset, _budget):
        fetched.append(asset.filename)
        yield payload

    monkeypatch.setattr(starter, '_https_chunks', fetch)
    backend = backend_for(settings, default_port=spare_port())
    with client_for(backend, settings) as client:
        status = client.get('/api/setup/status').json()['starter']
        assert status['engine_downloaded'] and not status['model_downloaded']
        assert status['model_id'] is None and not fetched
        assets.start([starter.ENGINE.id, starter.MODEL.id])
        assert finished(assets)['state'] == 'complete'
        assert fetched == ['Qwen3.5-0.8B-Q4_K_M.gguf']
        assert client.get('/api/setup/status').json()['starter']['model_id'] is None
        added = client.post('/api/setup/starter/model', json={}).json()['starter']
        assert added['model_id'] and added['model_id'] != previous['id']
        assert not marker.exists()
    reopened = backend_for(settings, default_port=spare_port()).library
    assert previous in reopened.models() and reopened.presets(previous['id']) == presets
    assert (starter._file_identity(old.stat()), old.read_bytes()) == before


def test_explicit_starter_engine_verify_can_retry_after_hash_timeout(local_starter, delay_final_hash):
    from lmdash import starter_assets as starter

    settings, assets, marker = local_starter
    binary = assets.engine_path
    original = binary.read_bytes()
    identity = starter._file_identity(binary.stat())
    chunks = delay_final_hash(size=len(original), seconds=11)  # Engine verification has 10 seconds.
    with listener() as (sock, port):
        backend = backend_for(settings, default_port=port)
        config = settings.config_path.read_bytes()
        with client_for(backend, settings) as client:
            response = client.post('/api/setup/starter/engine', json={})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result['engine']['state'] == 'needs_input'
            assert result['engine']['reason'] == 'starter_verification_timed_out'
            assert result['starter']['engine_downloaded'] and not result['starter']['engine_verified']
            assert 'recovery' not in result and str(assets.root) not in response.text
            assert chunks == [len(original) - 1, 1] and not marker.exists()
            assert settings.config_path.read_bytes() == config
            assert starter._file_identity(binary.stat()) == identity and binary.read_bytes() == original
            assert not select([sock], [], [], 0)[0]

            delay_final_hash(size=len(original), seconds=0)
            retry = client.post('/api/setup/starter/engine', json={})
            assert retry.is_success and retry.json()['starter']['engine_verified'], retry.text
            assert marker.read_text().splitlines() == ['--version', '--help']
            assert starter._file_identity(binary.stat()) == identity and binary.read_bytes() == original


@pytest.mark.parametrize('rejected', ['engine', 'model'])
def test_rejected_cached_asset_can_be_moved_aside_without_clobbering_peer(local_starter, monkeypatch, rejected):
    from lmdash import starter_assets as starter

    settings, assets, marker = local_starter
    engine = rejected == 'engine'
    target = assets.engine_path if engine else assets.model_path
    peer = assets.model_path if engine else assets.engine_path
    asset_id, peer_id = (starter.ENGINE.id, starter.MODEL.id) if engine else (starter.MODEL.id, starter.ENGINE.id)
    original = target.read_bytes()
    corrupt = b'!' * len(original)  # Same-size contents satisfy passive metadata checks.
    target.write_bytes(corrupt)
    peer_identity, peer_bytes = starter._file_identity(peer.stat()), peer.read_bytes()
    target_identity = starter._file_identity(target.stat())
    sentinel = assets.root / 'unrelated destination'
    sentinel.write_bytes(b'leave me alone')
    moved = assets.root / 'moved aside'
    payload = original
    if engine:
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w:gz') as tar:
            directory = tarfile.TarInfo(starter.ENGINE_DIR)
            directory.type = tarfile.DIRTYPE
            tar.addfile(directory)
            member = tarfile.TarInfo(f'{starter.ENGINE_DIR}/{target.name}')
            member.size = len(original)
            tar.addfile(member, io.BytesIO(original))
        payload = archive.getvalue()
        monkeypatch.setattr(starter, 'ENGINE', replace(starter.ENGINE, size=len(payload), sha256=sha256(payload).hexdigest()))

    fetched, verified = [], []
    verify_file = starter._verify_file

    def fetch(asset, _budget):
        fetched.append(asset.id)
        yield payload

    def verify(directory, name, *args):
        verified.append(name)
        return verify_file(directory, name, *args)

    monkeypatch.setattr(starter, '_https_chunks', fetch)
    monkeypatch.setattr(starter, '_verify_file', verify)
    base = '/api/setup/starter'
    backend = backend_for(settings, default_port=spare_port())
    hint = {'asset_id': asset_id}
    with client_for(backend, settings) as client:
        def download_pair():
            assert client.post(f'{base}/download', json={'asset_ids': [peer_id, asset_id]}).status_code == 202
            until = monotonic() + 4
            while monotonic() < until:
                response = client.get(f'{base}/job')
                if response.json()['state'] != 'downloading':
                    return response
                sleep(0.01)
            raise AssertionError('Starter job did not settle')

        status = client.get('/api/setup/status')
        facts = status.json()['starter']
        assert facts['engine_downloaded'] and facts['model_downloaded']
        assert not facts['engine_verified'] and facts['model_id'] is None
        assert not verified and not marker.exists() and not fetched
        assert str(assets.root) not in status.text

        approved = client.post(f'{base}/{rejected}', json={})
        assert approved.status_code == 409, approved.text
        assert approved.json()['recovery'] == hint
        assert str(assets.root) not in approved.text
        assert not marker.exists() and not backend.library.models()

        failed_job = download_pair()
        assert failed_job.json()['state'] == 'failed' and failed_job.json()['recovery'] == hint
        assert str(assets.root) not in failed_job.text
        assert not fetched

        for body in ({'asset_id': str(sentinel)}, {**hint, 'path': str(sentinel)}):
            assert client.post(f'{base}/recovery', json=body).status_code == 422
        assert client.post(f'{base}/recovery', json={'asset_id': peer_id}).status_code == 409
        steps = client.post(f'{base}/recovery', json=hint)
        assert steps.status_code == 200 and steps.headers['cache-control'] == 'no-store'
        destination = target.parent if engine else target
        assert steps.json() == {**hint, 'folder': str(assets.root), 'name': destination.name}
        assert target.read_bytes() == corrupt and starter._file_identity(target.stat()) == target_identity
        assert sentinel.read_bytes() == b'leave me alone'

        destination.rename(moved)  # Only the user moves the rejected destination.
        assert client.post(f'{base}/recovery', json=hint).status_code == 409
        facts = client.post('/api/setup/recheck', json={}).json()['starter']
        assert not facts[f'{rejected}_downloaded']
        assert facts[f'{"model" if engine else "engine"}_downloaded']
        assert not fetched
        verified.clear()
        job = download_pair().json()
        assert job['state'] == 'complete' and job.get('recovery') is None
        assert fetched == [asset_id] and peer.name in verified
        assert target.read_bytes() == original
        assert (moved / target.name if engine else moved).read_bytes() == corrupt
        assert starter._file_identity(peer.stat()) == peer_identity and peer.read_bytes() == peer_bytes
        assert sentinel.read_bytes() == b'leave me alone'


def test_starter_recovery_refuses_to_show_move_steps_until_owned_run_stops(local_starter, monkeypatch):
    from types import SimpleNamespace

    from lmdash import runs, starter_assets
    from lmdash.settings import locked_reservations
    from lmdash.supervisor import Supervisor

    settings, assets, _ = local_starter
    corrupt = b'!' * assets.model_path.stat().st_size
    assets.model_path.write_bytes(corrupt)
    port = spare_port()
    backend = backend_for(settings, default_port=port)
    backend.runs.supervisor = Supervisor()
    record = {'id': 'a' * 32, 'owner': 'b' * 32, 'port': port, 'name': 'Fixture',
              'argv': [str(assets.engine_path), '-m', str(assets.model_path)]}
    backend.runs._write(record)
    props = {'Id': backend.runs._unit(record), 'Description': 'LMDash ' + record['owner'],
             'Transient': 'yes', 'LoadState': 'loaded', 'ActiveState': 'active', 'Job': '', 'MainPID': '42'}
    monkeypatch.setattr(runs, '_show', lambda unit: props.copy())

    def stop(argv, **_):
        assert argv == ['systemctl', '--user', 'stop', props['Id']]
        props.update(ActiveState='inactive', MainPID='0')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(runs, '_command', stop)
    monkeypatch.setattr(runs, '_json_get', lambda *_: pytest.fail('Recovery must not probe the runtime'))
    path = '/api/setup/starter/recovery'
    with client_for(backend, settings) as client:
        body = {'asset_id': starter_assets.MODEL.id}
        with locked_reservations(settings.state):
            busy = client.post(path, json=body)
            assert busy.status_code == 409 and str(assets.root) not in busy.text
        blocked = client.post(path, json=body)
        assert blocked.status_code == 409 and 'Stop' in blocked.json()['detail']
        assert str(assets.root) not in blocked.text
        assert client.post('/api/stop', json={'expected_run_id': record['id']}).status_code == 200
        assert client.post(path, json=body).json()['name'] == assets.model_path.name
        assert assets.model_path.read_bytes() == corrupt


@pytest.mark.parametrize('claim', [{'submission_pending': True}, {'failure': 'Unconfirmed fixture failure'}],
                         ids=['pending-submission', 'unreleased-failure'])
def test_starter_recovery_denies_persisted_unresolved_claim(local_starter, monkeypatch, claim):
    from lmdash import runs, starter_assets
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    settings, assets, _ = local_starter
    corrupt = b'!' * assets.model_path.stat().st_size
    assets.model_path.write_bytes(corrupt)
    port = spare_port()
    first = backend_for(settings, default_port=port)
    record = {'id': 'a' * 32, 'owner': 'b' * 32, 'port': port, 'name': 'Fixture',
              'argv': [str(assets.engine_path), '-m', str(assets.model_path)], **claim}
    first.runs._write(record)
    ownership_file = settings.state / 'run.json'
    original = ownership_file.read_bytes()
    unit = first.runs._unit(record)

    def describe(requested_unit):
        assert requested_unit == unit
        return {'Id': unit, 'LoadState': 'loaded', 'ActiveState': 'inactive', 'MainPID': '0',
                'Description': 'LMDash ' + record['owner'], 'Transient': 'yes', 'Job': ''}

    monkeypatch.setattr(runs, '_show', describe)
    monkeypatch.setattr(runs, '_command', lambda *_a, **_kw: pytest.fail('Recovery must not control the runtime'))
    monkeypatch.setattr(runs, '_json_get', lambda *_a: pytest.fail('Recovery must not probe the runtime'))
    restored = Settings.load()
    backend = backend_for(restored, default_port=port)
    backend.runs.supervisor = Supervisor()
    path, body = '/api/setup/starter/recovery', {'asset_id': starter_assets.MODEL.id}
    with client_for(backend, restored) as client:
        denied = client.post(path, json=body)
        assert denied.status_code == 409
        assert denied.json() == {'detail': 'Stop any managed model in LMDash and check again before moving starter files.'}
        assert ownership_file.read_bytes() == original
        assert assets.model_path.read_bytes() == corrupt

        # An inactive unit is necessary, but only a settled record allows the location.
        settled = {key: value for key, value in record.items() if key != 'submission_pending'}
        backend.runs._write({**settled, 'failure': 'Fixture failure', 'port_released': True})
        run = client.get('/api/status').json()['run']
        assert run['managed'] and run['state'] == 'failed' and run['run_id'] == record['id']
        approved = client.post(path, json=body)
        assert approved.status_code == 200
        assert approved.json() == {**body, 'folder': str(assets.root), 'name': assets.model_path.name}
        assert assets.model_path.read_bytes() == corrupt


def test_verified_starter_seeds_thinking_off_only_on_first_add(local_starter):
    settings, assets, _ = local_starter
    backend = backend_for(settings, default_port=spare_port())
    library = backend.library
    other = settings.data / 'imports' / assets.model_path.name
    other.parent.mkdir()
    shutil.copy2(assets.model_path, other)
    imported = library.add(str(other))
    assert library.presets(imported['id'])[0]['options']['reasoning'] is None
    with client_for(backend, settings) as client:
        endpoint = '/api/setup/starter/model'
        model_id = client.post(endpoint, json={}).json()['starter']['model_id']
        [preset] = library.presets(model_id)
        opts = preset['options']
        assert opts['reasoning'] == 'off' and opts['mtp'] is False
        changed = library.update_preset(model_id, preset['id'], {**opts, 'reasoning': 'on', 'mtp': True})
        assert client.post(endpoint, json={}).json()['starter']['model_id'] == model_id
        assert library.presets(model_id) == [changed]


def test_starter_registers_only_the_pinned_pair_after_separate_approvals(local_starter, monkeypatch):
    from lmdash.supervisor import Supervisor
    from lmdash.engine import pinned_cpu_starter_argv

    settings, assets, marker = local_starter
    with listener() as (sock, port):
        backend = backend_for(settings, default_port=port)
        backend.runs.supervisor = Supervisor()
        monkeypatch.setattr(backend.runs, 'launch', lambda *_a, **_kw: pytest.fail('Setup must not launch'))
        with client_for(backend, settings) as client:
            status = client.post('/api/setup/recheck', json={}).json()['starter']
            assert status['engine_downloaded'] and status['model_downloaded']
            assert not status['engine_verified'] and status['model_id'] is None
            assert not marker.exists()
            assert not backend.library.models()
            used = client.post('/api/setup/starter/engine', json={})
            assert used.is_success, used.text
            assert used.json()['starter']['engine_verified']
            assert marker.read_text().splitlines() == ['--version', '--help']
            assert not backend.library.models()
            # Do not scan a sibling model, even when it is in the starter directory.
            gguf(assets.root / 'unrelated.gguf')
            added = client.post('/api/setup/starter/model', json={})
            assert added.is_success, added.text
            launch = added.json()['starter']['launch']
            [model] = backend.library.models()
            assert launch == {'model_id': model['id'], 'engine': 'llama.cpp', 'options': {}, 'starter': True}
            assert model['path'] == str(assets.model_path)
            preview = client.post('/api/preview', json=launch)
            assert preview.is_success, preview.text
            assert preview.json()['argv'] == pinned_cpu_starter_argv(assets.engine_path, model, port=settings.inference_port)
            assert client.post('/api/preview', json={**launch, 'options': {'gpu_layers': 'all'}}).status_code == 422
            assets.engine_path.write_bytes(bytes(assets.engine_path.stat().st_size))
            assert client.post('/api/preview', json=launch).status_code == 409
            assert marker.read_text().splitlines() == ['--version', '--help']
        assert not select([sock], [], [], 0)[0]


def test_starter_launches_the_reviewed_alternate_port_without_contacting_the_default(local_starter, monkeypatch):
    from lmdash import runs
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    settings, _, _ = local_starter
    submissions = []

    def manager(argv, **_):
        if argv == ['systemd-run', '--help']:
            return subprocess.CompletedProcess(argv, 0, '--expand-environment=no', '')
        submissions.append(argv[argv.index('--') + 5:])  # Skip the starter's env wrapper.
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(runs, '_command', manager)
    with listener() as (foreign, default):
        settings.initialize()
        settings.config_path.write_text(f'version = 1\ninference_port = {default}\n')
        settings = Settings.load()
        backend = backend_for(settings, default_port=default)
        backend.runs.supervisor = Supervisor()
        monkeypatch.setattr(backend.runs, '_describe', lambda _: {'LoadState': 'not-found', 'ActiveState': 'inactive', 'Job': ''})
        with client_for(backend, settings) as client:
            assert client.post('/api/setup/starter/engine', json={}).json()['starter']['engine_verified']
            base = client.post('/api/setup/starter/model', json={}).json()['starter']['launch']
            config = settings.config_path.read_bytes()
            presets = client.get(f'/api/presets/{base["model_id"]}').json()
            [preset] = presets['presets']
            ordinary = {'model_id': base['model_id'], 'options': {k: v for k, v in preset['options'].items() if k != 'port'}}
            assert client.post('/api/preview', json=base).json()['port'] == default
            collision = client.post('/api/launch', json=base)
            assert collision.status_code == 409 and f'port {default} is occupied' in collision.text
            assert not submissions and backend.runs._read() is None

            with socket.socket() as newcomer:
                newcomer.bind(('127.0.0.1', 0))
                alternate = newcomer.getsockname()[1]
                request = {**base, 'starter_port': alternate}
                preview = client.post('/api/preview', json=request)
                assert preview.is_success, preview.text
                reviewed = preview.json()
                assert reviewed['port'] == alternate
                assert reviewed['argv'][reviewed['argv'].index('--port') + 1] == str(alternate)
                newcomer.listen()
                collision = client.post('/api/launch', json=request)
                assert collision.status_code == 409 and f'port {alternate} is occupied' in collision.text
                assert not submissions and backend.runs._read() is None
                assert not select([newcomer], [], [], 0)[0]
            launched = client.post('/api/launch', json=request)
            assert launched.is_success, launched.text
            assert submissions == [reviewed['argv']]
            saved = backend.runs._read()
            assert saved['port'] == alternate and saved['configuration'] == request
            normal_preview = client.post('/api/preview', json=ordinary)
            assert normal_preview.is_success, normal_preview.text
            assert normal_preview.json()['port'] == default
            assert client.get(f'/api/presets/{base["model_id"]}').json() == presets
            assert settings.config_path.read_bytes() == config
        assert not select([foreign], [], [], 0)[0]


@pytest.mark.parametrize('mismatch', [False, True])
def test_starter_restore_uses_the_saved_port_and_refuses_mismatched_metadata(local_starter, monkeypatch, mismatch):
    from lmdash import runs
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    settings, _, _ = local_starter
    with listener() as (foreign, current_default):
        with listener() as (_, saved_port):
            settings.initialize()
            settings.config_path.write_text(f'version = 1\ninference_port = {current_default}\n')
            settings = Settings.load()
        backend = backend_for(settings, default_port=current_default)
        backend.runs.supervisor = Supervisor()
        failed_id = 'a' * 32
        failed = {'LoadState': 'loaded', 'ActiveState': 'failed', 'Job': '', 'Result': 'exit-code', 'ExecMainStatus': '1'}
        inactive = {'LoadState': 'not-found', 'ActiveState': 'inactive', 'Job': ''}
        submissions = []

        def manager(argv, **_):
            if argv == ['systemd-run', '--help']:
                return subprocess.CompletedProcess(argv, 0, '--expand-environment=no', '')
            if argv[:3] == ['systemctl', '--user', 'reset-failed']:
                failed.update(inactive)
            else:
                assert argv[0] == 'systemd-run'
                submissions.append(argv[argv.index('--') + 5:])
            return subprocess.CompletedProcess(argv, 0, '', '')

        monkeypatch.setattr(runs, '_command', manager)
        monkeypatch.setattr(backend.runs, '_describe', lambda r: failed.copy() if r['id'] == failed_id else inactive)
        with client_for(backend, settings) as client:
            assert client.post('/api/setup/starter/engine', json={}).json()['starter']['engine_verified']
            base = client.post('/api/setup/starter/model', json={}).json()['starter']['launch']
            request = {**base, 'starter_port': saved_port}
            preview = client.post('/api/preview', json=request)
            assert preview.is_success, preview.text
            reviewed = preview.json()
            configuration = {**request, 'starter_port': current_default} if mismatch else request
            backend.runs._write({'id': failed_id, 'owner': 'b' * 32, 'argv': ['fixture'], 'name': 'Failed',
                                 'port': current_default, 'engine': 'llama.cpp',
                                 'previous': {'configuration': configuration, 'port': saved_port,
                                              'name': reviewed['model_name'], 'engine': 'llama.cpp'}})
            result = client.post('/api/restore', json={'expected_run_id': failed_id})
            saved = backend.runs._read()
            if mismatch:
                assert result.status_code == 409 and 'metadata' in result.text
                assert not submissions and saved['id'] == failed_id and failed['ActiveState'] == 'failed'
            else:
                assert result.is_success, result.text
                assert submissions == [reviewed['argv']]
                assert saved['port'] == saved_port and saved['configuration'] == request
        assert not select([foreign], [], [], 0)[0]


def test_starter_port_is_strict_and_rejects_other_launches_and_reserved_ports(local_starter, monkeypatch):
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    settings, _, _ = local_starter
    default, integration, observed, alternate = spare_port(), spare_port(), spare_port(), spare_port()
    settings.initialize()
    settings.config_path.write_text(f'version = 1\ninference_port = {default}\nobserve_llm_port = {observed}\n'
                                    f'comfyui_port = {integration}\n')
    settings = Settings.load()
    backend = backend_for(settings, default_port=default)
    backend.runs.supervisor = Supervisor()
    monkeypatch.setattr(backend.runs, 'launch', lambda *_a, **_kw: pytest.fail('Invalid port reached launch'))
    with client_for(backend, settings) as client:
        assert client.post('/api/setup/starter/engine', json={}).json()['starter']['engine_verified']
        request = client.post('/api/setup/starter/model', json={}).json()['starter']['launch']
        [preset] = client.get(f'/api/presets/{request["model_id"]}').json()['presets']
        ordinary = {'model_id': request['model_id'], 'options': preset['options']}
        for route in ('/api/preview', '/api/launch'):
            for value in (True, str(alternate), float(alternate), 1023, 65536):
                reply = client.post(route, json={**request, 'starter_port': value})
                assert reply.status_code == 422 and 'starter_port' in reply.text
            for value, detail in ((settings.port, 'dashboard port'), (integration, 'reserved'), (observed, 'reserved')):
                reply = client.post(route, json={**request, 'starter_port': value})
                assert reply.status_code == 422 and detail in reply.text
            reply = client.post(route, json={**ordinary, 'starter_port': alternate})
            assert reply.status_code == 422 and 'only' in reply.text and 'starter' in reply.text
        unrelated = client.post('/api/library/add', json={'path': str(gguf(settings.data / 'other.gguf'))}).json()['model']
        reply = client.post('/api/launch', json={**request, 'model_id': unrelated['id'], 'starter_port': alternate})
        assert reply.status_code == 409 and 'starter model' in reply.text


@pytest.mark.parametrize('changed', ['registration', 'catalog', 'engine', 'model', None])
def test_starter_revalidates_after_spec_construction(local_starter, monkeypatch, changed):
    from lmdash import runs
    from lmdash.settings import Settings, locked_reservations
    from lmdash.supervisor import Supervisor

    settings, assets, _ = local_starter
    port = spare_port()
    settings.initialize()
    settings.config_path.write_text(f'version = 1\ninference_port = {port}\n')
    settings = Settings.load()
    backend = backend_for(settings, default_port=port)
    backend.runs.supervisor = Supervisor()
    launch = backend.runs.launch
    constructed, resume = Event(), Event()
    submissions = []

    def pause_before_reservation(*args, **kwargs):
        constructed.set()
        assert resume.wait(4)
        return launch(*args, **kwargs)

    def manager(argv, **_):
        if argv == ['systemd-run', '--help']:
            return subprocess.CompletedProcess(argv, 0, '--expand-environment=no', '')
        submissions.append(argv)
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(backend.runs, 'launch', pause_before_reservation)
    monkeypatch.setattr(backend.runs, '_describe', lambda _: {'LoadState': 'not-found', 'ActiveState': 'inactive', 'Job': ''})
    monkeypatch.setattr(runs, '_command', manager)
    with client_for(backend, settings) as client:
        assert client.post('/api/setup/starter/engine', json={}).json()['starter']['engine_verified']
        request = client.post('/api/setup/starter/model', json={}).json()['starter']['launch']
        assert request
        replies = []
        worker = Thread(target=lambda: replies.append(client.post('/api/launch', json=request)), daemon=True)
        worker.start()
        try:
            assert constructed.wait(4)
            with locked_reservations(settings.state):
                if changed == 'registration':
                    settings.config_path.write_text(f'version = 1\ninference_port = {port}\n')
                elif changed == 'catalog':
                    assert backend.library.remove([request['model_id']])
                elif changed is not None:
                    path = assets.engine_path if changed == 'engine' else assets.model_path
                    # Same bytes and path, different inode from the approved one.
                    copy = path.with_suffix('.copy')
                    shutil.copy2(path, copy)
                    copy.replace(path)
        finally:
            resume.set()
            worker.join(5)
        assert not worker.is_alive()
        if changed is not None:
            assert [r.status_code for r in replies] == [409]
            assert not submissions and not (settings.state / 'run.json').exists()
        else:
            assert [r.status_code for r in replies] == [200]
            [submit] = submissions
            unit = Path(__file__).resolve().parents[1] / 'packaging/deb/lmdash-desktop.service'
            scrub = next(line for line in unit.read_text().splitlines() if line.startswith('UnsetEnvironment='))
            assert f'--property={scrub}' in submit
            assert submit[submit.index('--') + 1:][:4] == ['/usr/bin/env', '-i', 'LC_ALL=C', 'PATH=/usr/bin:/bin']


@pytest.mark.parametrize('changed', [None, 'different-model', 'catalog', 'file'], ids=[
    'exact-hidden-starter', 'different-model', 'catalog-changed-before-claim', 'file-changed-before-claim',
])
def test_restore_hidden_starter_from_saved_configuration(local_starter, monkeypatch, changed):
    from lmdash import runs
    from lmdash.engine import pinned_cpu_starter_argv
    from lmdash.supervisor import Supervisor

    settings, assets, _ = local_starter
    previous_port = spare_port()
    backend = backend_for(settings, default_port=previous_port)
    backend.runs.supervisor = Supervisor()
    # Identical GGUF bytes elsewhere are not the pinned starter asset.
    other_path = assets.root / 'different.gguf'
    shutil.copy2(assets.model_path, other_path)
    other = backend.library.add(str(other_path))
    submissions = []
    reached_claim = False

    def manager(argv, **_):
        nonlocal reached_claim
        if argv == ['systemd-run', '--help']:
            reached_claim = True
            if changed == 'catalog':
                with backend.library._db() as db:
                    db.execute('UPDATE models SET data=? WHERE id=?',
                               (json.dumps({**other, 'id': pinned['id']}), pinned['id']))
            elif changed == 'file':
                # Replace the pinned file with the same bytes but a new inode.
                other_path.replace(assets.model_path)
            return subprocess.CompletedProcess(argv, 0, '--expand-environment=no', '')
        assert argv[0] == 'systemd-run', argv
        submissions.append(argv)
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(runs, '_command', manager)
    monkeypatch.setattr(runs, '_show', lambda _: {'LoadState': 'not-found', 'ActiveState': 'inactive', 'Job': ''})
    with client_for(backend, settings) as client:
        assert client.post('/api/setup/starter/engine', json={}).json()['starter']['engine_verified']
        configured = client.post('/api/setup/starter/model', json={}).json()['starter']['launch']
        pinned = next(model for model in backend.library.models() if model['id'] == configured['model_id'])
        target = other if changed == 'different-model' else pinned
        configuration = {**configured, 'model_id': target['id']}
        argv = pinned_cpu_starter_argv(assets.engine_path, pinned, port=previous_port)
        record = {'id': 'a' * 32, 'owner': 'b' * 32, 'argv': argv, 'name': 'failed replacement',
                  'port': previous_port, 'failure': 'Replacement failed.', 'engine': 'llama.cpp',
                  'previous': {'configuration': configuration, 'name': assets.model_path.stem,
                               'port': previous_port, 'engine': 'llama.cpp'}}
        backend.runs._write(record)
        presets = backend.library.presets(target['id'])
        assert presets and backend.library.remove([target['id']])
        assert client.post('/api/preview', json=configuration).status_code == 404
        assert client.post('/api/launch', json=configuration).status_code == 404
        assert not submissions

        restored = client.post('/api/restore', json={'expected_run_id': record['id']})
        if changed is None:
            assert restored.is_success, restored.text
            assert restored.json()['run_id'] != record['id']
            [submit] = submissions
            assert f'--working-directory={assets.engine_path.parent}' in submit
            assert submit[submit.index('--') + 5:] == argv
            saved = backend.runs._read()
            assert (saved['configuration'], saved['port'], saved['argv']) == (configuration, previous_port, argv)
        else:
            assert restored.status_code == 409, restored.text
            assert reached_claim == (changed != 'different-model')
            assert not submissions and backend.runs._read() == record
        assert target['id'] not in [model['id'] for model in client.get('/api/library').json()['models']]
        assert backend.library.presets(target['id']) == presets


@pytest.mark.parametrize('alias', [False, True])
def test_starter_preserves_existing_custom_engine(local_starter, alias):
    from lmdash.settings import Settings

    settings, assets, marker = local_starter
    binary = settings.data / 'custom-server'
    if alias:
        binary.symlink_to(assets.engine_path)
    else:
        fake_build(binary)
    settings.config_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    config = f'version = 1\nllama_binary = "{binary}"\n'
    settings.config_path.write_text(config)
    settings.config_path.chmod(0o600)
    with listener() as (_, port):
        reloaded = Settings.load()
        with client_for(backend_for(reloaded, default_port=port), reloaded) as client:
            response = client.get('/api/setup/status')
            assert response.is_success, response.text
            assert response.json()['starter']['blocked_engine']
            assert client.post('/api/setup/starter/engine', json={}).status_code == 409
            assert not marker.exists()
            if alias:
                checked = client.post('/api/setup/engine', json={'candidate_id': 'configured'})
                assert checked.json()['engine']['state'] == 'available'
                assert checked.json()['starter']['blocked_engine']
                assert marker.read_text().splitlines() == ['--version', '--help']
    assert settings.config_path.read_text() == config
    assert os.access(binary, os.X_OK)


@pytest.mark.parametrize('hidden', [False, True], ids=['visible-model', 'hidden-model'])
@pytest.mark.parametrize('handoff', ['listener-before-connect', 'listener-during-connect', 'invocation-after-prompt'])
def test_starter_test_rechecks_the_exact_owned_run_after_restart(local_starter, monkeypatch, handoff, hidden):
    from lmdash import endpoints, runs, setup_dashboard, starter_assets as starter
    from lmdash.settings import Settings
    from lmdash.supervisor import Supervisor

    settings, assets, _ = local_starter
    shutil.copyfile('/usr/bin/python3.12', assets.engine_path)
    assets.engine_path.chmod(0o700)
    monkeypatch.setattr(starter, '_ENGINE_MEMBERS', {assets.engine_path.name: (
        assets.engine_path.stat().st_size, sha256(assets.engine_path.read_bytes()).hexdigest())})
    with listener() as (_, configured_default):
        port = spare_port()
    settings.initialize()
    settings.config_path.write_text(f'version = 1\ninference_port = {configured_default}\n')
    settings = Settings.load()
    script = r'''
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json, sys
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers['content-length'])))
        Path(sys.argv[2]).write_text(json.dumps([self.path, data]))
        if sys.argv[3] == 'hold':
            print('prompt received', flush=True)
            sys.stdin.buffer.read(1)
        body = b'{"choices":[{"message":{"content":"  Hello!  "}}]}'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
server = HTTPServer(('127.0.0.1', int(sys.argv[1])), Handler)
print('ready', flush=True)
server.serve_forever()
'''
    calls = settings.data / 'starter-requests'
    reply_mode = 'hold' if handoff == 'invocation-after-prompt' else 'reply'
    argv = [str(assets.engine_path), '-c', script, str(port), str(calls), reply_mode]
    monkeypatch.setattr(setup_dashboard, 'pinned_cpu_starter_argv',
                        lambda binary, model, *, port: [str(binary), '-c', script, str(port), str(calls), reply_mode])
    monkeypatch.setattr(runs, 'socket_activation_excluded', lambda p: p == port)
    first = backend_for(settings, default_port=configured_default)
    model = first.library.add(str(assets.model_path))
    if hidden:
        assert first.library.remove([model['id']])
    run_id, owner, invocation = 'a' * 32, 'b' * 32, 'c' * 32
    record = {'id': run_id, 'owner': owner, 'argv': argv, 'name': assets.model_path.stem, 'port': port,
              'engine': 'llama.cpp', 'identity': assets.model_path.stem,
              'configuration': {'starter': True, 'model_id': model['id'], 'options': {},
                                'engine': 'llama.cpp', 'starter_port': port}}
    first.runs._write(record)
    path = '/api/setup/starter/test'
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={'PATH': '/usr/bin:/bin'}) as worker:
        try:
            assert worker.stdout is not None and select([worker.stdout], [], [], 4)[0]
            assert worker.stdout.readline().strip() == b'ready'
            props = {'LoadState': 'loaded', 'ActiveState': 'active', 'MainPID': str(worker.pid),
                     'Transient': 'yes', 'Description': 'LMDash ' + owner, 'Job': '', 'InvocationID': invocation}
            monkeypatch.setattr(runs, '_show', lambda unit: props.copy())
            restored = Settings.load()
            backend = backend_for(restored, default_port=configured_default)
            backend.runs.supervisor = Supervisor()
            with client_for(backend, restored) as client:
                selected = {'expected_run_id': run_id, 'expected_invocation_id': invocation}
                rejected = [
                    ({'expected_run_id': run_id}, 422),
                    ({**selected, 'expected_invocation_id': invocation.upper()}, 422),
                    ({**selected, 'expected_invocation_id': '0' * 32}, 409),
                    ({**selected, 'expected_invocation_id': 'e' * 32}, 409),
                    ({**selected, 'expected_run_id': 'd' * 32}, 409),
                    ({**selected, 'prompt': 'arbitrary'}, 422),
                ]
                outcomes = [(client.post(path, json=body).status_code, calls.exists()) for body, _ in rejected]
                assert outcomes == [(status, False) for _, status in rejected]
                # A malformed persisted model ID must not be used for a retained-row lookup.
                backend.runs._write({**record, 'configuration': {**record['configuration'], 'model_id': {}}})
                assert client.post(path, json=selected).status_code == 409
                assert not calls.exists()
                backend.runs._write(record)
                backend.runs._write({**record, 'configuration': {**record['configuration'], 'starter_port': configured_default}})
                mismatch = client.post(path, json=selected)
                assert mismatch.status_code == 409 and 'port' in mismatch.text
                assert not calls.exists()
                backend.runs._write(record)
                if handoff == 'invocation-after-prompt':
                    assert worker.stdin is not None
                    with ThreadPoolExecutor(max_workers=1) as requests:
                        response = requests.submit(client.post, path, json=selected)
                        try:
                            assert select([worker.stdout], [], [], 4)[0]
                            assert worker.stdout.readline().strip() == b'prompt received'
                            # The real worker has read the prompt and is holding its reply.
                            # Change nothing except the verified manager invocation.
                            props['InvocationID'] = 'e' * 32
                        finally:
                            worker.stdin.close()
                        result = response.result(timeout=5)
                    assert result.status_code == 409, result.text
                    assert result.json() == {'detail': 'The starter restarted or stopped during the test. Test the current run again.'}
                    assert worker.poll() is None
                else:
                    result = client.post(path, json=selected)
                    assert result.is_success, result.text
                    assert result.json() == {'response': 'Hello!'}
                target, message = json.loads(calls.read_bytes())
                assert target == '/v1/chat/completions'
                assert message == {'model': assets.model_path.stem, 'messages': [
                    {'role': 'user', 'content': 'Say hello in one word.'}], 'max_tokens': 16, 'temperature': 0, 'stream': False}
                assert backend.runs._read() == record
                assert [item['id'] for item in backend.library.models()] == ([] if hidden else [model['id']])
                if handoff == 'invocation-after-prompt':
                    return
                # Same port, same persisted claim and manager response, different real socket.
                with socket.socket() as foreign:
                    def replace_listener():
                        worker.terminate()
                        worker.wait(4)
                        foreign.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        foreign.bind(('127.0.0.1', port))
                        foreign.listen()

                    if handoff == 'listener-during-connect':
                        class ConnectAfterHandoff(socket.socket):
                            def connect(self, address):
                                replace_listener()
                                return super().connect(address)

                        from types import SimpleNamespace
                        monkeypatch.setattr(endpoints, 'socket', SimpleNamespace(
                            socket=ConnectAfterHandoff, AF_INET=socket.AF_INET, SOCK_STREAM=socket.SOCK_STREAM))
                    else:
                        replace_listener()
                    foreign.settimeout(0.5)
                    result = client.post(path, json=selected)
                    assert result.status_code == 409
                    if handoff == 'listener-during-connect':
                        peer, _ = foreign.accept()
                        with peer:
                            peer.settimeout(0.5)
                            assert peer.recv(4096) == b''  # TCP opened, but no Test bytes reached it.
                    else:
                        assert not select([foreign], [], [], 0)[0]
        finally:
            if worker.poll() is None:
                worker.terminate()
