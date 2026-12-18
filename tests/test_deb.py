"""Audit a real dpkg archive without installing or registering it."""

import base64
from configparser import ConfigParser
import csv
from email import message_from_bytes
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib

import pytest

from release_fixtures import PROJECT_VERSION, candidate_source, commit, git, output_hashes, synthetic_stage
from test_onboarding import listener, local_json, local_read, running_dashboard, spare_port, write_profile
from test_web_build import cli, fresh_web


ROOT = Path(__file__).resolve().parents[1]
TAG = f'v{PROJECT_VERSION}-rc.1'
DEB_VERSION = f'{PROJECT_VERSION}~rc.1'
RUNTIME = set('annotated-doc annotated-types anyio click fastapi h11 idna opentelemetry-api '
              'pydantic pydantic-core starlette typing-extensions typing-inspection uvicorn'.split())


def run(*args, **kwargs):
    return subprocess.run(args, capture_output=True, check=True, timeout=90, **kwargs).stdout


def vendor_fixture(_uv, scratch, _requirements, out):
    # Replace only the PyPI fetch/install boundary in offline tests. Model uv's installed-wheel
    # shape using the real lock's versions, generated scripts, hashed RECORDs, and license files.
    lock = tomllib.loads((scratch / 'inputs/uv.lock').read_text())
    for dist in lock['package']:
        name, version = dist['name'], dist['version']
        if name not in RUNTIME:
            continue
        module = {'opentelemetry-api': 'opentelemetry'}.get(name, name.replace('-', '_'))
        info = f'{name.replace("-", "_")}-{version}.dist-info'
        installed = {
            f'{module}/__init__.py': b'# fixture runtime\n',
            f'{info}/METADATA': f'Name: {name}\nVersion: {version}\n'.encode(),
            f'{info}/WHEEL': b'Wheel-Version: 1.0\nTag: py3-none-any\n',
            f'{info}/licenses/LICENSE': b'Fixture license\n',
        }
        if name == 'uvicorn':
            installed['bin/uvicorn'] = f'#!{scratch}/build-machine/python\n'.encode()
        if name == 'fastapi':
            installed['fastapi/.agents/skills/fastapi/SKILL.md'] = b'fixture nonruntime wheel data\n'
        record = io.StringIO(newline='')
        writer = csv.writer(record)
        for path, content in installed.items():
            target = out / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            hash64 = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b'=').decode()
            writer.writerow([path, 'sha256=' + hash64, len(content)])
        writer.writerow([f'{info}/RECORD', '', ''])
        (out / info / 'RECORD').write_text(record.getvalue())
    (out / '.lock').touch()


@pytest.fixture
def builder(tmp_path, monkeypatch):
    assert (ROOT / 'packaging/build_deb.py').is_file(), '.deb builder does not exist'
    for command in ('uv', 'dpkg-deb'):
        if not shutil.which(command):
            pytest.skip(f'Requires {command} to build this fixture')
    if not Path('/usr/bin/python3.12').is_file() or not Path('/etc/os-release').is_file():
        pytest.skip('Requires Ubuntu 24.04 amd64 with system Python')
    os_release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines()
                      if '=' in line and not line.startswith('#'))
    if (os_release.get('ID', '').strip('"'), os_release.get('VERSION_ID', '').strip('"'),
            os.uname().machine) != ('ubuntu', '24.04', 'x86_64'):
        pytest.skip('Requires Ubuntu 24.04 amd64')
    monkeypatch.syspath_prepend(str(ROOT / 'packaging'))
    import build_deb

    source = candidate_source(tmp_path / 'source checkout')
    stage = synthetic_stage(source, tmp_path / 'web stage')
    monkeypatch.setattr(build_deb, 'ROOT', source)
    if os.environ.get('LMDASH_DEB_REAL_WHEELS') != '1':
        monkeypatch.setattr(build_deb, 'install_wheels', vendor_fixture)
    return build_deb, source, stage


