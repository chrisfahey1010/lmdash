"""Portable provenance and policy checks; native install tests live separately."""

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SHA = '9' * 40


def builder():
    path = ROOT / 'packaging/build_windows.py'
    assert path.is_file(), 'Windows packager missing'
    spec = importlib.util.spec_from_file_location('build_windows', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root).decode().strip()


@pytest.fixture
def source_repo(tmp_path):
    root = tmp_path / 'checkout'
    root.mkdir()
    git(root, 'init', '-q')
    git(root, 'config', 'core.autocrlf', 'true')
    files = {'lmdash/api.py': b'API = 1\n', 'web/public/mark.svg': b'<svg/>\n'}
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content.replace(b'\n', b'\r\n'))
    git(root, 'add', '.')
    git(root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', 'commit', '-qm', 'source')
    return root, files


def test_snapshot_uses_committed_blobs_not_crlf_checkout(source_repo):
    root, files = source_repo
    assert (root / 'lmdash/api.py').read_bytes() != files['lmdash/api.py']
    revision, inputs = builder().git_snapshot(root)
    assert revision == git(root, 'rev-parse', 'HEAD')
    assert inputs == files


def test_snapshot_rejects_tracked_symlinks(source_repo):
    root, _ = source_repo
    # Insert a symlink blob in Git without needing Windows symlink privileges.
    oid = git(root, 'rev-parse', 'HEAD:lmdash/api.py')
    git(root, 'update-index', '--add', '--cacheinfo', f'120000,{oid},link.py')
    git(root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', 'commit', '-qm', 'symlink')
    with pytest.raises(ValueError, match='regular file'):
        builder().git_snapshot(root)


@pytest.fixture
def staged_ui(tmp_path, source_repo):
    root, _ = source_repo
    tool = builder()
    revision, inputs = tool.git_snapshot(root)
    stage = tmp_path / 'stage'
    assets = {
        'index.html': b'<link href="/mark.svg"><script src="/assets/index-aBcD1234.js"></script>'
                      b'<link href="/assets/index-1234aBcD.css">',
        'mark.svg': inputs['web/public/mark.svg'],
        'assets/index-aBcD1234.js': b'js',
        'assets/index-1234aBcD.css': b'css',
    }
    for name, content in assets.items():
        path = stage / 'dist' / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)
    record = dict(schema_version=1, node_version=tool.NODE_VERSION, source_revision=revision,
                  inputs=tool.hashes(inputs), outputs=tool.hashes({'web/dist/' + k: v for k, v in assets.items()}))
    (stage / 'provenance.json').write_text(json.dumps(record), encoding='utf-8')
    return tool, stage, revision, inputs, record


def test_verified_frontend_accepts_bytes_from_committed_input(staged_ui):
    tool, stage, revision, inputs, record = staged_ui
    assert tool.hashes(tool.frontend(stage, revision, inputs)) == record['outputs']


@pytest.mark.parametrize('change,match', [
    ('extra-asset', 'Unapproved entries'), ('unlinked-asset', 'Unexpected resource links'),
    ('wrong-output', 'output hashes'), ('wrong-input', 'input hashes'),
    ('wrong-revision', 'source revision'), ('duplicate-key', 'Duplicate JSON key'),
])
def test_verified_frontend_rejects_unbound_or_unexpected_bytes(staged_ui, change, match):
    tool, stage, revision, inputs, record = staged_ui
    stamp = stage / 'provenance.json'
    if change == 'extra-asset':
        (stage / 'dist/assets/sneak.js').write_bytes(b'js')
    elif change == 'unlinked-asset':
        (stage / 'dist/index.html').write_bytes(b'<script src="/sneak.js"></script>')
    elif change == 'wrong-output':
        (stage / 'dist/assets/index-aBcD1234.js').write_bytes(b'JS')
    elif change == 'wrong-input':
        record['inputs']['lmdash/api.py'] = 'a' * 64
    elif change == 'wrong-revision':
        record['source_revision'] = 'a' * 40
    stamp.write_text(json.dumps(record) if change != 'duplicate-key' else
                     '{"schema_version":1,' + json.dumps(record)[1:], encoding='utf-8')
    with pytest.raises(ValueError, match=match):
        tool.frontend(stage, revision, inputs)


PILOT = dict(GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_SHA=SHA, GITHUB_REF_TYPE='branch',
             GITHUB_RUN_ID='47735678901', GITHUB_RUN_ATTEMPT='2', GITHUB_RUN_NUMBER='19', RUNNER_ARCH='X64')
TAG_REF = 'refs/tags/v0.1.0-rc.2'
TAG_PUSH = PILOT | dict(GITHUB_EVENT_NAME='push', GITHUB_REF_TYPE='tag', GITHUB_REF=TAG_REF,
                        GITHUB_REF_NAME=TAG_REF.removeprefix('refs/tags/'))


def test_pilot_identity_uses_run_label_and_bounded_chronology():
    tool = builder()
    identity = tool.build_identity('0.1.0', SHA, PILOT)
    assert identity['build_label'] == 'v0.1.0-ci.47735678901.2'
    assert identity['tag'] == identity['build_label']
    assert identity['release_tag'] is None
    assert identity['installer_version'] == '0.1.0.19'
    assert identity['installer'] == 'lmdash-v0.1.0-ci.47735678901.2-windows11-x64-setup.exe'
    assert tool.build_identity('0.1.0', SHA, PILOT, pilot_sequence='20')['installer_version'] == '0.1.0.20'


def test_workspace_candidate_can_upgrade_the_published_starter_only_beta():
    import tomllib

    version = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    candidate = builder().build_identity(version, SHA, PILOT)['installer_version']
    # The archived v0.1.1-beta.1 tag manifest uses the release sequence range.
    assert tuple(map(int, candidate.split('.'))) > (0, 1, 1, 32778)


@pytest.mark.parametrize('change,match', [
    ({'GITHUB_SHA': '8' * 40}, 'Git HEAD'), ({'RUNNER_ARCH': 'ARM64'}, 'x64'),
    ({'GITHUB_RUN_ATTEMPT': '01'}, 'run attempt'), ({'GITHUB_RUN_NUMBER': '0'}, 'run number'),
    ({'GITHUB_RUN_NUMBER': '32768'}, 'pilot sequence'), ({'GITHUB_RUN_ID': 'abc'}, 'run ID'),
    ({'GITHUB_EVENT_NAME': 'pull_request'}, 'workflow_dispatch'),
    ({'GITHUB_REF_TYPE': 'tag'}, 'workflow_dispatch'),
])
def test_pilot_identity_rejects_mislabeled_builds(change, match):
    with pytest.raises(ValueError, match=match):
        builder().build_identity('0.1.0', SHA, PILOT | change)


@pytest.mark.parametrize('annotated', [False, True])
def test_tag_push_binds_both_the_full_event_sha_and_the_exact_peeled_ref(source_repo, annotated):
    root, _ = source_repo
    tool = builder()
    revision = git(root, 'rev-parse', 'HEAD')
    tag = TAG_PUSH['GITHUB_REF_NAME']
    flag = ['-a', '-m', 'Reviewed'] if annotated else []
    git(root, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org', '-c', 'tag.gpgSign=false',
        'tag', *flag, tag, revision)
    env = TAG_PUSH | {'GITHUB_SHA': git(root, 'rev-parse', TAG_REF)}
    result = tool.checkout_identity(root, '0.1.0', revision, env)
    assert result['source_revision'] == revision
    assert result['tag'] == result['release_tag'] == result['build_label'] == tag
    assert result['installer'] == f'lmdash-{tag}-windows11-x64-setup.exe'
    assert result['installer_version'] == '0.1.0.32787'
    with pytest.raises(ValueError, match='tag.*commit|Git HEAD'):
        tool.checkout_identity(root, '0.1.0', revision, env | {'GITHUB_SHA': 'f' * 40})
    git(root, 'update-ref', '-d', TAG_REF)
    with pytest.raises(ValueError, match='tag.*commit|Git HEAD'):
        tool.checkout_identity(root, '0.1.0', revision, env)


@pytest.mark.parametrize('tag', ['v0.1.0', 'v0.1.0-ci.1.2', 'v0.1.0-CI.1.2', 'v0.1.1-rc.2', 'v0.1.0-rc-2'])
def test_tag_identity_uses_the_release_policy_and_project_version(tag):
    env = TAG_PUSH | dict(GITHUB_REF_NAME=tag, GITHUB_REF='refs/tags/' + tag)
    with pytest.raises(ValueError, match='tag syntax|project version'):
        builder().build_identity('0.1.0', SHA, env)


def test_tag_identity_refuses_manual_dispatch_and_pilot_version_override():
    tool = builder()
    with pytest.raises(ValueError, match='workflow_dispatch'):
        tool.build_identity('0.1.0', SHA, TAG_PUSH | {'GITHUB_EVENT_NAME': 'workflow_dispatch'})
    with pytest.raises(ValueError, match='sequence'):
        tool.build_identity('0.1.0', SHA, TAG_PUSH, pilot_sequence='19')


def test_tag_manifest_distinguishes_a_signed_build_from_an_unsigned_tag_rehearsal(tmp_path, staged_ui):
    tool, stage, revision, inputs, _ = staged_ui
    identity = tool.build_identity('0.1.0', revision, TAG_PUSH | {'GITHUB_SHA': revision})
    record = tool.build_manifest(identity, {'major': 10, 'minor': 0, 'build': 26100},
                                 {'fastapi': '0.165.0'}, tool.frontend(stage, revision, inputs), {})
    setup = tmp_path / identity['installer']
    setup.write_bytes(b'tagged installer test fixture')
    tool.write_sidecars(setup, record)
    assert tool.verify_installer(setup, expected_tag=identity['tag'])['signing'] == 'unsigned'
    with pytest.raises(ValueError, match='tag'):
        tool.verify_installer(setup, expected_tag='v0.1.0-rc.3')
    with pytest.raises(ValueError, match='executable audit'):
        tool.check_manifest(record | {'signing': {'status': 'authenticode', 'publisher': 'CN=Fixture'}})
    signed = record | dict(signing={'status': 'authenticode', 'publisher': 'CN=Fixture'}, executables={
        'LMDash.exe': dict(sha256='a' * 64, status='Valid', publisher='CN=Fixture'),
        '_internal/python312.dll': dict(sha256='b' * 64, status='NotSigned', publisher=''),
    })
    tool.write_sidecars(setup, signed)
    assert tool.verify_installer(setup, expected_tag=identity['tag']) == signed


def test_signing_requires_authorized_tag_even_if_credentials_are_present():
    tool = builder()
    for env in (PILOT, PILOT | {'LMDASH_SIGN_TAG': TAG_PUSH['GITHUB_REF_NAME']}, TAG_PUSH):
        identity = tool.build_identity('0.1.0', SHA, env)
        with pytest.raises(ValueError, match='approved tag'):
            tool.check_signing_request(identity, env)
    tool.check_signing_request(tool.build_identity('0.1.0', SHA, TAG_PUSH),
                               TAG_PUSH | {'LMDASH_SIGN_TAG': TAG_PUSH['GITHUB_REF_NAME']})


def test_executable_audit_binds_hashes_and_does_not_resign_vendor_payload(tmp_path, monkeypatch):
    from hashlib import sha256

    tool = builder()
    (tmp_path / '_internal').mkdir()
    files = {'LMDash.exe': b'MZ launcher', '_internal/extension.pyd': b'MZ native',
             '_internal/resource.dat': b'MZ another image', '_internal/info.txt': b'not executable'}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    signatures = {
        tmp_path / 'LMDash.exe': dict(status='Valid', type='Authenticode', publisher='CN=Fixture', timestamp='A' * 40),
        tmp_path / '_internal/extension.pyd': dict(status='NotSigned'),
        tmp_path / '_internal/resource.dat': dict(status='Valid', publisher='CN=Upstream'),
    }
    monkeypatch.setattr(tool, 'signature_info', lambda paths: [signatures[path] for path in paths])
    audit = tool.executable_audit(tmp_path, 'CN=Fixture')
    assert set(audit) == set(files) - {'_internal/info.txt'}
    assert audit['_internal/resource.dat'] == dict(status='Valid', publisher='CN=Upstream',
                                                  sha256=sha256(files['_internal/resource.dat']).hexdigest())
    assert (tmp_path / '_internal/resource.dat').read_bytes() == files['_internal/resource.dat']
    (tmp_path / '_internal/resource.dat').write_bytes(b'MZ replacement')
    assert tool.executable_audit(tmp_path, 'CN=Fixture') != audit
    with pytest.raises(ValueError, match='publisher or timestamp'):
        tool.executable_audit(tmp_path, 'CN=Wrong')
    signatures[tmp_path / 'LMDash.exe']['timestamp'] = ''
    with pytest.raises(ValueError, match='publisher or timestamp'):
        tool.executable_audit(tmp_path, 'CN=Fixture')


def test_installer_verification_checks_checksum_manifest_identity_and_installed_bytes(tmp_path, staged_ui):
    tool, stage, revision, inputs, _ = staged_ui
    identity = tool.build_identity('0.1.0', revision, PILOT | {'GITHUB_SHA': revision})
    files = tool.frontend(stage, revision, inputs)
    manifest = tool.build_manifest(identity, {'major': 10, 'minor': 0, 'build': 26100},
                                   {'fastapi': '0.165.0'}, files, {})
    binary = tmp_path / identity['installer']
    binary.write_bytes(b'fixture installer')
    install = tmp_path / 'install'
    payload = install / '_internal'
    payload.mkdir(parents=True)
    (payload / 'windows-build.json').write_bytes(tool.write_sidecars(binary, manifest))
    for name, content in files.items():
        path = payload / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)
    assert tool.verify_installer(binary, install) == manifest
    with pytest.raises(ValueError, match='source revision'):
        tool.verify_installer(binary, install, expected_revision='a' * 40)
    (payload / 'web/dist/assets/index-aBcD1234.js').write_bytes(b'bad JS')
    with pytest.raises(ValueError, match='UI hashes'):
        tool.verify_installer(binary, install)
    (payload / 'windows-build.json').write_bytes(b'{}\n')
    with pytest.raises(ValueError, match='embedded manifest'):
        tool.verify_installer(binary, install)
    binary.write_bytes(b'tampered installer')
    with pytest.raises(ValueError, match='Installer SHA-256 or filename'):
        tool.verify_installer(binary)


