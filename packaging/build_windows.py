"""Build or verify a native x64 Windows LMDash installer from a verified frontend stage."""

import argparse
import base64
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from zipfile import ZipFile

# Run by filename, including with CPython's isolated mode.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_web import ROOT, STAMP, NODE_VERSION, hashes, verified_web
from check_release_tag import validate as validate_release_tag

WINDOWS_PATH_PART = re.compile(r'[^<>:"/\\|?*\x00-\x1f]+')
DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$)', re.I)


def source_path(name):
    path = PurePosixPath(name)
    if (name != path.as_posix() or path.is_absolute() or not path.parts
            or any(not WINDOWS_PATH_PART.fullmatch(part) or part in {'.', '..'}
                   or part.endswith((' ', '.')) or DEVICE.fullmatch(part.partition('.')[0].rstrip())
                   for part in path.parts)):
        raise ValueError(f'Unapproved Windows source path: {name!r}.')
    return path


def git_bytes(root, *args, data=None):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(('GIT_', 'AZURE_'))}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS='1', GIT_OPTIONAL_LOCKS='0')
    return subprocess.run(['git', '-c', 'core.fsmonitor=false', *args], cwd=root, env=env,
                          input=data, check=True, capture_output=True, timeout=60).stdout


def git_snapshot(root):
    """Read HEAD blobs, never a CRLF-transformed working tree, for provenance and packaging."""
    def git(*args, data=None):
        return git_bytes(root, *args, data=data)

    try:
        if Path(git('rev-parse', '--show-toplevel').decode('utf-8').rstrip('\r\n')).resolve() != root.resolve():
            raise ValueError('Build from the Git checkout root.')
        revision = git('rev-parse', '--verify', 'HEAD^{commit}').decode('ascii').strip()
        entries = git('ls-tree', '-rz', '--full-tree', revision).split(b'\0')
        paths, folded, oids = {}, {}, []
        for entry in filter(None, entries):
            header, encoded_name = entry.split(b'\t', 1)
            mode, kind, oid = header.split()
            name = encoded_name.decode('utf-8')
            if kind != b'blob' or mode not in {b'100644', b'100755'}:
                raise ValueError(f'Only tracked regular files are supported: {name}.')
            path = source_path(name)
            if path.parts[:2] == ('web', 'dist') or 'node_modules' in path.parts:
                raise ValueError(f'Generated frontend path is tracked: {name}.')
            for component in (path, *path.parents):
                subpath = component.as_posix()
                if folded.setdefault(subpath.casefold(), subpath) != subpath:
                    raise ValueError(f'Case-insensitive path collision in Git HEAD: {name}.')
            if oid not in paths:
                paths[oid] = []
                oids.append(oid)
            paths[oid].append(name)
        stream = git('cat-file', '--batch', data=b'\n'.join(oids) + b'\n')
        snapshot, pos = {}, 0
        for oid in oids:
            end = stream.index(b'\n', pos)
            result_oid, kind, length = stream[pos:end].split()
            pos = end + 1
            size = int(length)
            content = stream[pos:pos + size]
            header = f'blob {size}\0'.encode('ascii')
            algorithm = 'sha256' if len(revision) == 64 else 'sha1'
            digest = hashlib.new(algorithm, header + content, usedforsecurity=False).hexdigest().encode('ascii')
            if result_oid != oid or kind != b'blob' or stream[pos + size:pos + size + 1] != b'\n' or digest != oid:
                raise ValueError('Git returned inconsistent source blob bytes.')
            for name in paths[oid]:
                snapshot[name] = content
            pos += size + 1
        if pos != len(stream) or revision != git('rev-parse', '--verify', 'HEAD^{commit}').decode('ascii').strip():
            raise ValueError('Git source snapshot changed during collection.')
        return revision, snapshot
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError('Cannot snapshot committed Git inputs; source exports are not accepted.') from exc


def json_object(data):
    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON key: {key!r}.')
            result[key] = value
        return result

    result = json.loads(data, object_pairs_hook=no_duplicates)
    if not isinstance(result, dict):
        raise ValueError('Expected a JSON object.')
    return result


def real_entry(path, *, directory):
    info = path.lstat()
    reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    correct_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if reparse or not correct_type:
        raise ValueError(f'Expected a real directory or standalone file (no links): {path}.')


def read_tree_file(root, name):
    relative = source_path(name)
    path = root / relative
    real_entry(root, directory=True)
    for part in reversed(relative.parents):
        real_entry(root / part, directory=True)
    real_entry(path, directory=False)
    return path.read_bytes()


