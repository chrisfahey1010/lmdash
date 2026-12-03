"""Build the Ubuntu Noble amd64 .deb from a reviewed tree and the existing web/dist."""

import argparse
import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
from string import Template
import subprocess
import sys
import tempfile
import tomllib

# Also allow a caller to run the builder with Python's isolated mode.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_release import ROOT, candidate_identity, read_regular, release_files


PLATFORM = 'ubuntu24.04-amd64'
PYTHON = '/usr/bin/python3.12'
PYPI = 'https://pypi.org/simple'
APP = 'usr/lib/lmdash'
LAUNCHER = 'usr/bin/lmdash'
UNIT = 'usr/lib/systemd/user/lmdash-desktop.service'
ASSETS = {
    'packaging/deb/lmdash': LAUNCHER,
    'packaging/deb/bootstrap.py': f'{APP}/bootstrap.py',
    'packaging/deb/lmdash-desktop.service': UNIT,
    'packaging/deb/org.lmdash.LMDash.desktop': 'usr/share/applications/org.lmdash.LMDash.desktop',
}
CONTROL = 'packaging/deb/control'
DEB_APP_FILES = ('lmdash/package_desktop.py',)
DEB_INPUTS = ('packaging/build_deb.py', 'packaging/build_release.py', CONTROL, *ASSETS, *DEB_APP_FILES)
TAR_ONLY = {'install.py', 'packaging/install_user.py', 'packaging/lmdash.svg'}
BUILD_ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8', 'SOURCE_DATE_EPOCH': '0'}
# Review new (or renamed) packages and top-level modules before redistributing them.
# Versions and wheel hashes are from the production-only export of uv.lock.
RUNTIME_ROOTS = {name: name.replace('-', '_') for name in (
    'annotated-doc', 'annotated-types', 'anyio', 'click', 'fastapi', 'h11', 'idna',
    'pydantic', 'pydantic-core', 'starlette', 'typing-extensions', 'typing-inspection', 'uvicorn',
)} | {'opentelemetry-api': 'opentelemetry'}
PIN = re.compile(r'([a-z0-9-]+)==([a-zA-Z0-9.+!]+)(?:\s+--hash=sha256:[0-9a-f]{64})+')


def check_platform():
    os_release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines()
                      if '=' in line and not line.startswith('#'))
    identity = tuple(os_release.get(key, '').strip('"') for key in ('ID', 'VERSION_ID', 'VERSION_CODENAME'))
    if identity != ('ubuntu', '24.04', 'noble') or os.uname().machine != 'x86_64':
        raise ValueError('Build the package on Ubuntu Noble (24.04) amd64.')
    system_python = subprocess.check_output(
        [PYTHON, '-I', '-B', '-S', '-c', 'import sys; print(sys.implementation.name, *sys.version_info[:2])'],
        env=BUILD_ENV, text=True,
    ).strip()
    arch = subprocess.check_output(['/usr/bin/dpkg', '--print-architecture'], env=BUILD_ENV, text=True).strip()
    if system_python != 'cpython 3 12' or arch != 'amd64':
        raise ValueError('The target requires system CPython 3.12 and dpkg architecture amd64.')


def in_uv(uv, scratch, *args):
    # No inherited uv/pip index, proxy, plugin, interpreter or config variables.
    # Fresh HOME/XDG cache and inputs contain only the reviewed project and lock.
    env = {**BUILD_ENV, 'HOME': str(scratch / 'home'), 'XDG_CACHE_HOME': str(scratch / 'cache'),
           'TMPDIR': str(scratch / 'tmp')}
    return subprocess.run([uv, '--no-config', '--no-progress', '--color', 'never', *args],
                          cwd=scratch / 'inputs', env=env, check=True, capture_output=True, text=True, timeout=300)


def export_requirements(uv, scratch, app_files):
    inputs = scratch / 'inputs'
    for directory in (inputs, scratch / 'home', scratch / 'tmp'):
        directory.mkdir(mode=0o700)
    lock = tomllib.loads(app_files['uv.lock'].decode())
    locked = {}
    for entry in lock['package']:
        name = entry['name']
        if name == 'lmdash' and entry['source'] == {'virtual': '.'}:
            continue
        if entry['source'] != {'registry': PYPI}:
            raise ValueError(f'Unapproved registry or source for {name} in uv.lock.')
        if name in RUNTIME_ROOTS:
            if name in locked:
                raise ValueError(f'Multiple locked versions for {name}; review the production export.')
            locked[name] = entry['version']
    for name in ('pyproject.toml', 'uv.lock'):
        (inputs / name).write_bytes(app_files[name])

    requirements = scratch / 'runtime.txt'
    in_uv(uv, scratch, 'export', '--locked', '--no-dev', '--no-emit-project', '--no-header',
          '--default-index', PYPI, '--output-file', str(requirements))
    pins = {}
    for line in requirements.read_text().replace('\\\n', '').splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        match = PIN.fullmatch(stripped)
        if not match or match[1] in pins:
            raise ValueError('Production export must contain only unique, hashed package pins.')
        pins[match[1]] = match[2]
    if pins.keys() != RUNTIME_ROOTS.keys() or pins != locked:
        raise ValueError('Production export differs from the reviewed runtime and uv.lock.')
    return requirements, pins