def archive_members(deb, option):
    with tarfile.open(fileobj=io.BytesIO(run('dpkg-deb', option, deb))) as tar:
        members = {}
        for entry in tar:
            assert entry.isfile() or entry.isdir(), entry.name
            assert entry.uid == entry.gid == entry.mtime == 0, entry.name
            name = entry.name.removeprefix('./')
            mode = 0o755 if entry.isdir() or name == 'usr/bin/lmdash' else 0o644
            assert entry.mode == mode, entry.name
            if entry.isfile():
                assert name not in members
                stream = tar.extractfile(entry)
                assert stream is not None
                members[name] = stream.read()
        return members


def test_both_formats_embed_the_same_fresh_frontend(builder, fresh_web, tmp_path, monkeypatch):
    builder, _, _ = builder
    source, stage = fresh_web
    output = tmp_path / 'shared output'
    result = cli(source, 'build_release.py', '--tag', TAG, '--output-dir', output, '--web-build', stage)
    assert result.returncode == 0, result.stderr
    monkeypatch.setattr(builder, 'ROOT', source)
    deb = builder.build(TAG, output, stage)
    prefix = 'usr/lib/lmdash/'
    deb_files = archive_members(deb, '--fsys-tarfile')
    deb_meta = json.loads(deb_files[prefix + 'desktop-build.json'])
    with tarfile.open(output / f'lmdash-{TAG}-linux-x86_64.tar.gz') as archive:
        bundle_files = {}
        for member in archive:
            stream = archive.extractfile(member)
            assert stream is not None
            bundle_files[member.name.split('/', 1)[1]] = stream.read()
    bundle_meta = json.loads(bundle_files['release.json'])
    stamp = json.loads((stage / 'provenance.json').read_text())
    assert bundle_meta['source_revision'] == deb_meta['source_revision'] == stamp['source_revision']
    assert {n: h for n, h in bundle_meta['files'].items() if n.startswith('web/dist/')} == stamp['outputs']
    assert {n.removeprefix(prefix): h for n, h in deb_meta['files'].items()
            if n.startswith(prefix + 'web/dist/')} == stamp['outputs'] == output_hashes(stage / 'dist')
    for name in stamp['outputs']:
        assert deb_files[prefix + name] == bundle_files[name] == (stage / name.removeprefix('web/')).read_bytes()