def frontend(stage, revision, source):
    try:
        stamp_bytes = read_tree_file(stage, STAMP)
    except FileNotFoundError as exc:
        raise ValueError(f'Missing frontend provenance record ({STAMP}); run build_web.py.') from exc
    json_object(stamp_bytes)
    # Refuse junctions as well as symlinks before the shared verifier walks dist.
    for path in ('dist', 'dist/assets'):
        real_entry(stage / path, directory=True)
    for folder in (stage / 'dist', stage / 'dist/assets'):
        for item in folder.iterdir():
            if item != stage / 'dist/assets':
                real_entry(item, directory=False)
    result = verified_web(stage, revision, source)
    if read_tree_file(stage, STAMP) != stamp_bytes:
        raise ValueError('Frontend provenance changed during verification.')
    return result


CPYTHON = '3.12.10'
PYINSTALLER = '6.18.0'
INNO = '6.5.4'
PLATFORM = 'windows11-x64'
MIN_BUILD = 26100
BUNDLE = 'LMDash'
INTERNAL = '_internal'
MANIFEST_NAME = 'windows-build.json'
PACKAGE_VERSION = re.compile(r'(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})')
SHA = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')
SHA256 = re.compile(r'[0-9a-f]{64}')
TOOL_VERSIONS = dict(python=CPYTHON, pyinstaller=PYINSTALLER, inno_setup=INNO, node=NODE_VERSION)