def install_wheels(uv, scratch, requirements, out):
    in_uv(uv, scratch, 'pip', 'install', '--target', str(out), '--python', PYTHON, '--no-python-downloads',
          '--no-deps', '--require-hashes', '--only-binary', ':all:', '--link-mode', 'copy',
          '--default-index', PYPI, '-r', str(requirements))


def record_path(name):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or '..' in path.parts or name != path.as_posix()
            or any(ord(char) < 32 or ord(char) == 127 or char == '\\' for char in name)):
        raise ValueError(f'Invalid wheel RECORD path: {name!r}.')
    return path


def vendor_files(vendor, pins):
    actual = set()
    for path in vendor.rglob('*'):
        mode = path.lstat().st_mode
        if stat.S_ISREG(mode):
            actual.add(path.relative_to(vendor).as_posix())
        elif not stat.S_ISDIR(mode):
            raise ValueError(f'Unexpected file type in wheel payload: {path.name}.')
    if '.lock' in actual:
        read_regular(vendor, '.lock')  # uv's target lock is not a wheel file.
        actual.remove('.lock')

    seen, payload = set(), {}
    for name, version in pins.items():
        module = RUNTIME_ROOTS[name]
        info = f'{name.replace("-", "_")}-{version}.dist-info'
        record = f'{info}/RECORD'
        rows = csv.reader(io.StringIO(read_regular(vendor, record).decode('utf-8'), newline=''))
        kept = []
        for entry, digest, size in rows:
            path = record_path(entry)
            if entry in seen or entry not in actual:
                raise ValueError(f'Missing or duplicate wheel RECORD entry: {entry!r}.')
            seen.add(entry)
            content = read_regular(vendor, entry)
            if entry == record and digest == size == '':
                kept.append((entry, '', ''))
                continue
            hash64 = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b'=').decode('ascii')
            if digest != 'sha256=' + hash64 or size != str(len(content)):
                raise ValueError(f'Wheel RECORD digest or length differs for {entry!r}.')
            # Generated launch scripts contain build-host paths. FastAPI also embeds
            # agent prompts, which are not Python runtime data or license notices.
            if (len(path.parts) == 2 and path.parts[0] == 'bin') or path.parts[:2] == ('fastapi', '.agents'):
                continue
            if (path.parts[0] not in {module, module + '.py', info}
                    or path.suffix in {'.pth', '.pyc', '.pyo', '.gguf', '.exe', '.whl'}
                    or '__pycache__' in path.parts):
                raise ValueError(f'Unreviewed wheel payload path: {entry!r}.')
            kept.append((entry, digest, size))
            payload[entry] = content
        if not {record, f'{info}/METADATA', f'{info}/WHEEL'}.issubset(row[0] for row in kept):
            raise ValueError(f'Incomplete wheel metadata for {name}.')
        normalized = io.StringIO(newline='')
        csv.writer(normalized, lineterminator='\n').writerows(sorted(kept))
        payload[record] = normalized.getvalue().encode('utf-8')
    if actual != seen:
        raise ValueError(f'Unexpected file not listed in locked wheel RECORDs: {sorted(actual - seen)!r}.')
    return payload


