"""Both package entry points must require a build bound to clean Git inputs."""

import json
import os
import shutil
import subprocess
import sys

import pytest

from release_fixtures import NODE_VERSION, PROJECT_VERSION, candidate_source, commit, git, output_hashes, synthetic_stage

TAG = f'v{PROJECT_VERSION}-ci.0.104'


def cli(source, script, *args, env=None):
    return subprocess.run([sys.executable, '-I', '-B', '-S', source / 'packaging' / script, *args],
                          cwd=source, env=env, text=True, capture_output=True, timeout=90)


@pytest.mark.parametrize('builder', ['build_release.py', 'build_deb.py'])
@pytest.mark.parametrize(('defect', 'message'), [
    ('ignored stale dist', '--web-build'),
    ('missing stamp', 'provenance.json'),
    ('malformed stamp', 'Invalid frontend provenance record'),
    ('wrong revision', 'revision differs'),
    ('changed JS', 'output hashes differ'),
    ('changed lock', 'differs from Git HEAD'),
    ('changed root config', 'differs from Git HEAD'),
    ('wrong input stamp', 'input hashes differ'),
    ('relative stage', 'absolute path'),
    ('extra stage entry', 'Unapproved entries in frontend stage'),
    ('unverified export', 'Git checkout root'),
    ('export with caller revision', 'unrecognized arguments: --revision'),
])
def test_builders_reject_missing_or_mismatched_provenance(tmp_path, builder, defect, message):
    source = candidate_source(tmp_path / 'source')
    stage = synthetic_stage(source, tmp_path / 'web')
    stamp = stage / 'provenance.json'
    args = ['--web-build', stage]
    if defect == 'ignored stale dist':
        shutil.copytree(stage / 'dist', source / 'web/dist')
        (source / 'web/dist/assets/index-abcDEF01.js').write_text('stale valid-looking bundle')
        assert git(source, 'status', '--porcelain') == ''
        args = []
    elif defect == 'missing stamp':
        stamp.unlink()
    elif defect == 'malformed stamp':
        stamp.write_text('{')
    elif defect == 'wrong revision':
        # Another real clean commit whose build inherited the old frontend inputs.
        (source / 'README.md').write_text('second commit')
        commit(source)
    elif defect == 'changed JS':
        (stage / 'dist/assets/index-abcDEF01.js').write_text('tampered bundle')
    elif defect == 'changed lock':
        (source / 'web/package-lock.json').write_text('{}')
    elif defect == 'changed root config':
        # Git status alone can be fooled by an index hint; the bytes must match HEAD.
        git(source, 'update-index', '--assume-unchanged', 'frontend-config.txt')
        (source / 'frontend-config.txt').write_text('local root input')
        assert git(source, 'status', '--porcelain') == ''
    elif defect == 'wrong input stamp':
        record = json.loads(stamp.read_text())
        del record['inputs']['frontend-config.txt']
        stamp.write_text(json.dumps(record))
    elif defect == 'relative stage':
        args = ['--web-build', '../web']
    elif defect == 'extra stage entry':
        (stage / 'stray').touch()
    elif defect.startswith(('unverified export', 'export with')):
        revision = git(source, 'rev-parse', 'HEAD')
        shutil.rmtree(source / '.git')
        if defect == 'export with caller revision':
            args = ['--revision', revision, *args]
    output = tmp_path / 'out'
    # For the stale-dist RED on old .deb builders, don't reach a PyPI fetch.
    env = {**os.environ, 'PATH': '/usr/bin:/bin'} if defect == 'ignored stale dist' else None
    result = cli(source, builder, '--tag', TAG, '--output-dir', output, *args, env=env)
    assert result.returncode != 0, result.stdout
    assert message in result.stderr, result.stderr
    assert not output.exists()