def positive_decimal(value, label):
    if not isinstance(value, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', value):
        raise ValueError(f'Expected a canonical positive {label}.')
    return value


def build_identity(version, revision, env, *, pilot_sequence=None):
    if not isinstance(revision, str) or not SHA.fullmatch(revision) or env.get('GITHUB_SHA') != revision:
        raise ValueError('GITHUB_SHA must equal the full Git HEAD commit.')
    if env.get('RUNNER_ARCH') != 'X64':
        raise ValueError('Build requires an x64 GitHub runner.')
    trigger = env.get('GITHUB_EVENT_NAME'), env.get('GITHUB_REF_TYPE')
    if trigger not in {('workflow_dispatch', 'branch'), ('push', 'tag')}:
        raise ValueError('Expected a branch workflow_dispatch pilot or an exact release tag push.')
    if (not isinstance(version, str) or not PACKAGE_VERSION.fullmatch(version)
            or any(int(chunk) > 65535 for chunk in version.split('.'))):
        raise ValueError('Expected an A.B.C project version with 16-bit components.')
    run_id = positive_decimal(env.get('GITHUB_RUN_ID'), 'run ID')
    run_attempt = positive_decimal(env.get('GITHUB_RUN_ATTEMPT'), 'run attempt')
    run_number = positive_decimal(env.get('GITHUB_RUN_NUMBER'), 'run number')
    release_tag = None
    if trigger == ('push', 'tag'):
        label = env.get('GITHUB_REF_NAME', '')
        validate_release_tag(label, revision)
        if label[1:].partition('-')[0] != version:
            raise ValueError('Release tag version must match the project version.')
        if env.get('GITHUB_REF') != f'refs/tags/{label}':
            raise ValueError('Expected the exact release tag ref.')
        if pilot_sequence is not None or int(run_number) > 32767:
            raise ValueError('Release sequence must come from a workflow run number in 1..32767.')
        sequence = 32768 + int(run_number)
        release_tag = label
    else:
        sequence = int(positive_decimal(pilot_sequence if pilot_sequence is not None else run_number, 'pilot sequence'))
        if sequence > 32767:
            raise ValueError('Expected a pilot sequence in 1..32767; the upper half is reserved for releases.')
        label = f'v{version}-ci.{run_id}.{run_attempt}'
    return dict(platform=PLATFORM, arch='x64', tag=label, release_tag=release_tag, project_version=version, build_label=label,
                source_revision=revision, run_id=run_id, run_attempt=run_attempt, run_number=run_number,
                installer_version=f'{version}.{sequence}', installer=f'lmdash-{label}-{PLATFORM}-setup.exe')


def checkout_identity(root, version, revision, env, *, pilot_sequence=None):
    if (env.get('GITHUB_EVENT_NAME'), env.get('GITHUB_REF_TYPE')) == ('push', 'tag'):
        event_sha = env.get('GITHUB_SHA', '')
        if not SHA.fullmatch(event_sha):
            raise ValueError('Expected a full GITHUB_SHA for the tag commit.')
        # GitHub can supply the annotated object or its commit. Validate the
        # literal ref before using it as a Git argument, and peel both identities.
        identity = build_identity(version, revision, dict(env, GITHUB_SHA=revision), pilot_sequence=pilot_sequence)
        try:
            for ref in (event_sha, f'refs/tags/{identity["release_tag"]}'):
                if git_bytes(root, 'rev-parse', '--verify', f'{ref}^{{commit}}').decode('ascii').strip() != revision:
                    raise ValueError('Expected the tag and event commit to equal Git HEAD.')
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('Cannot read the exact tag and event commit from Git.') from exc
        return identity
    return build_identity(version, revision, env, pilot_sequence=pilot_sequence)


def check_signing_request(identity, env):
    if (not identity['release_tag'] or env.get('GITHUB_EVENT_NAME') != 'push' or env.get('GITHUB_REF_TYPE') != 'tag'
            or env.get('LMDASH_SIGN_TAG') != identity['release_tag']):
        raise ValueError('Signing is only allowed for the explicitly approved tag push.')


def build_manifest(identity, windows, wheels, files, licenses):
    return dict(schema_version=1, **identity, signing='unsigned', runner=dict(os='Windows', **windows),
                tools=TOOL_VERSIONS, wheels=wheels, files=hashes(files), licenses=hashes(licenses))


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode('utf-8')


def check_hash_map(mapping):
    if not isinstance(mapping, dict):
        raise ValueError('Missing manifest hash inventory.')
    for name, value in mapping.items():
        source_path(name)
        if not isinstance(value, str) or not SHA256.fullmatch(value):
            raise ValueError(f'Invalid manifest SHA-256: {name}.')


def check_executable_audit(audit):
    if not isinstance(audit, dict) or f'{BUNDLE}.exe' not in audit or len(audit) < 2:
        raise ValueError('Missing Windows executable audit.')
    for name, entry in audit.items():
        source_path(name)
        if (not isinstance(entry, dict) or set(entry) != {'sha256', 'status', 'publisher'}
                or not isinstance(entry['sha256'], str) or not SHA256.fullmatch(entry['sha256'])
                or entry['status'] not in ('Valid', 'NotSigned') or not isinstance(entry['publisher'], str)
                or bool(entry['publisher'].strip()) != (entry['status'] == 'Valid')):
            raise ValueError(f'Invalid executable audit entry: {name}.')


def check_manifest(record):
    if (not isinstance(record.get('installer_version'), str) or '.' not in record['installer_version']):
        raise ValueError('Invalid manifest installer version.')
    env = dict(GITHUB_EVENT_NAME='workflow_dispatch', RUNNER_ARCH='X64', GITHUB_REF_TYPE='branch',
               GITHUB_SHA=record.get('source_revision'), GITHUB_RUN_ID=record.get('run_id'),
               GITHUB_RUN_ATTEMPT=record.get('run_attempt'), GITHUB_RUN_NUMBER=record.get('run_number'))
    tag = record.get('release_tag')
    if tag is None:
        kwargs = dict(pilot_sequence=record['installer_version'].rsplit('.', 1)[1])
    elif isinstance(tag, str):
        env.update(GITHUB_EVENT_NAME='push', GITHUB_REF_TYPE='tag', GITHUB_REF_NAME=tag, GITHUB_REF=f'refs/tags/{tag}')
        kwargs = {}
    else:
        raise ValueError('Invalid Windows release tag in manifest.')
    identity = build_identity(record.get('project_version'), record.get('source_revision'), env, **kwargs)
    signing = record.get('signing')
    fields = set(identity) | {'schema_version', 'signing', 'runner', 'tools', 'wheels', 'files', 'licenses'}
    if signing != 'unsigned':
        if (not tag or not isinstance(signing, dict) or set(signing) != {'status', 'publisher'}
                or signing['status'] != 'authenticode' or not isinstance(signing['publisher'], str)
                or not signing['publisher'].strip()):
            raise ValueError('Invalid Windows Authenticode manifest identity.')
        check_executable_audit(record.get('executables'))
        if record['executables'][f'{BUNDLE}.exe']['publisher'] != signing['publisher']:
            raise ValueError('Signed launcher publisher differs from the executable audit.')
        fields.add('executables')
    if (type(record.get('schema_version')) is not int or record['schema_version'] != 1
            or set(record) != fields
            or any(record[key] != value for key, value in identity.items())
            or record['tools'] != TOOL_VERSIONS):
        raise ValueError('Invalid Windows installer manifest identity or tools.')
    runner = record['runner']
    if (not isinstance(runner, dict) or set(runner) != {'os', 'major', 'minor', 'build'}
            or runner['os'] != 'Windows' or any(type(runner[k]) is not int for k in ('major', 'minor', 'build'))
            or (runner['major'], runner['minor'], runner['build']) < (10, 0, MIN_BUILD)):
        raise ValueError('Invalid manifest Windows runner.')
    if (not isinstance(record['wheels'], dict) or not record['wheels']
            or any(not re.fullmatch(r'[a-z0-9-]+', k) or not isinstance(v, str)
                   or not re.fullmatch(r'[a-zA-Z0-9.+!]+', v) for k, v in record['wheels'].items())):
        raise ValueError('Invalid manifest wheel inventory.')
    check_hash_map(record['files'])
    check_hash_map(record['licenses'])
    files = set(record['files'])
    required = {'web/dist/index.html', 'web/dist/mark.svg'}
    if (not required.issubset(files) or len(files) != 4
            or {PurePosixPath(path).suffix for path in files - required} != {'.js', '.css'}
            or any(not re.fullmatch(r'web/dist/assets/index-[A-Za-z0-9_-]{8}\.(?:js|css)', path)
                   for path in files - required)):
        raise ValueError('Invalid manifest UI file inventory.')
    if any(not path.startswith('notices/') for path in record['licenses']):
        raise ValueError('Invalid manifest notice inventory.')


def checksum(installer):
    real_entry(installer, directory=False)
    with installer.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return f'{digest}  {installer.name}\n'.encode('ascii')


def write_sidecars(installer, manifest):
    check_manifest(manifest)
    if installer.name != manifest['installer']:
        raise ValueError('Installer filename differs from its manifest.')
    embedded = json_bytes(manifest)
    installer.with_suffix('.exe.sha256').write_bytes(checksum(installer))
    installer.with_suffix('.exe.manifest.json').write_bytes(embedded)
    return embedded


def verify_payload(payload, manifest, embedded):
    if read_tree_file(payload, MANIFEST_NAME) != embedded:
        raise ValueError('The embedded manifest does not match the installer sidecar.')
    actual = set()
    dist = payload / 'web/dist'
    for folder in (dist, dist / 'assets'):
        real_entry(folder, directory=True)
        actual.update(path.relative_to(payload).as_posix() for path in folder.iterdir() if path != dist / 'assets')
    if actual != set(manifest['files']):
        raise ValueError('Installed UI file inventory differs from the manifest.')
    if hashes({key: read_tree_file(payload, key) for key in actual}) != manifest['files']:
        raise ValueError('Installed UI hashes differ from the manifest.')
    if hashes({key: read_tree_file(payload, key) for key in manifest['licenses']}) != manifest['licenses']:
        raise ValueError('Installed license hashes differ from the manifest.')


def verify_installer(installer, installed_dir=None, *, expected_revision=None, expected_run_id=None,
                     expected_attempt=None, expected_tag=None):
    installer = Path(installer)
    if read_tree_file(installer.parent, installer.name + '.sha256') != checksum(installer):
        raise ValueError('Installer SHA-256 or filename differs from the checksum sidecar.')
    embedded = read_tree_file(installer.parent, installer.name + '.manifest.json')
    manifest = json_object(embedded)
    check_manifest(manifest)
    for key, expected, name in (
        ('installer', installer.name, 'installer filename'), ('source_revision', expected_revision, 'source revision'),
        ('run_id', expected_run_id, 'run ID'), ('run_attempt', expected_attempt, 'run attempt'),
        ('release_tag', expected_tag, 'release tag'),
    ):
        if expected is not None and manifest[key] != expected:
            raise ValueError(f'Manifest {name} differs from the expected value.')
    if installed_dir is not None:
        real_entry(Path(installed_dir), directory=True)
        verify_payload(Path(installed_dir) / INTERNAL, manifest, embedded)
    return manifest


RUNTIME_WHEELS = set('''annotated-doc annotated-types anyio click fastapi h11 idna opentelemetry-api
    pydantic pydantic-core starlette typing-extensions typing-inspection uvicorn'''.split())
BUILD_WHEELS = set('''altgraph packaging pefile pyinstaller pyinstaller-hooks-contrib pywin32-ctypes setuptools'''.split())
PACKAGE_INPUTS = ('packaging/windows/launcher.py', 'packaging/windows/LMDash.spec', 'packaging/windows/LMDash.iss',
                  'LICENSE', 'THIRD_PARTY_NOTICES.md', 'pyproject.toml', 'uv.lock')


def locked_wheels(lock):
    needed = RUNTIME_WHEELS | BUILD_WHEELS
    pins = {}
    for item in tomllib.loads(lock.decode('utf-8'))['package']:
        name = item['name']
        if name not in needed:
            continue
        if (item['source'] != {'registry': 'https://pypi.org/simple'} or name in pins
                or not item.get('wheels') or any(not wheel['url'].startswith('https://files.pythonhosted.org/')
                    or not re.fullmatch(r'sha256:[0-9a-f]{64}', wheel['hash']) for wheel in item['wheels'])):
            raise ValueError(f'Expected unique hash-pinned wheels from official PyPI for {name}.')
        pins[name] = item['version']
    if pins.keys() != needed or pins['pyinstaller'] != PYINSTALLER:
        raise ValueError('Review the Windows runtime wheel inventory and the locked PyInstaller pin.')
    return pins


def wheel_notices(source, pins):
    installed = {}
    for dist in metadata.distributions():
        name = re.sub(r'[-_.]+', '-', dist.metadata['Name']).lower()
        if name in installed:
            raise ValueError(f'Found duplicate installed Windows wheel metadata: {name}.')
        installed[name] = dist
    if {name: dist.version for name, dist in installed.items()} != pins:
        raise ValueError('The freeze environment differs from the reviewed lock. Use a clean environment with '
                         'uv sync --locked --no-dev --group windows-build --no-build --python 3.12.10.')
    licenses = {f'notices/{name}': source[name] for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md')}
    for name in sorted(RUNTIME_WHEELS | {'pyinstaller'}):
        dist = installed[name]
        declared = dist.metadata.get_all('License-File') or []
        if not declared:
            raise ValueError(f'The expected wheel license files are not declared by {name}.')
        for license_file in declared:
            relative = source_path(license_file)
            candidates = [p for p in (dist.files or []) if len(p.parts) > len(relative.parts)
                          and p.parts[0].endswith('.dist-info')
                          and p.parts[1:] in {relative.parts, ('licenses', *relative.parts)}]
            if len(candidates) != 1:
                raise ValueError(f'Wheel {name} is missing a unique declared license file: {license_file}.')
            path = candidates[0]
            content = path.read_binary()
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b'=').decode('ascii')
            if (not content or path.hash is None or path.hash.mode != 'sha256'
                    or path.hash.value != digest or path.size != len(content)):
                raise ValueError(f'Wheel {name} license does not match its RECORD: {license_file}.')
            licenses[f'notices/{name}-{dist.version}/{relative.as_posix()}'] = content
    for path in (Path(sys.base_prefix) / 'LICENSE.txt', Path(sys.base_prefix) / 'LICENSE'):
        if path.is_file():
            licenses[f'notices/cpython-{CPYTHON}/LICENSE.txt'] = path.read_bytes()
            break
    else:
        raise ValueError('The pinned Windows CPython installation lacks its LICENSE.txt.')
    if b'PYTHON SOFTWARE FOUNDATION LICENSE' not in licenses[f'notices/cpython-{CPYTHON}/LICENSE.txt']:
        raise ValueError('CPython license text is not the expected PSF license and third-party notice bundle.')
    return licenses


def native_platform():
    if sys.platform != 'win32' or sys.implementation.name != 'cpython' or sys.version_info[:3] != (3, 12, 10):
        raise ValueError(f'Build on Windows with native x64 CPython {CPYTHON}.')
    import ctypes as C
    from ctypes import wintypes as W

    api = C.WinDLL('kernel32', use_last_error=True)
    api.GetCurrentProcess.restype = W.HANDLE
    api.IsWow64Process2.argtypes = (W.HANDLE, C.POINTER(W.WORD), C.POINTER(W.WORD))
    api.IsWow64Process2.restype = W.BOOL
    process, host = W.WORD(), W.WORD()
    if not api.IsWow64Process2(api.GetCurrentProcess(), C.byref(process), C.byref(host)):
        raise C.WinError(C.get_last_error())
    if process.value != 0 or host.value != 0x8664 or C.sizeof(C.c_void_p) != 8:
        raise ValueError('The build interpreter and host must be native Windows x64, not emulated.')
    major, minor, build = sys.getwindowsversion().platform_version
    if (major, minor, build) < (10, 0, MIN_BUILD):
        raise ValueError(f'Build on Windows build {MIN_BUILD} or newer.')
    return dict(major=major, minor=minor, build=build)


def stage_files(root, files):
    for name, data in files.items():
        target = root / source_path(name)
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(data)


def audit_frozen(bundle):
    if {entry.name for entry in bundle.iterdir()} != {BUNDLE + '.exe', INTERNAL}:
        raise ValueError('Unexpected one-directory bundle layout.')
    internal = bundle / INTERNAL
    real_entry(bundle / (BUNDLE + '.exe'), directory=False)
    real_entry(internal / 'python312.dll', directory=False)
    if len(list(internal.glob('pydantic_core/_pydantic_core.*-win_amd64.pyd'))) != 1:
        raise ValueError('The native x64 pydantic-core wheel extension was not frozen.')
    allowed_metadata = {name.replace('-', '_') for name in RUNTIME_WHEELS}
    for path in internal.rglob('*'):
        directory = path.is_dir()
        real_entry(path, directory=directory)
        name = path.name.lower()
        if directory and name.endswith('.dist-info') and name.split('-', 1)[0] not in allowed_metadata:
            raise ValueError(f'Unexpected wheel metadata in the frozen application: {path.name}.')
        if (name.startswith('msvcp') and name.endswith('.dll') or path.suffix.lower() in {'.gguf', '.exe', '.whl'}):
            raise ValueError(f'Unapproved executable, MSVCP DLL, wheel, or model in the frozen app: {path.name}.')
    with ZipFile(internal / 'base_library.zip') as stdlib:
        if stdlib.testzip() is not None:
            raise ValueError('Corrupt PyInstaller base standard library archive.')


def signature_info(paths):
    shell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    code = r'''
        $ErrorActionPreference = 'Stop'
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
        $rows = @(foreach ($file in (ConvertFrom-Json -InputObject $env:LMDASH_SIGNATURE_PATHS)) {
          $s = Get-AuthenticodeSignature -LiteralPath $file
          @{status=$s.Status.ToString(); type=$s.SignatureType.ToString();
            publisher=[string]$s.SignerCertificate.Subject; timestamp=[string]$s.TimeStamperCertificate.Thumbprint}
        })
        ConvertTo-Json -Compress -InputObject $rows
    '''
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('AZURE_')}
    env['LMDASH_SIGNATURE_PATHS'] = json.dumps([str(p) for p in paths])
    rows = json.loads(subprocess.check_output([str(shell), '-NoProfile', '-NonInteractive', '-Command', code],
                                              env=env, encoding='utf-8', timeout=120))
    if not isinstance(rows, list) or len(rows) != len(paths):
        raise ValueError('Windows returned an incomplete signature audit.')
    return rows