def test_packager_version_is_a_windows_build_group_only():
    import tomllib

    project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    assert 'pyinstaller' not in ' '.join(project['project']['dependencies']).lower()
    group = project['dependency-groups']['windows-build']
    assert group == [f"pyinstaller=={builder().PYINSTALLER}; sys_platform == 'win32'"]


def test_installer_is_app_only_with_shared_package_gate_and_scoped_replacement():
    import configparser

    recipe = ROOT / 'packaging/windows/LMDash.iss'
    assert recipe.is_file(), 'Inno recipe missing'
    text = recipe.read_text(encoding='utf-8')
    config = configparser.ConfigParser(interpolation=None)
    # The recipe uses ISPP substitutions, and files/entries have Pascal/ISS syntax.
    setup = text.split('[Setup]', 1)[1].split('\n[', 1)[0]
    config.read_string('[Setup]' + setup)
    assert config['Setup']['UninstallDisplayName'] == 'LMDash'
    assert r'Name: "{userprograms}\LMDash"' in text
    assert config['Setup']['PrivilegesRequired'] == 'lowest'
    assert config['Setup']['CloseApplications'] == config['Setup']['RestartApplications'] == 'no'
    assert config['Setup']['AppMutex'] == r'Global\LMDash.Windows.Running.v1'
    assert config['Setup']['MinVersion'] == '10.0.26100'
    assert config['Setup']['ArchitecturesAllowed'] == 'x64compatible and not arm64'
    assert r'Global\LMDash.Windows.PackageGate.v1' in text and 'CreateMutexW' in text
    assert '[Run]' not in text and '[UninstallRun]' not in text and '[UninstallDelete]' not in text
    delete = text.split('[InstallDelete]', 1)[1].split('\n[', 1)[0]
    assert [line for line in delete.splitlines() if line.startswith('Type: ')] == [
        r'Type: filesandordirs; Name: "{app}\_internal"',
    ]