@pytest.fixture
def fresh_web(tmp_path):
    require_pinned_node()
    source = candidate_source(tmp_path / 'source')
    old = synthetic_stage(source, tmp_path / 'old build')
    shutil.copytree(old / 'dist', source / 'web/dist')
    (source / 'web/dist/assets/index-abcDEF01.js').write_text('stale checkout bundle')
    (source / 'web/.env.local').write_text('VITE_LOCAL=must-not-build')
    (source / 'web/node_modules').mkdir()
    (source / 'web/node_modules/untracked').touch()
    stage = tmp_path / 'fresh build'
    result = cli(source, 'build_web.py', '--offline', '--output-dir', stage)
    assert result.returncode == 0, result.stderr
    return source, stage


def test_fresh_web_build_uses_committed_inputs_and_not_ignored_checkout_files(fresh_web):
    source, stage = fresh_web
    stamp = json.loads((stage / 'provenance.json').read_text())
    assert set(p.name for p in stage.iterdir()) == {'dist', 'provenance.json'}
    assert stamp['source_revision'] == git(source, 'rev-parse', 'HEAD')
    assert stamp['node_version'] == NODE_VERSION
    assert set(stamp['inputs']) == set(git(source, 'ls-files').splitlines())
    assert stamp['outputs'] == output_hashes(stage / 'dist')
    assert (stage / 'dist/assets/index-abcDEF01.js').read_bytes() == (source / 'frontend-config.txt').read_bytes()
    assert (source / 'web/dist/assets/index-abcDEF01.js').read_text() == 'stale checkout bundle'


def test_frontend_build_refuses_nonempty_destination(fresh_web):
    source, stage = fresh_web
    stamp = (stage / 'provenance.json').read_bytes()
    result = cli(source, 'build_web.py', '--output-dir', stage)
    assert result.returncode != 0 and 'already exists' in result.stderr
    assert (stage / 'provenance.json').read_bytes() == stamp


def test_frontend_build_rejects_dirty_root_input_without_output(tmp_path):
    source = candidate_source(tmp_path / 'source')
    (source / 'frontend-config.txt').write_text('dirty')
    output = tmp_path / 'web'
    result = cli(source, 'build_web.py', '--output-dir', output)
    assert result.returncode != 0 and 'differs from Git HEAD' in result.stderr
    assert not output.exists()


def test_frontend_build_refuses_a_tracked_dist(tmp_path):
    source = candidate_source(tmp_path / 'source')
    old = synthetic_stage(source, tmp_path / 'old')
    shutil.copytree(old / 'dist', source / 'web/dist')
    git(source, 'add', '-f', 'web/dist')
    commit(source)
    output = tmp_path / 'web'
    result = cli(source, 'build_web.py', '--output-dir', output)
    assert result.returncode != 0 and 'Generated frontend path is tracked' in result.stderr
    assert not output.exists()


def test_fresh_build_preserves_committed_executable_mode(tmp_path):
    require_pinned_node()
    source = candidate_source(tmp_path / 'source')
    helper = source / 'web/prebuild.sh'
    helper.write_text('#!/bin/sh\nexec node build.cjs\n')
    helper.chmod(0o755)
    git(source, 'add', 'web/prebuild.sh')
    manifest = source / 'web/package.json'
    manifest.write_text(manifest.read_text().replace('node build.cjs', './prebuild.sh'))
    commit(source)
    stage = tmp_path / 'web'
    result = cli(source, 'build_web.py', '--offline', '--output-dir', stage)
    assert result.returncode == 0, result.stderr
    assert (stage / 'dist/index.html').is_file()


def require_pinned_node():
    node = shutil.which('node')
    if not node or not shutil.which('npm') or subprocess.check_output([node, '--version'], text=True).strip() != f'v{NODE_VERSION}':
        pytest.skip(f'Run with Node {NODE_VERSION} and npm to exercise the real locked frontend driver')


def test_frontend_build_rejects_partial_lock_without_output(tmp_path):
    source = candidate_source(tmp_path / 'source')
    (source / 'web/package-lock.json').write_text('{}')
    commit(source)
    output = tmp_path / 'web'
    result = cli(source, 'build_web.py', '--output-dir', output)
    assert result.returncode != 0 and 'Expected npm v3 lockfile' in result.stderr
    assert not output.exists()