def require_signature(path, signature, publisher):
    if (signature['status'] != 'Valid' or signature['type'] != 'Authenticode'
            or signature['publisher'] != publisher or not re.fullmatch(r'[0-9A-Fa-f]{40}', signature['timestamp'])):
        raise ValueError(f'Invalid Authenticode publisher or timestamp: {path.name}.')


def verify_signature(signtool, path, publisher):
    real_entry(signtool, directory=False)
    real_entry(path, directory=False)
    subprocess.run([str(signtool), 'verify', '/pa', '/v', '/tw', str(path)], stdout=sys.stderr, check=True, timeout=120)
    require_signature(path, signature_info([path])[0], publisher)


def executable_audit(bundle, publisher, *, uninstaller=None):
    images = []
    for path in sorted(bundle.rglob('*')):
        directory = path.is_dir()
        real_entry(path, directory=directory)
        if directory or path == uninstaller:
            continue
        with path.open('rb') as stream:
            if stream.read(2) == b'MZ' or path.suffix.lower() in {'.exe', '.dll', '.pyd'}:
                images.append(path)
    audit = {}
    for path, signature in zip(images, signature_info(images), strict=True):
        name = path.relative_to(bundle).as_posix()
        if name == f'{BUNDLE}.exe':
            require_signature(path, signature, publisher)
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        audit[name] = dict(sha256=digest, status=signature['status'], publisher=signature.get('publisher', ''))
    check_executable_audit(audit)
    return audit


