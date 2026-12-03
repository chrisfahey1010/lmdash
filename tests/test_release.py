"""Candidate bundle tests: exercise the archive, not a developer environment."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tomllib
from urllib.request import Request

import pytest

from test_library import gguf
from test_onboarding import (LOCAL, exercise_engine_guide, listener, local_json, local_read,
                             read_local_guide_commands, run_setup_example, running_dashboard, spare_port, write_profile)


ROOT = Path(__file__).resolve().parents[1]
TAG = 'v0.1.0-rc.1'
STEM = f'lmdash-{TAG}-linux-x86_64'


def run(*args, cwd=ROOT, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=60)


@pytest.fixture
def candidate_source(tmp_path):
    if not (ROOT / 'web/dist/index.html').is_file():
        pytest.skip('Build candidate assets first: npm --prefix web run build')
    source = tmp_path / 'source'
    source.mkdir()
    for name in ('lmdash', 'packaging', 'examples', 'web/dist', 'web/public'):
        shutil.copytree(ROOT / name, source / name, symlinks=True, ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('pyproject.toml', 'uv.lock', 'README.md', 'SETUP.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copyfile(ROOT / name, source / name)
    (source / 'install.py').write_text('# Stand-in for the builder unit test only\n')
    return source


def build_export(source, output):
    revision = run('git', 'rev-parse', 'HEAD').stdout.strip()
    return run(sys.executable, source / 'packaging/build_release.py', '--tag', TAG,
               '--output-dir', output, '--revision', revision, cwd=source)


def test_dashboard_notice_inventory_matches_the_lock():
    lock = json.loads((ROOT / 'web/package-lock.json').read_text())['packages']
    runtime = {path.removeprefix('node_modules/'): info['version']
               for path, info in lock.items() if path and not info.get('dev')}
    # Vite is a development dependency but emits the modulepreload polyfill and
    # CommonJS helpers into the published dashboard JS.
    runtime['vite'] = lock['node_modules/vite']['version']
    lines = (ROOT / 'THIRD_PARTY_NOTICES.md').read_text().splitlines()
    recorded = dict(line.removeprefix('| npm:').removesuffix(' |').split(' | ')
                    for line in lines if line.startswith('| npm:'))
    assert recorded == runtime


def test_bundle_is_reproducible_and_excludes_unlisted_files(candidate_source):
    source = candidate_source
    (source / 'tests').mkdir()
    (source / 'web/src').mkdir()
    for name in ('.env', 'private.db', 'lmdash/private.py', 'lmdash/sentinel.gguf',
                 'lmdash/stray.pyc', 'web/src/private.ts', 'tests/personal.py', 'packaging/private.py'):
        (source / name).write_text('PRIVATE LEAK SENTINEL')
    (source / 'lmdash/_legacy_higgs.py').write_text('PRIVATE LEAK SENTINEL')
    revision = run('git', 'rev-parse', 'HEAD').stdout.strip()
    for output in (source / 'out-a', source / 'out-b'):
        result = build_export(source, output)
        assert result.returncode == 0, result.stderr
    a, b = [(source / d / (STEM + '.tar.gz')) for d in ('out-a', 'out-b')]
    assert a.read_bytes() == b.read_bytes()
    digest = hashlib.sha256(a.read_bytes()).hexdigest()
    assert a.with_suffix('.gz.sha256').read_text() == f'{digest}  {a.name}\n'
    with tarfile.open(a) as archive:
        payload = {}
        for member in archive:
            assert member.isfile() and member.name.startswith(f'{STEM}/')
            name = member.name.removeprefix(f'{STEM}/')
            stream = archive.extractfile(member)
            assert stream is not None and name not in payload
            with stream:
                payload[name] = stream.read()
        names = set(payload)
        assert {'install.py', 'release.json', 'uv.lock', 'packaging/install_user.py',
                'web/dist/index.html', 'lmdash/__main__.py', 'README.md', 'SETUP.md',
                'examples/config.example.toml', 'LICENSE', 'THIRD_PARTY_NOTICES.md'} <= names
        assert not any('private' in p or 'sentinel' in p or 'stray' in p or '.env' in p or 'tests/' in p
                       for p in names)
        assert all(b'PRIVATE LEAK SENTINEL' not in content for content in payload.values())
        metadata = json.loads(payload.pop('release.json'))
        assert metadata['tag'] == TAG and metadata['source_revision'] == revision
        assert 'lmdash/_legacy_higgs.py' not in names
        assert metadata['files'] == {
            name: hashlib.sha256(content).hexdigest() for name, content in payload.items()
        }


def test_bundle_refuses_unapproved_asset(candidate_source):
    (candidate_source / 'web/dist/assets/private.log').write_text('PRIVATE LEAK SENTINEL')
    output = candidate_source / 'out'
    result = build_export(candidate_source, output)
    assert result.returncode == 1 and 'Unapproved entries' in result.stderr
    assert not output.exists()


def test_bundle_refuses_a_symlink_even_at_an_allowed_path(candidate_source):
    icon = candidate_source / 'web/dist/mark.svg'
    icon.unlink()
    icon.symlink_to('../public/mark.svg')
    output = candidate_source / 'out'
    result = build_export(candidate_source, output)
    assert result.returncode == 1 and 'Not a standalone regular file' in result.stderr
    assert not output.exists()


@pytest.mark.skipif('LMDASH_RELEASE_ARCHIVE' not in os.environ, reason='Pass a built candidate archive')
def test_install_open_doctor_and_uninstall_candidate(tmp_path):
    archive = Path(os.environ['LMDASH_RELEASE_ARCHIVE']).resolve(strict=True)
    assert archive.with_suffix('.gz.sha256').read_text() == (
        f'{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n')
    extraction = tmp_path / 'extraction'
    with tarfile.open(archive) as tar:
        tar.extractall(extraction, filter='data')
    [payload] = extraction.iterdir()
    dist = payload / 'web/dist'
    web_bytes = {p.relative_to(dist).as_posix(): p.read_bytes() for p in dist.rglob('*') if p.is_file()}
    assert 'index.html' in web_bytes

    home, bins, cwd = (tmp_path / name for name in ('home', 'tools', 'empty working directory'))
    for path in (home, bins, cwd):
        path.mkdir(mode=0o700)
    uv = shutil.which('uv')
    assert uv, 'uv must be available to prepare the locked application environment'
    (bins / 'uv').symlink_to(uv)
    if curl := shutil.which('curl'):
        (bins / 'curl').symlink_to(curl)  # Don't hide an accidental inference-port probe.
    env = {
        'HOME': str(home), 'PATH': str(bins), 'LC_ALL': 'C.UTF-8',
        **{f'XDG_{name}_HOME': str(tmp_path / name.lower()) for name in ('CONFIG', 'DATA', 'STATE', 'CACHE')},
        'XDG_RUNTIME_DIR': str(tmp_path / 'missing-runtime'),
        'UV_CACHE_DIR': os.environ.get('LMDASH_RELEASE_UV_CACHE_DIR', str(tmp_path / 'uv-cache')),
        'UV_NO_PYTHON_DOWNLOADS': '1', 'UV_LINK_MODE': 'copy',
    }
    if os.environ.get('LMDASH_RELEASE_OFFLINE') == '1':
        env['UV_OFFLINE'] = '1'

    def installer(action):
        result = run('/usr/bin/python3', payload / 'install.py', action, cwd=cwd, env=env)
        assert result.returncode == 0, result.stderr or result.stdout

    installer('install')
    app = Path(env['XDG_DATA_HOME']) / 'lmdash-app'
    cli = home / '.local/bin/lmdash'
    catalog = Path(env['XDG_DATA_HOME']) / 'lmdash/library.sqlite3'
    assert cli.is_file() and app.is_dir() and not catalog.exists()
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        assert (app / name).read_bytes() == (ROOT / name).read_bytes()
    assert not Path(env['XDG_CONFIG_HOME']).exists() and not Path(env['XDG_STATE_HOME']).exists()
    site = app / '.venv/lib/python3.12/site-packages'
    assert list(site.glob('fastapi-*.dist-info'))
    assert not list(site.glob('pytest-*.dist-info')) and not list(site.glob('httpx2-*.dist-info'))

    moved = extraction.with_name('extraction moved away')
    extraction.rename(moved)
    with listener() as (foreign, inference_port):
        config = write_profile(env, spare_port(), inference_port)
        with running_dashboard(tmp_path, env, command=[cli, 'serve'], cwd=cwd) as url:
            printed = run(cli, 'url', cwd=cwd, env=env)
            assert printed.returncode == 0 and printed.stdout.strip() == url
            setup = local_json(f'{url}/api/setup/status')
            assert setup['legacy'] is False and setup.get('install_kind') == 'bundle'
            assert local_json(f'{url}/api/status')['services'] == []
            for name, content in web_bytes.items():
                assert (app / 'web/dist' / name).read_bytes() == content
                route = '/' if name == 'index.html' else f'/{name}'
                assert local_read(url + route)[0] == content
            report = run(cli, 'doctor', '--json', cwd=cwd, env=env)
            assert report.returncode == 0, report.stderr or report.stdout
            doctor = json.loads(report.stdout)
            assert doctor['schema_version'] == 1 and doctor['command'] == 'doctor'
            commands = read_local_guide_commands(url, '--model-folder-commands')
            folder = commands.pop('folder')
            exercise_engine_guide(commands, tmp_path, env, cwd, config, url, '~/.local/bin/lmdash')

            assert folder == {
                'plan': "~/.local/bin/lmdash setup plan --json --details --model-root '/absolute/path/to/model folder'",
                'apply': "~/.local/bin/lmdash setup apply 'PLAN_ID'",
            }
            model = gguf(tmp_path / 'chosen model folder' / 'Only this model.gguf')
            gguf(tmp_path / 'unselected folder' / 'Decoy.gguf')
            before = config.read_bytes(), catalog.read_bytes()
            plan = json.loads(run_setup_example(folder['plan'], "'/absolute/path/to/model folder'", model.parent, env, cwd))
            assert (config.read_bytes(), catalog.read_bytes()) == before
            run_setup_example(folder['apply'], "'PLAN_ID'", plan['plan_id'], env, cwd)
            assert tomllib.loads(config.read_text()) == {**tomllib.loads(before[0].decode()), 'model_root': str(model.parent)}
            assert catalog.read_bytes() == before[1]
            library = local_json(f'{url}/api/library')
            assert library['root'] is None and library['models'] == []

        with running_dashboard(tmp_path, env, command=[cli, 'serve'], cwd=cwd) as url:
            library = local_json(f'{url}/api/library')
            assert library['root'] == str(model.parent) and library['models'] == []
            assert local_json(f'{url}/api/setup/status')['engine']['reason'] == 'engine_registered_unchecked'
            request = Request(f'{url}/api/library/scan', data=b'{}',
                              headers={'Content-Type': 'application/json', 'X-LMDash-Request': '1'})
            with LOCAL.open(request, timeout=5) as response:
                assert response.status == 200
            assert [entry['path'] for entry in local_json(f'{url}/api/library')['models']] == [str(model)]
        foreign.setblocking(False)
        with pytest.raises(BlockingIOError):
            foreign.accept()
    moved.rename(extraction)

    previous = (config.read_bytes(), catalog.read_bytes())
    installer('install')
    assert cli.is_file()
    installer('uninstall')
    assert not cli.exists() and not app.exists()
    assert (config.read_bytes(), catalog.read_bytes()) == previous
    print('Verified the candidate archive, locked app-only install, served assets, CLI doctor and uninstall readback.')