def test_native_workflows_require_advanced_results():
    workflows = ROOT / '.github/workflows'
    source = (workflows / 'windows-source-smoke.yml').read_text(encoding='utf-8')
    release = (workflows / 'release-windows.yml').read_text(encoding='utf-8')
    for job in (source, release):
        assert 'tests/test_windows_workspace_gpu.py' in job
        assert 'tests/test_windows_dflash.py' in job and "'test_dflash_workspace_launch_binds_drafter_to_the_selected_device'" in job
        assert "'test_all_workspace_overrides_and_reset_match_basic_adapter'" in job
        assert 'not(skipped or failure or error)' in job
    for name in ('test_windows_workspace_browser_submission', 'test_workspace_trace_binds_native_submission_to_listener',
                 'test_native_imported_cpu_workspace_browser_switch_restore_stop'):
        assert f"'{name}'" in source
    for name in ('test_windows_frozen_workspace_inventory', 'test_exact_install_upgrade_reinstall_uninstall_and_real_frozen_cpu',
                 'test_fresh_candidate_profile_and_served_ui'):
        assert f"'{name}'" in release
    assert 'v0.1.5-beta.1' in release and 'd81e1be9298ae060fc22f0b171d46d9bf25e4b30' in release
    assert "50466464973" in release and "$attempt = '1'" in release
    assert '"LMDASH_BASELINE_ATTEMPT=$attempt"' in release