class Signing:
    def __init__(self, tool, dlib, metadata, publisher):
        self.tool, self.dlib, self.metadata = (path.resolve(strict=True) for path in (tool, dlib, metadata))
        self.publisher = publisher
        for path in (self.tool, self.dlib, self.metadata):
            real_entry(path, directory=False)

    def command(self):
        return [str(self.tool), 'sign', '/fd', 'SHA256', '/tr', 'http://timestamp.acs.microsoft.com', '/td', 'SHA256',
                '/dlib', str(self.dlib), '/dmdf', str(self.metadata)]

    def inno_args(self):
        # Inno expands $q to literal quotes, $$ to a dollar and $f to a quoted path.
        return ['/DReleaseSign=1', '/Slmdash=' + ' '.join(
            '$q' + arg.replace('$', '$$') + '$q' for arg in self.command()) + ' $f']


def compile_setup(iscc, recipe, bundle, output, identity, *, signing=None):
    real_entry(iscc, directory=False)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('PYTHON', 'PYINSTALLER', 'ISPP'))}
    result = subprocess.run(
        [str(iscc), *(signing.inno_args() if signing else ()),
         f'/O{output}', f'/DBundleDir={bundle}', f'/DOutputStem={Path(identity["installer"]).stem}',
         f'/DPackageVersion={identity["installer_version"]}', f'/DSourceRevision={identity["source_revision"]}',
         str(recipe)], cwd=recipe.parent, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
    )
    log = result.stdout.decode(errors='replace').replace('\r\n', '\n')
    if result.returncode or not re.search(rf'^Compiler engine version: .* {re.escape(INNO)}$', log, re.MULTILINE):
        raise ValueError(f'Expected a successful compile with Inno Setup {INNO}:\n{log}')
    print(log)
    if {path.name for path in output.iterdir()} != {identity['installer']}:
        raise ValueError('Inno Setup must produce exactly the expected installer EXE.')
    return output / identity['installer']