def json_bytes(data):
    return (json.dumps(data, sort_keys=True, indent=2) + '\n').encode('utf-8')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def stage_package(stage, payload, control, debian_version):
    dirs = {stage, stage / 'DEBIAN'}
    for name, content in sorted(payload.items()):
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        dirs.update(parent for parent in target.parents if parent.is_relative_to(stage))
        target.write_bytes(content)
        target.chmod(0o755 if name == LAUNCHER else 0o644)
        os.utime(target, (0, 0))
    (stage / 'DEBIAN').mkdir()
    installed_size = sum((len(data) + 1023) // 1024 for data in payload.values()) + 4 * (len(dirs) - 2)
    control_file = stage / 'DEBIAN/control'
    control_file.write_text(Template(control.decode('utf-8')).substitute(
        version=debian_version, installed_size=installed_size), encoding='utf-8')
    control_file.chmod(0o644)
    os.utime(control_file, (0, 0))
    for path in dirs:
        path.chmod(0o755)
        os.utime(path, (0, 0))


def build(tag, revision, out):
    git_env = {**BUILD_ENV, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
    version, revision = candidate_identity(ROOT, tag, revision, out, extra_inputs=DEB_INPUTS, git_env=git_env)
    prerelease = tag[len(version) + 1:].removeprefix('-')
    if '-' in prerelease:
        raise ValueError('Use dots rather than hyphens within the .deb prerelease suffix.')
    debian_version = version + ('~' + prerelease if prerelease else '')
    check_platform()
    app_files = release_files(ROOT, version)
    inputs = {name: read_regular(ROOT, name) for name in DEB_INPUTS}
    payload = {f'{APP}/{name}': content for name, content in app_files.items() if name not in TAR_ONLY}
    payload.update({f'{APP}/{name}': inputs[name] for name in DEB_APP_FILES})
    payload.update({target: inputs[source] for source, target in ASSETS.items()})
    payload['usr/share/icons/hicolor/scalable/apps/org.lmdash.LMDash.svg'] = app_files['packaging/lmdash.svg']
    uv = shutil.which('uv')
    if uv is None:
        raise ValueError('Install the build tool uv before building the .deb.')
    uv = os.path.abspath(uv)

    out.mkdir(parents=True, exist_ok=True)
    archive = out / f'lmdash-{tag}-{PLATFORM}.deb'
    with tempfile.TemporaryDirectory(prefix='.lmdash-deb-', dir=out) as temp:
        scratch = Path(temp)
        requirements, pins = export_requirements(uv, scratch, app_files)
        vendor = scratch / 'vendor'
        install_wheels(uv, scratch, requirements, vendor)
        payload.update({f'{APP}/vendor/{name}': data for name, data in vendor_files(vendor, pins).items()})
        file_hashes = {name: sha256(data) for name, data in payload.items()}
        metadata = dict(schema_version=1, tag=tag, source_revision=revision, platform=PLATFORM,
                        python='3.12', debian_version=debian_version, index=PYPI,
                        lock_sha256=sha256(app_files['uv.lock']),
                        files=file_hashes,
                        packaging_inputs={name: sha256(data) for name, data in inputs.items()},
                        runtime=pins)
        # systemd can retain a cached unit when dpkg replaces a file with the
        # same normalized mtime. Give the manager a content/version marker we
        # can actually read back. Hash the template first to avoid a cycle.
        marker = b'@LMDASH_UNIT_DESCRIPTION@'
        if payload[UNIT].count(marker) != 1:
            raise ValueError('Expected one systemd unit description placeholder.')
        description = f'LMDash packaged dashboard ({sha256(json_bytes(metadata))})'
        payload[UNIT] = payload[UNIT].replace(marker, description.encode('ascii'))
        metadata['unit_description'] = description
        file_hashes[UNIT] = sha256(payload[UNIT])
        metadata['build_id'] = sha256(json_bytes(metadata))
        payload[f'{APP}/desktop-build.json'] = json_bytes(metadata)

        stage = scratch / 'package'
        stage_package(stage, payload, inputs[CONTROL], debian_version)
        staged = scratch / archive.name
        subprocess.run(['/usr/bin/dpkg-deb', '--root-owner-group', '--threads-max=1',
                        '--uniform-compression', '-Zxz', '-z6', '--build', str(stage), str(staged)],
                       env=BUILD_ENV, check=True, capture_output=True, text=True, timeout=180)
        sidecar = staged.with_suffix('.deb.sha256')
        with staged.open('rb') as data:
            checksum = hashlib.file_digest(data, 'sha256').hexdigest()
        sidecar.write_text(f'{checksum}  {archive.name}\n', encoding='ascii')
        for path in (staged, sidecar):
            path.chmod(0o644)
            path.replace(out / path.name)
    return archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True, help='Reviewed label (does not create a Git tag).')
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--revision', help='Full commit hash for a reviewed source export without .git.')
    args = parser.parse_args()
    try:
        archive = build(args.tag, args.revision, args.output_dir)
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f'Cannot build .deb: {exc.stderr or exc}\n')
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f'Cannot build .deb: {exc}\n')
    print(archive)
    print(archive.with_suffix('.deb.sha256'))


if __name__ == '__main__':
    main()