def test_upgrade_audit_separates_previous_cpu_pin_from_candidate():
    from lmdash.windows_starter_assets import ENGINE, ENGINE_DIR, _INSTALLED_ZIP_NAMES, _ZIP_MEMBERS
    from test_windows_package import engine_inventory

    current = engine_inventory(Path(ENGINE_DIR))
    assert current == {name: _ZIP_MEMBERS[name][1] for name in _INSTALLED_ZIP_NAMES}
    old = Path('llama-b12359-win-cpu-x64')
    previous = engine_inventory(old, baseline='b12359')
    assert previous.keys() == current.keys()
    assert previous['llama-server.exe'] == '38c5affb81c9a8f88f5538c7d11bc445e13bc46a2c6eda05694b8b31a8d45995'
    assert previous['llama-server.exe'] != current['llama-server.exe']
    assert engine_inventory(Path(ENGINE_DIR), baseline=ENGINE.revision) == current
    with pytest.raises(AssertionError):
        engine_inventory(old)
    with pytest.raises(AssertionError):
        engine_inventory(Path(ENGINE_DIR), baseline='b12359')
    with pytest.raises(AssertionError):
        engine_inventory(Path(ENGINE_DIR), baseline='unknown')


def test_windows_frozen_workspace_inventory(monkeypatch):
    # Execute the real spec against a controlled Analysis result, without installing PyInstaller.
    import runpy
    import sys
    from types import SimpleNamespace

    recipe = ROOT / 'packaging/windows/LMDash.spec'
    modules = {f'lmdash.{p.stem}' for p in (ROOT / 'lmdash').glob('windows_*.py')}
    modules.add('lmdash.integration_metadata')
    monkeypatch.setitem(sys.modules, 'PyInstaller.utils.hooks', SimpleNamespace(copy_metadata=lambda name: []))

    def freeze(names):
        def analysis(*args, **kwargs):
            assert not modules.intersection(kwargs['excludes'])
            return SimpleNamespace(pure=[(name, '', 'PYMODULE') for name in names], scripts=[], binaries=[], datas=[])
        runpy.run_path(str(recipe), init_globals=dict(SPECPATH=str(recipe.parent), Analysis=analysis,
                        PYZ=list, EXE=lambda *a, **k: None, COLLECT=lambda *a, **k: None))

    freeze(modules)
    for name in modules:
        with pytest.raises(ValueError, match='frozen'):
            freeze(modules - {name})
    for name in ('lmdash.supervisor', 'lmdash.runs', 'lmdash.services', 'fcntl'):
        with pytest.raises(ValueError, match='frozen'):
            freeze(modules | {name})