def build(root, stage, output, iscc, *, pilot_sequence=None, signtool=None, sign_dlib=None, sign_metadata=None,
          expected_publisher=None):
    windows = native_platform()
    if not stage.is_absolute() or stage.resolve().is_relative_to(root.resolve()):
        raise ValueError('--web-build must be an absolute frontend stage outside the checkout.')
    if (not output.is_absolute() or any(output.resolve().is_relative_to(p.resolve()) or
            p.resolve().is_relative_to(output.resolve()) for p in (root, stage))):
        raise ValueError('--output-dir must be a new absolute directory separate from the checkout and frontend stage.')
    if output.exists() or output.is_symlink():
        raise ValueError(f'Output directory already exists: {output}. Choose a new directory.')
    revision, source = git_snapshot(root)
    missing = set(PACKAGE_INPUTS) - source.keys()
    if missing:
        raise ValueError(f'Package inputs must be committed; missing from HEAD: {sorted(missing)}.')
    for script in ('packaging/build_windows.py', 'packaging/build_web.py', 'packaging/check_release_tag.py'):
        if (root / script).read_bytes().replace(b'\r\n', b'\n') != source.get(script):
            raise ValueError(f'Build script differs from its Git HEAD blob: {script}.')
    identity = checkout_identity(root, tomllib.loads(source['pyproject.toml'].decode())['project']['version'],
                                 revision, os.environ, pilot_sequence=pilot_sequence)
    signing = None
    if any((signtool, sign_dlib, sign_metadata, expected_publisher)):
        check_signing_request(identity, os.environ)
        if not (signtool and sign_dlib and sign_metadata and expected_publisher and expected_publisher.strip()):
            raise ValueError('Signing requires SignTool, the approved dlib, provider metadata and expected publisher.')
        signing = Signing(signtool, sign_dlib, sign_metadata, expected_publisher)
    elif identity['release_tag'] and os.environ.get('LMDASH_SIGN_TAG') == identity['release_tag']:
        raise ValueError('The approved signing tag may not fall back to an unsigned build.')
    ui = frontend(stage, revision, source)
    pins = locked_wheels(source['uv.lock'])
    licenses = wheel_notices(source, pins)
    record = build_manifest(identity, windows, {n: pins[n] for n in sorted(RUNTIME_WHEELS)}, ui, licenses)
    check_manifest(record)
    embedded = json_bytes(record)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.lmdash-win-', dir=output.parent) as tmp:
        scratch = Path(tmp)
        snapshot = scratch / 'src'
        packaged = {name: data for name, data in source.items() if name.startswith('lmdash/') and name.endswith('.py')}
        packaged.update({name: source[name] for name in PACKAGE_INPUTS if name.startswith('packaging/windows/')})
        stage_files(snapshot, packaged | ui | licenses | {MANIFEST_NAME: embedded})
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('PYTHON', 'PYINSTALLER', 'AZURE_'))}
        env.update(PYINSTALLER_CONFIG_DIR=str(scratch / 'cache'), SOURCE_DATE_EPOCH='0')
        dist = scratch / 'dist'
        subprocess.run([sys.executable, '-I', '-B', '-m', 'PyInstaller', '--clean', '--noconfirm',
                        '--distpath', str(dist), '--workpath', str(scratch / 'work'),
                        str(snapshot / 'packaging/windows/LMDash.spec')], env=env, cwd=snapshot,
                       check=True, timeout=900)
        bundle = dist / BUNDLE
        audit_frozen(bundle)
        if signing:
            launcher = bundle / f'{BUNDLE}.exe'
            if signature_info([launcher])[0]['status'] != 'NotSigned':
                raise ValueError('Expected an unsigned project launcher before Authenticode signing.')
            subprocess.run([*signing.command(), str(launcher)], check=True, timeout=120)
            verify_signature(signing.tool, launcher, signing.publisher)
            record['signing'] = dict(status='authenticode', publisher=signing.publisher)
            record['executables'] = executable_audit(bundle, signing.publisher)
            check_manifest(record)
            embedded = json_bytes(record)
            (bundle / INTERNAL / MANIFEST_NAME).write_bytes(embedded)
        verify_payload(bundle / INTERNAL, record, embedded)
        pending = scratch / 'output'
        pending.mkdir()
        installer = compile_setup(iscc.resolve(strict=True), snapshot / 'packaging/windows/LMDash.iss',
                                  bundle, pending, identity, signing=signing)
        if signing:
            verify_signature(signing.tool, installer, signing.publisher)
        write_sidecars(installer, record)
        verify_installer(installer, bundle, expected_revision=revision,
                         expected_run_id=identity['run_id'], expected_attempt=identity['run_attempt'],
                         expected_tag=identity['release_tag'])
        pending.rename(output)
    return output / identity['installer']