@pytest.mark.skipif('LMDASH_RELEASE_DEB' not in os.environ, reason='Pass a built Noble candidate package')
def test_exact_deb_loads_its_vendored_runtime_and_serves_shipped_ui(tmp_path):
    deb = Path(os.environ['LMDASH_RELEASE_DEB']).resolve(strict=True)
    assert deb.with_suffix('.deb.sha256').read_text() == (
        f'{hashlib.sha256(deb.read_bytes()).hexdigest()}  {deb.name}\n')
    assert set(archive_members(deb, '--ctrl-tarfile')) == {'control'}
    files = archive_members(deb, '--fsys-tarfile')
    prefix = 'usr/lib/lmdash/'
    manifest = files.pop(prefix + 'desktop-build.json')
    assert Path(str(deb) + '.manifest.json').read_bytes() == manifest
    meta = json.loads(manifest)
    assert deb.name == f'lmdash-{meta["tag"]}-ubuntu24.04-amd64.deb'
    assert meta['source_revision'] == run('git', 'rev-parse', 'HEAD', cwd=ROOT, text=True).strip()
    assert meta['platform'] == 'ubuntu24.04-amd64' and meta['python'] == '3.12'
    assert meta['files'] == {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    assert meta['lock_sha256'] == hashlib.sha256((ROOT / 'uv.lock').read_bytes()).hexdigest()
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        assert files[prefix + name] == (ROOT / name).read_bytes()

    # Check the actual vendored wheels, not just fixture metadata or the venv.
    rows = re.findall(r'^\| ([a-z0-9-]+) \| ([0-9][^ |]*) \| ([^ |]+) \| `([^`]+)` \|$',
                      files[prefix + 'THIRD_PARTY_NOTICES.md'].decode(), re.M)
    assert set(meta['runtime']) == RUNTIME == {dist for dist, *_ in rows}
    assert len(rows) == len(RUNTIME)
    for dist, version, spdx, license_file in rows:
        info = f'{prefix}vendor/{dist.replace("-", "_")}-{version}.dist-info/'
        headers = message_from_bytes(files[info + 'METADATA'])
        assert headers['Version'] == version == meta['runtime'][dist]
        # The h11 wheel still declares MIT in the older License header.
        assert (headers['License-Expression'] or headers['License']) == spdx, dist
        assert headers.get_all('License-File') == [Path(license_file).name], dist
        assert files[info + license_file].strip(), dist

    extraction = tmp_path / 'extracted'
    run('dpkg-deb', '--extract', deb, extraction)
    run('desktop-file-validate', extraction / 'usr/share/applications/org.lmdash.LMDash.desktop')
    app = extraction / prefix
    dist = app / 'web/dist'
    cwd = tmp_path / 'unrelated'
    cwd.mkdir()
    poison = tmp_path / 'poison'
    poison.mkdir()
    (poison / 'uvicorn.py').write_text('raise RuntimeError("PYTHONPATH reached package")')
    env = {**os.environ, 'HOME': str(tmp_path / 'home'), 'PYTHONPATH': str(poison),
           'XDG_RUNTIME_DIR': str(tmp_path / 'no-user-manager'),
           **{f'XDG_{name}_HOME': str(tmp_path / name.lower()) for name in ('CONFIG', 'DATA', 'STATE', 'CACHE')}}

    python = ('/usr/bin/python3.12', '-I', '-B', '-S')
    native = run(*python, '-c', 'import sys; sys.path.insert(0, sys.argv[1]); '
                 'from pydantic_core import _pydantic_core; print(_pydantic_core.__file__)',
                 app / 'vendor', env=env, cwd=cwd, text=True).strip()
    assert Path(native).parent == app / 'vendor/pydantic_core'
    # This extracts instead of installing; the guest exercises the actual unit and menu.
    with listener() as (foreign, inference_port):
        write_profile(env, spare_port(), inference_port)
        with running_dashboard(tmp_path, env, command=[*python, app / 'bootstrap.py', 'serve'], cwd=cwd) as url:
            assert local_json(f'{url}/api/health') == {'app': 'lmdash', 'status': 'ok'}
            assert local_json(f'{url}/api/library')['models'] == []
            for name, content in files.items():
                if name.startswith(prefix + 'web/dist/'):
                    asset = name.removeprefix(prefix + 'web/dist/')
                    assert (dist / asset).read_bytes() == content
                    assert local_read(url + ('/' if asset == 'index.html' else f'/{asset}'))[0] == content
        foreign.setblocking(False)
        with pytest.raises(BlockingIOError):
            foreign.accept()


def test_deb_contains_only_release_files_and_locked_runtime(builder, tmp_path, monkeypatch):
    builder, source, stage = builder
    # Excluded source/profile artifacts, also planted at known workstation-specific locations.
    for name in ('.env', 'private.db', 'lmdash/private.py', 'lmdash/sentinel.gguf',
                 'packaging/private.py', 'packaging/deb/postinst'):
        (source / name).write_text('PRIVATE LEAK SENTINEL')
    for key in ('PIP_INDEX_URL', 'UV_INDEX', 'UV_DEFAULT_INDEX', 'UV_EXTRA_INDEX_URL',
                'UV_CONFIG_FILE', 'UV_CONSTRAINT', 'PYTHONPATH', 'CONDA_PREFIX'):
        monkeypatch.setenv(key, str(tmp_path / 'bogus-index-config'))
    deb = builder.build(TAG, tmp_path / 'out', stage)
    assert deb.name == f'lmdash-{TAG}-ubuntu24.04-amd64.deb'
    assert run('dpkg-deb', '--field', deb, 'Version', text=True).strip() == DEB_VERSION
    assert run('dpkg-deb', '--field', deb, 'Architecture', text=True).strip() == 'amd64'
    assert run('dpkg-deb', '--field', deb, 'Package', text=True).strip() == 'lmdash'
    assert set(archive_members(deb, '--ctrl-tarfile')) == {'control'}

    files = archive_members(deb, '--fsys-tarfile')
    meta = json.loads(files.pop('usr/lib/lmdash/desktop-build.json'))
    assert meta['schema_version'] == 1 and meta['tag'] == TAG and meta['source_revision'] == git(source, 'rev-parse', 'HEAD')
    assert meta['platform'] == 'ubuntu24.04-amd64'
    build_id = meta.pop('build_id')
    assert build_id == hashlib.sha256((json.dumps(meta, sort_keys=True, indent=2) + '\n').encode()).hexdigest()
    assert set(meta['runtime']) == RUNTIME
    assert meta['lock_sha256'] == hashlib.sha256((source / 'uv.lock').read_bytes()).hexdigest()
    assert meta['files'] == {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    assert re.fullmatch(r'LMDash packaged dashboard \([0-9a-f]{64}\)', meta['unit_description'])
    assert f"Description={meta['unit_description']}".encode() in files[builder.UNIT].splitlines()
    assert deb.with_suffix('.deb.sha256').read_text() == (
        f'{hashlib.sha256(deb.read_bytes()).hexdigest()}  {deb.name}\n')

    release = set('README.md SETUP.md LICENSE THIRD_PARTY_NOTICES.md examples/config.example.toml pyproject.toml uv.lock'.split())
    release |= set(run('git', 'ls-files', 'lmdash', cwd=ROOT, text=True).splitlines()) - {
        'lmdash/_legacy_higgs.py', 'lmdash/windows_profile.py', 'lmdash/windows_runtime.py',
        'lmdash/windows_process.py', 'lmdash/windows_starter_assets.py', 'lmdash/windows_tray.py',
        'lmdash/windows_vulkan.py', 'lmdash/windows_workspace_assets.py',
        'lmdash/windows_maya.py', 'lmdash/windows_strata.py',
        'lmdash/windows_observation.py', 'lmdash/windows_telemetry.py', 'lmdash/windows_services.py',
    }
    release |= {'bootstrap.py', 'web/dist/index.html', 'web/dist/mark.svg',
                'web/dist/assets/index-abcDEF01.js', 'web/dist/assets/index-abcDEF02.css'}
    assert {name for name in files if not name.startswith('usr/lib/lmdash/vendor/')} == {
        'usr/bin/lmdash', 'usr/lib/systemd/user/lmdash-desktop.service',
        'usr/share/applications/org.lmdash.LMDash.desktop',
        'usr/share/icons/hicolor/scalable/apps/org.lmdash.LMDash.svg',
        *(f'usr/lib/lmdash/{name}' for name in release),
    }
    vendor = {name.removeprefix('usr/lib/lmdash/vendor/'): data for name, data in files.items()
              if name.startswith('usr/lib/lmdash/vendor/')}
    assert {name.split('-')[0].replace('_', '-') for name in vendor
            if '.dist-info/licenses/' in name} == RUNTIME
    assert not any(name.startswith(('bin/', '.lock')) or '/.agents/' in name for name in vendor)
    assert not any(b'PRIVATE LEAK SENTINEL' in data or b'bin/uvicorn,' in data for data in files.values())


def test_deb_builds_are_reproducible_and_identity_tracks_inputs(builder, tmp_path, monkeypatch):
    builder, source, stage = builder
    a = builder.build(TAG, tmp_path / 'one', stage)
    monkeypatch.setenv('SOURCE_DATE_EPOCH', '1234567')
    monkeypatch.setenv('DPKG_DEB_COMPRESSOR_TYPE', 'gzip')
    for path in (source / 'lmdash/__init__.py', stage / 'dist/index.html'):
        path.chmod(0o600)
        os.utime(path, (1234567, 1234567))
    previous = os.umask(0o077)
    try:
        b = builder.build(TAG, tmp_path / 'two longer', stage)
    finally:
        os.umask(previous)
    assert a.read_bytes() == b.read_bytes()
    assert a.with_suffix('.deb.sha256').read_bytes() == b.with_suffix('.deb.sha256').read_bytes()

    def identity(deb):
        files = archive_members(deb, '--fsys-tarfile')
        return json.loads(files['usr/lib/lmdash/desktop-build.json'])

    changed_tag = builder.build(f'v{PROJECT_VERSION}', tmp_path / 'three', stage)
    run('dpkg', '--compare-versions', DEB_VERSION, 'lt', PROJECT_VERSION)
    with (source / 'lmdash/__init__.py').open('ab') as app:
        app.write(b'\n# Changed input\n')
    commit(source)
    rebuilt_stage = synthetic_stage(source, tmp_path / 'new stage')
    changed_source = builder.build(TAG, tmp_path / 'four', rebuilt_stage)
    for field in ('build_id', 'unit_description'):
        assert len({identity(deb)[field] for deb in (a, changed_tag, changed_source)}) == 3


@pytest.mark.parametrize('defect, error', [
    ('stray-asset', 'Unapproved entries'),
    ('asset-symlink', 'Not a standalone regular file'),
    ('unit-symlink', 'Not a standalone regular file'),
    ('foreign-index', 'Unapproved registry'),
    ('unrecorded-vendor', 'Unexpected file not listed'),
    ('wheel-symlink', 'Unexpected file type in wheel payload'),
    ('changed-wheel-bytes', 'Wheel RECORD digest or length differs'),
])
def test_deb_rejects_unsafe_inputs(builder, tmp_path, monkeypatch, defect, error):
    builder, source, stage = builder
    if defect == 'stray-asset':
        (stage / 'dist/assets/sentinel.txt').touch()
    elif defect == 'asset-symlink':
        (stage / 'dist/mark.svg').unlink()
        (stage / 'dist/mark.svg').symlink_to(source / 'web/public/mark.svg')
    elif defect == 'unit-symlink':
        unit = source / 'packaging/deb/lmdash-desktop.service'
        unit.rename(unit.with_suffix('.saved'))
        unit.symlink_to(unit.with_suffix('.saved').name)
    elif defect == 'foreign-index':
        lock = source / 'uv.lock'
        lock.write_text(lock.read_text().replace('https://pypi.org/simple', 'https://example.invalid/simple', 1))
        commit(source)
        stage = synthetic_stage(source, tmp_path / 'foreign lock stage')
    else:
        def corrupt_vendor(uv, scratch, requirements, target):
            vendor_fixture(uv, scratch, requirements, target)
            if defect == 'unrecorded-vendor':
                (target / 'private.gguf').touch()
            elif defect == 'wheel-symlink':
                (target / 'link').symlink_to('fastapi')
            else:
                (target / 'fastapi/__init__.py').write_text('# tampered after install\n')

        monkeypatch.setattr(builder, 'install_wheels', corrupt_vendor)
    output = tmp_path / 'out'
    with pytest.raises(ValueError, match=error):
        builder.build(TAG, output, stage)
    assert not list(output.glob('*'))


def test_git_provenance_requires_the_source_checkout_root(builder, tmp_path, monkeypatch):
    builder, source, stage = builder
    nested = source / 'nested export'
    shutil.copytree(source, nested, ignore=shutil.ignore_patterns('.git', nested.name))
    monkeypatch.setattr(builder, 'ROOT', nested)
    with pytest.raises(ValueError, match='checkout root'):
        builder.build(TAG, tmp_path / 'out', stage)


@pytest.mark.skipif(os.environ.get('LMDASH_DEB_REAL_WHEELS') != '1', reason='Requires reviewed PyPI wheel fetch')
def test_deb_refuses_a_real_wheel_without_a_matching_hash(builder, tmp_path, monkeypatch):
    builder, _, stage = builder
    export = builder.export_requirements

    def mismatched_export(*args):
        requirements, pins = export(*args)
        altered, count = re.subn(r'(?<=--hash=sha256:)[a-f0-9]{64}', '0' * 64, requirements.read_text())
        assert count > len(RUNTIME)
        requirements.write_text(altered)
        return requirements, pins

    monkeypatch.setattr(builder, 'export_requirements', mismatched_export)
    output = tmp_path / 'out'
    with pytest.raises(subprocess.CalledProcessError) as failure:
        builder.build(TAG, output, stage)
    assert 'hash mismatch' in failure.value.stderr.lower()
    assert not list(output.glob('*'))


def test_deb_static_desktop_contract(builder, tmp_path):
    builder, _, stage = builder
    deb = builder.build(TAG, tmp_path / 'out', stage)
    extraction = tmp_path / 'extract without registering'
    run('dpkg-deb', '--extract', deb, extraction)
    desktop = extraction / 'usr/share/applications/org.lmdash.LMDash.desktop'
    if shutil.which('desktop-file-validate'):
        run('desktop-file-validate', desktop)
    entry = ConfigParser(interpolation=None)
    entry.read(desktop)
    assert entry['Desktop Entry']['Exec'] == '/usr/bin/lmdash open --desktop'
    assert entry['Desktop Entry']['Actions'] == 'Quit;'
    assert not entry['Desktop Entry'].getboolean('Terminal')
    assert entry['Desktop Action Quit']['Exec'] == '/usr/bin/lmdash quit --desktop'
    icon = entry['Desktop Entry']['Icon']
    assert icon == 'org.lmdash.LMDash'
    assert (extraction / f'usr/share/icons/hicolor/scalable/apps/{icon}.svg').read_bytes() == (
        ROOT / 'packaging/lmdash.svg').read_bytes()

    unit = ConfigParser(interpolation=None)
    unit.read(extraction / 'usr/lib/systemd/user/lmdash-desktop.service')
    assert unit.sections() == ['Unit', 'Service']  # No [Install] or enablement links.
    assert unit['Service']['WorkingDirectory'] == '/usr/lib/lmdash'
    assert unit['Service']['ExecStart'] == '/usr/bin/python3.12 -I -B -S /usr/lib/lmdash/bootstrap.py serve-systemd'
    assert {'LD_PRELOAD', 'LD_LIBRARY_PATH', 'LD_AUDIT', 'LD_TRACE_LOADED_OBJECTS', 'GLIBC_TUNABLES'} <= set(
        unit['Service']['UnsetEnvironment'].split())
    depends = run('dpkg-deb', '--field', deb, 'Depends', text=True)
    assert {item.strip().split()[0] for item in depends.split(',')} == {
        'python3.12', 'libc6', 'libgcc-s1', 'systemd', 'libgomp1', 'ca-certificates', 'zenity', 'xdg-utils',
    }


def test_deb_launchers_use_isolated_python_and_keep_the_desktop_session(builder, tmp_path):
    if not shutil.which('bwrap'):
        pytest.skip('Requires bwrap for exact absolute package paths without installing')
    sandbox = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--clearenv',
               '--tmpfs', '/', '--proc', '/proc', '--dev', '/dev', '--symlink', 'usr/lib', '/lib',
               '--symlink', 'usr/lib64', '/lib64', '--symlink', 'usr/bin', '/bin']
    for name in ('/usr/lib/x86_64-linux-gnu', '/usr/lib64', '/usr/lib/python3.12',
                 '/usr/bin/python3.12', '/usr/bin/env', '/usr/bin/true'):
        sandbox.extend(['--ro-bind', name, name])
    try:
        run(*sandbox, '/usr/bin/true')
    except subprocess.CalledProcessError as exc:
        pytest.skip(f'bwrap namespace unavailable: {exc.stderr.decode().strip()}')

    builder, _, stage = builder
    deb = builder.build(TAG, tmp_path / 'out', stage)
    extraction = tmp_path / 'extracted'
    run('dpkg-deb', '--extract', deb, extraction)
    launcher = extraction / 'usr/bin/lmdash'
    assert launcher.read_bytes().splitlines()[0] == b'#!/usr/bin/python3.12 -IBS'
    app = extraction / 'usr/lib/lmdash'
    # Record what reached the app boundary; deliberately do not Open, serve or quit anything.
    (app / 'lmdash/__main__.py').write_text('''import json, os, subprocess, sys

def main():
    report = dict(argv=sys.argv[1:], orig_argv=sys.orig_argv, path=sys.path, cwd=os.getcwd(),
                  flags=[sys.flags.isolated, sys.flags.dont_write_bytecode, sys.flags.no_site],
                  child=dict(item.split('=', 1) for item in subprocess.check_output(
                      ['env', '-0'], text=True).split('\\0') if item))
    print(json.dumps(report))
''')
    profile = tmp_path / 'profile'
    profile.mkdir()
    for relative in ('home/.local/lib/python3.12/site-packages/sitecustomize.py', 'other/lmdash.py',
                     'other/sitecustomize.py', 'other/bootstrap.py', 'other/env', 'other/bashrc'):
        path = profile / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == '.py':
            path.write_text('raise RuntimeError("poisoned import path executed")\n')
        else:
            path.write_text('#!/bin/sh\n: > /mnt/poisoned\nexit 42\n')
            path.chmod(0o755)

    kept = {'HOME': '/mnt/home', 'DISPLAY': ':99', 'WAYLAND_DISPLAY': 'wayland-fixture',
            'XAUTHORITY': '/mnt/xauthority', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/mnt/mock-bus',
            'XDG_RUNTIME_DIR': '/mnt/runtime', 'XDG_CONFIG_HOME': '/mnt/config', 'XDG_CURRENT_DESKTOP': 'GNOME',
            'PARAKEET_PORT': '18765', 'PARAKEET_HOST': '127.0.0.1', 'PARAKEET_PID_FILE': '/mnt/old/worker.pid'}
    poisoned = {key: '/mnt/other' for key in ('PATH', 'LD_LIBRARY_PATH', 'PYTHONPATH', 'PYTHONHOME',
                                             'CONDA_PREFIX', 'VIRTUAL_ENV', 'GIO_EXTRA_MODULES')}
    poisoned.update(BASH_ENV='/mnt/other/bashrc', ENV='/mnt/other/bashrc', BROWSER='/mnt/other/env',
                    PARAKEET_PYTHON='/mnt/other/env')
    sandbox.extend(['--ro-bind', str(app), '/usr/lib/lmdash', '--ro-bind', str(launcher), '/usr/bin/lmdash',
                    '--bind', str(profile), '/mnt', '--chdir', '/mnt/other'])
    for key, value in (kept | poisoned).items():
        sandbox.extend(['--setenv', key, value])

    interpreter = ['/usr/bin/python3.12', '-I', '-B', '-S', '/usr/lib/lmdash/bootstrap.py']
    for command, args in ((['/usr/bin/lmdash'], ['open', '--desktop', 'argument with spaces', '$HOME']),
                          (interpreter, ['serve-systemd'])):
        result = json.loads(run(*sandbox, *command, *args))
        assert result['argv'] == args
        assert result['orig_argv'] == [*interpreter, *args]
        assert result['flags'] == [1, 1, 1]
        assert result['path'][:2] == ['/usr/lib/lmdash', '/usr/lib/lmdash/vendor']
        assert all(path.startswith('/usr/lib/') and 'site-packages' not in path for path in result['path'])
        assert result['cwd'] == '/mnt/other'
        assert result['child'] == kept | {'PATH': '/usr/bin:/bin'}
    assert not (profile / 'poisoned').exists()