def test_freeze_recipe_builds_one_directory_without_optional_runtimes():
    recipe = ROOT / 'packaging/windows/LMDash.spec'
    assert recipe.is_file(), 'PyInstaller recipe missing'
    text = recipe.read_text(encoding='utf-8')
    assert 'exclude_binaries=True' in text and 'COLLECT(' in text and 'console=False' in text
    assert "'uvicorn.protocols.http.h11_impl'" in text and "'pydantic_core._pydantic_core'" in text
    assert "'windows-build.json'" in text


def test_uninstall_checks_links_before_deleting_program_files():
    text = (ROOT / 'packaging/windows/LMDash.iss').read_text(encoding='utf-8')
    uninstall = text.split('function InitializeUninstall: Boolean;', 1)[1].split('\nend;', 1)[0]
    assert uninstall.index('ReservePackageGate') < uninstall.index('SafePath(PrivateDir)')
    assert 'CheckPrivateTree(PrivateDir)' in uninstall


def test_wheel_review_inventory_matches_pypi_lock():
    tool = builder()
    pins = tool.locked_wheels((ROOT / 'uv.lock').read_bytes())
    assert pins['pyinstaller'] == tool.PYINSTALLER
    assert {'pydantic-core', 'uvicorn', 'fastapi'} <= tool.RUNTIME_WHEELS <= set(pins)
    assert set(pins).isdisjoint({'pytest', 'httpx2', 'colorama'})
    with pytest.raises(ValueError, match='official PyPI'):
        tool.locked_wheels((ROOT / 'uv.lock').read_bytes().replace(b'https://pypi.org/simple', b'https://example.org'))
