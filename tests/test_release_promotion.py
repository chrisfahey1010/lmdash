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