def main():
    if sys.argv[1:] == ['identity']:
        try:
            revision, source = git_snapshot(ROOT)
            version = tomllib.loads(source['pyproject.toml'].decode('utf-8'))['project']['version']
            print(json_bytes(checkout_identity(ROOT, version, revision, os.environ)).decode(), end='')
        except (ValueError, OSError) as exc:
            sys.exit(f'Cannot identify Windows installer: {exc}')
        return
    if len(sys.argv) > 1 and sys.argv[1] == 'verify':
        parser = argparse.ArgumentParser(prog=f'{Path(sys.argv[0]).name} verify', description=__doc__)
        parser.add_argument('--installer', type=Path, required=True)
        parser.add_argument('--installed-dir', type=Path, help='Verify the embedded manifest and installed assets too.')
        parser.add_argument('--expected-revision')
        parser.add_argument('--expected-run-id')
        parser.add_argument('--expected-attempt')
        parser.add_argument('--expected-tag')
        parser.add_argument('--signtool', type=Path, help='Require a live signed setup verification on Windows.')
        args = parser.parse_args(sys.argv[2:])
        options = vars(args).copy()
        signtool = options.pop('signtool')
        try:
            manifest = verify_installer(**options)
            if signtool:
                if manifest['signing'] == 'unsigned':
                    raise ValueError('Expected a signed Windows installer.')
                verify_signature(signtool, args.installer, manifest['signing']['publisher'])
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            parser.exit(1, f'Cannot verify installer: {exc}\n')
        print(json_bytes(manifest).decode(), end='')
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-build', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--iscc', required=True, type=Path)
    parser.add_argument('--pilot-sequence', help='Bounded version sequence override (default GITHUB_RUN_NUMBER).')
    parser.add_argument('--signtool', type=Path)
    parser.add_argument('--sign-dlib', type=Path)
    parser.add_argument('--sign-metadata', type=Path)
    parser.add_argument('--expected-publisher')
    args = parser.parse_args()
    try:
        installer = build(ROOT, args.web_build, args.output_dir, args.iscc, pilot_sequence=args.pilot_sequence,
                          signtool=args.signtool, sign_dlib=args.sign_dlib, sign_metadata=args.sign_metadata,
                          expected_publisher=args.expected_publisher)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Cannot build Windows installer: {exc}\n')
    print(installer)


if __name__ == '__main__':
    main()
