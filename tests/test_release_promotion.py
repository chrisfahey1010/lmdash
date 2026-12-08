"""Read-only promotion rehearsal; refs and releases here are local fixtures."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from release_fixtures import commit, git

GUARD = Path(__file__).resolve().parents[1] / 'packaging/check_release_tag.py'
TAG = 'v0.1.0-rc.7'
DEB = f'lmdash-{TAG}-ubuntu24.04-amd64.deb'
TARBALL = f'lmdash-{TAG}-linux-x86_64.tar.gz'
PRIMARY = [DEB, DEB + '.sha256', DEB + '.manifest.json']
FALLBACK = [TARBALL, TARBALL + '.sha256', TARBALL + '.manifest.json']
SETUP = f'lmdash-{TAG}-windows11-x64-setup.exe'
WINDOWS = [SETUP, SETUP + '.sha256', SETUP + '.manifest.json']
REPO = 'chrisfahey1010/lmdash'
COMMIT = 'a' * 40


def cli(*args):
    return subprocess.run([sys.executable, '-I', '-B', '-S', GUARD, *args], capture_output=True, text=True, timeout=10)


def checked(*args):
    process = cli(*args)
    assert process.returncode == 0, process.stderr
    return process.stdout.strip()


@pytest.fixture
def remote(tmp_path):
    work = tmp_path / 'tree'
    work.mkdir()
    git(work, 'init', '-q')
    (work / 'reviewed').write_text('first exact commit\n')
    git(work, 'add', 'reviewed')
    first = commit(work)
    (work / 'reviewed').write_text('different commit\n')
    second = commit(work)
    bare = tmp_path / 'remote.git'
    git(tmp_path, 'clone', '-q', '--bare', str(work), str(bare))
    # Annotated tags need a tagger even on a runner without a Git identity.
    git(bare, 'config', '--local', 'user.name', 'Test')
    git(bare, 'config', '--local', 'user.email', 'test@example.invalid')
    git(bare, 'config', '--local', 'tag.gpgSign', 'false')
    return bare, first, second


@pytest.mark.parametrize('annotated', [False, True], ids=['lightweight', 'annotated'])
def test_reads_exact_remote_tag_and_rejects_a_move_between_gates(remote, annotated):
    bare, first, second = remote
    # A nearby ref must not match the missing exact tag.
    git(bare, 'tag', TAG + '.1', first)
    args = ('tag', '--remote', bare, '--tag', TAG, '--commit', first)
    assert 'exact tag' in cli(*args).stderr
    kind = ['-a', '-m', 'Reviewed'] if annotated else []
    git(bare, 'tag', *kind, TAG, first)
    assert checked(*args) == first
    git(bare, 'tag', '-f', *kind, TAG, second)
    moved = cli(*args)
    assert moved.returncode and 'expected commit' in moved.stderr


@pytest.mark.parametrize(('tag', 'commit_sha'), [
    ('v0.1.0-ci.8.1', COMMIT), ('v0.1.0-rc-1', COMMIT), (TAG + '\n', COMMIT),
    ('0.1.0-rc.7', COMMIT), (TAG, 'a' * 39), (TAG, 'A' * 40),
])
def test_rejects_malformed_or_ci_identifiers_before_reading_remote(tmp_path, tag, commit_sha):
    result = cli('tag', '--remote', tmp_path / 'absent', '--tag', tag, '--commit', commit_sha)
    assert result.returncode
    assert 'tag syntax' in result.stderr or 'full lowercase' in result.stderr


@pytest.mark.parametrize('rows', [
    ['{sha}\t{ref}', '{sha}\t{ref}'],
    ['{sha}\t{ref}^{{}}'],
    ['{sha}\t{ref}', '{sha}\t{ref}^{{}}', '{sha}\t{ref}^{{}}'],
    ['{sha}\t{ref}', '{sha}\trefs/heads/main'],
    ['{sha}\t{ref} extra'],
    ['truncated\t{ref}'],
])
def test_rejects_ambiguous_or_malformed_ref_readback(rows):
    parse = runpy.run_path(str(GUARD))['resolve_tag']
    output = '\n'.join(row.format(sha=COMMIT, ref=f'refs/tags/{TAG}') for row in rows) + '\n'
    with pytest.raises(ValueError, match='ref|exact tag'):
        parse(output, TAG)


def test_unreadable_remote_ref_is_not_accepted(tmp_path):
    result = cli('tag', '--remote', tmp_path / 'absent', '--tag', TAG, '--commit', COMMIT)
    assert result.returncode and 'read remote' in result.stderr


def test_ci_inventory_is_not_the_default_publication_list():
    args = ('assets', '--tag', TAG, '--commit', COMMIT)
    assert checked(*args).splitlines() == PRIMARY
    assert checked(*args, '--ci').splitlines() == PRIMARY + FALLBACK


def test_optional_tarball_requires_matching_guest_record_and_exact_files(tmp_path):
    path = tmp_path / 'guest.json'
    payload = {}
    for name in FALLBACK:
        (tmp_path / name).write_text(name)
        payload[name] = hashlib.sha256(name.encode()).hexdigest()
    args = ('assets', '--tag', TAG, '--commit', COMMIT, '--tarball-record', path,
            '--qualified-dir', tmp_path, '--run-id', '1234', '--run-attempt', '2')
    assert cli(*args).returncode
    record = dict(tag=TAG, source_revision=COMMIT, run_id=1234, run_attempt=2, guest='Ubuntu 24.04 amd64',
                  evidence='Fresh guest: user install, Open, serve, uninstall; profile retained.', sha256=payload)
    path.write_text(json.dumps(record))
    assert checked(*args).splitlines() == PRIMARY + FALLBACK
    path.write_text(json.dumps({**record, 'run_attempt': 1}))
    assert 'guest record' in cli(*args).stderr
    path.write_text(json.dumps(record))
    (tmp_path / TARBALL).write_text('a later rebuild')
    assert 'guest record' in cli(*args).stderr


@pytest.mark.parametrize('state', ['draft', 'published'])
def test_reads_exact_release_state_and_asset_scope(state, tmp_path):
    data = tmp_path / 'response.json'
    entries = [{'name': name, 'state': 'uploaded',
                'browser_download_url': f'https://github.com/{REPO}/releases/download/{TAG}/{name}'} for name in PRIMARY]
    valid = dict(id=27, tag_name=TAG, draft=state == 'draft', prerelease=True, assets=list(reversed(entries)))
    args = ('release', '--tag', TAG, '--commit', COMMIT, '--repo', REPO, '--state', state, '--json', data,
            '--expect-id', '27', '--assets', *PRIMARY)
    data.write_text(json.dumps(valid))
    assert checked(*args) == '27'
    for drift in ({'id': 28}, {'tag_name': TAG + '.1'}, {'draft': state != 'draft'}, {'prerelease': False},
                  {'assets': entries[:2]}, {'assets': [*entries, entries[0]]},
                  {'assets': [*entries, {'name': FALLBACK[0]}]},
                  {'assets': [{**entries[0], 'state': 'processing'}, *entries[1:]]},
                  {'assets': [{**entries[0], 'browser_download_url': 'https://example.org/other'}, *entries[1:]]}):
        data.write_text(json.dumps({**valid, **drift}))
        assert cli(*args).returncode, drift


@pytest.fixture
def windows_candidate(tmp_path, request):
    tag = getattr(request, 'param', TAG)
    setup = f'lmdash-{tag}-windows11-x64-setup.exe'
    names = [setup, f'{setup}.sha256', f'{setup}.manifest.json']
    retained = tmp_path / 'retained'
    retained.mkdir()
    paths = {name: retained / name for name in names}
    paths[setup].write_bytes(b'fixture installer, not an actual PE')
    paths[names[1]].write_text(f'{hashlib.sha256(paths[setup].read_bytes()).hexdigest()}  {setup}\n')
    signing = dict(status='authenticode', publisher='CN=LMDash Fixture')
    manifest = dict(schema_version=1, tag=tag, build_label=tag, release_tag=tag, source_revision=COMMIT,
                    project_version=tag[1:].partition('-')[0], run_id='2480', run_attempt='2',
                    platform='windows11-x64', arch='x64', installer=setup, signing=signing)
    paths[names[2]].write_text(json.dumps(manifest))

    def qualification(**changes):
        test = dict(tester='Fixture tester', device='Clean VM', windows_build='26200.9974', arch='x64',
                    browser='Edge', protection_prompt='Expected verified publisher', evidence='Fixture pass', result='passed')
        return dict(schema_version=1, tag=tag, source_revision=COMMIT, run_id=2480, run_attempt=2,
                    platform='windows11-x64', arch='x64', signing=signing,
                    tests={'clean': test, 'laptop': {**test, 'device': 'Physical laptop'}},
                    sha256={name: hashlib.sha256(p.read_bytes()).hexdigest() for name, p in paths.items()}) | changes

    record = tmp_path / 'qualification.json'
    record.write_text(json.dumps(qualification()))
    run = tmp_path / 'run-attempt.json'
    run.write_text(json.dumps(dict(id=2480, run_attempt=2, head_branch=tag, head_sha=COMMIT, event='push',
                                  status='completed', conclusion='success', path='.github/workflows/release-windows.yml',
                                  head_repository={'full_name': REPO})))
    evidence = ('--windows-record', record, '--windows-run-json', run, '--windows-dir', retained,
                '--windows-run-id', '2480', '--windows-run-attempt', '2')
    return qualification, manifest, paths, record, run, evidence


BETA_TAG = 'v0.1.1-beta.1'
BETA_FLAG = '--allow-unsigned-windows-beta'
BETA_NOTICE = ('**Windows 11 x64: unsigned beta.** Windows may warn or block this installer. '
               'If Windows blocks it, stop. Do not turn off Windows protections.')


@pytest.mark.parametrize('windows_candidate', [BETA_TAG], indirect=True)
def test_unsigned_beta_needs_explicit_opt_in_and_exact_clean_browser_evidence(windows_candidate):
    qualification, manifest, paths, record, run, evidence = windows_candidate
    options = ('assets', '--tag', BETA_TAG, '--commit', COMMIT, *evidence)
    clean = qualification()['tests']['clean'] | dict(browser_download=True, normal_protections=True)
    paths[manifest['installer'] + '.manifest.json'].write_text(json.dumps(manifest | {'signing': 'unsigned'}))
    unsigned = qualification(signing='unsigned', tests={'clean': clean})
    record.write_text(json.dumps(unsigned))
    assert 'requires a verified Authenticode publisher' in cli(*options).stderr
    assert checked(*options, BETA_FLAG).splitlines() == [name.replace(TAG, BETA_TAG) for name in PRIMARY] + list(paths)
    for change in ({'browser_download': False}, {'normal_protections': False}, {'result': 'blocked'}, {'windows_build': 'unknown'}):
        record.write_text(json.dumps(unsigned | {'tests': {'clean': clean | change}}))
        assert cli(*options, BETA_FLAG).returncode == 1
    for change in ({'tests': {}}, {'sha256': {}}, {'signing': manifest['signing']}):
        record.write_text(json.dumps(unsigned | change))
        assert cli(*options, BETA_FLAG).returncode == 1
    record.write_text(json.dumps(unsigned))
    assert cli(*options, BETA_FLAG, '--ci').returncode == 1
    run.write_text(json.dumps(json.loads(run.read_text()) | {'event': 'workflow_dispatch'}))
    assert cli(*options, BETA_FLAG).returncode == 1


def test_unsigned_beta_rejects_a_non_beta_tag_or_missing_windows_evidence(windows_candidate):
    _, _, _, _, _, evidence = windows_candidate
    options = ('assets', '--tag', TAG, '--commit', COMMIT)
    assert 'beta.N tag' in cli(*options, *evidence, BETA_FLAG).stderr
    result = cli('assets', '--tag', BETA_TAG, '--commit', COMMIT, BETA_FLAG)
    assert result.returncode == 1 and 'qualification record' in result.stderr


@pytest.mark.parametrize('windows_candidate', [BETA_TAG], indirect=True)
@pytest.mark.parametrize('state', ['draft', 'published'])
def test_unsigned_beta_release_requires_an_explicit_notice(tmp_path, windows_candidate, state):
    qualification, manifest, paths, record, _, evidence = windows_candidate
    paths[manifest['installer'] + '.manifest.json'].write_text(json.dumps(manifest | {'signing': 'unsigned'}))
    clean = qualification()['tests']['clean'] | dict(browser_download=True, normal_protections=True)
    record.write_text(json.dumps(qualification(signing='unsigned', tests={'clean': clean})))
    response = tmp_path / 'release.json'
    names = [name.replace(TAG, BETA_TAG) for name in PRIMARY] + list(paths)
    entries: list[dict[str, object]] = [
        dict(name=name, state='uploaded', browser_download_url=f'https://github.com/{REPO}/releases/download/{BETA_TAG}/{name}')
        for name in names
    ]
    for entry in entries[-3:]:
        data = paths[str(entry['name'])].read_bytes()
        entry.update(size=len(data), digest='sha256:' + hashlib.sha256(data).hexdigest())
    release = dict(id=42, tag_name=BETA_TAG, draft=state == 'draft', prerelease=True, assets=entries)
    args = ('release', '--tag', BETA_TAG, '--commit', COMMIT, '--repo', REPO, '--state', state, '--json', response,
            '--expect-id', '42', *evidence, BETA_FLAG, '--assets', *names)
    response.write_text(json.dumps(release | {'body': 'Windows installer release'}))
    assert 'unsigned-beta notice' in cli(*args).stderr
    response.write_text(json.dumps(release | {'body': '<!--\n' + BETA_NOTICE + '\n-->'}))
    assert 'unsigned-beta notice' in cli(*args).stderr
    response.write_text(json.dumps(release | {'body': BETA_NOTICE + '\n\nRelease notes'}))
    assert checked(*args) == '42'


def test_windows_is_opt_in_and_requires_signed_tag_qualification(windows_candidate):
    _, _, _, _, _, evidence = windows_candidate
    args = ('assets', '--tag', TAG, '--commit', COMMIT)
    assert checked(*args) == '\n'.join(PRIMARY)
    assert checked(*args, *evidence).splitlines() == PRIMARY + WINDOWS
    assert cli(*args, '--ci', *evidence).returncode


@pytest.mark.parametrize(('layer', 'changes'), [
    ('record', {'tag': TAG + '.1'}), ('record', {'source_revision': 'b' * 40}),
    ('record', {'run_id': 2481}), ('record', {'run_attempt': 1}), ('record', {'arch': 'arm64'}),
    ('record', {'tests': {}}), ('record', {'signing': 'unsigned'}),
    ('manifest', {'release_tag': None}), ('manifest', {'build_label': 'v0.1.0-ci.2480.2'}),
    ('manifest', {'run_attempt': '1'}), ('manifest', {'project_version': '0.1.1'}),
    ('manifest', {'arch': 'arm64'}), ('manifest', {'signing': 'unsigned'}),
    ('manifest', {'signing': {'status': 'authenticode', 'publisher': 'CN=Wrong'}}),
    ('run', {'head_branch': 'main'}), ('run', {'head_sha': 'b' * 40}), ('run', {'run_attempt': 1}),
    ('run', {'event': 'workflow_dispatch'}), ('run', {'conclusion': 'failure'}),
    ('run', {'path': '.github/workflows/release.yml'}), ('run', {'head_repository': {'full_name': 'fork/lmdash'}}),
])
def test_windows_rejects_mismatched_qualification_provenance(windows_candidate, layer, changes):
    qualification, manifest, paths, record, run, evidence = windows_candidate
    if layer == 'manifest':
        paths[WINDOWS[2]].write_text(json.dumps(manifest | changes))
        record.write_text(json.dumps(qualification()))  # Valid hashes must not mask bad provenance.
    elif layer == 'run':
        run.write_text(json.dumps(json.loads(run.read_text()) | changes))
    else:
        record.write_text(json.dumps(qualification(**changes)))
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *evidence)
    assert result.returncode == 1 and not result.stdout


def test_windows_rejects_rebuilt_exe_or_incorrect_checksum_even_with_matching_record(windows_candidate):
    qualification, _, paths, record, _, evidence = windows_candidate
    args = ('assets', '--tag', TAG, '--commit', COMMIT, *evidence)
    paths[SETUP].write_bytes(b'a later rebuild')
    assert 'hashes' in cli(*args).stderr
    record.write_text(json.dumps(qualification()))
    assert 'checksum' in cli(*args).stderr


@pytest.mark.parametrize('state', ['draft', 'published'])
def test_mixed_release_requires_qualification_and_exact_inventory(tmp_path, windows_candidate, state):
    _, _, paths, _, _, evidence = windows_candidate
    response = tmp_path / 'release.json'
    names = PRIMARY + WINDOWS
    slug = 'untagged-0123456789abcdef' if state == 'draft' else TAG
    entries: list[dict[str, object]] = [dict(name=name, state='uploaded',
                    browser_download_url=f'https://github.com/{REPO}/releases/download/{slug}/{name}')
               for name in names]
    for entry in entries[-3:]:
        data = paths[str(entry['name'])].read_bytes()
        entry.update(size=len(data), digest='sha256:' + hashlib.sha256(data).hexdigest())
    release = dict(id=41, tag_name=TAG, draft=state == 'draft', prerelease=True, assets=entries,
                   html_url=f'https://github.com/{REPO}/releases/tag/{slug}',
                   url=f'https://api.github.com/repos/{REPO}/releases/41')
    args = ('release', '--tag', TAG, '--commit', COMMIT, '--repo', REPO, '--state', state, '--json', response,
            '--expect-id', '41', '--assets', *names)
    response.write_text(json.dumps(release))
    assert cli(*args).returncode
    assert checked(*args, *evidence) == '41'
    for assets in ([*entries, entries[-1]], [*entries, {'name': 'extra.exe'}], entries[:-1],
                   [*entries[:-1], entries[-1] | {'digest': 'sha256:' + 'b' * 64}],
                   [*entries[:-1], entries[-1] | {'browser_download_url':
                       f'https://github.com/{REPO}/releases/download/untagged-deadbeef/{WINDOWS[-1]}'}]):
        response.write_text(json.dumps(release | {'assets': assets}))
        assert cli(*args, *evidence).returncode == 1
