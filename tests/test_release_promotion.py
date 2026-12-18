"""Read-only promotion rehearsal; refs and releases here are local fixtures."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
from zipfile import ZipFile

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


@pytest.mark.parametrize('command', ['assets', 'release'])
def test_paired_intent_fails_closed_without_evidence(command, tmp_path):
    args = (command, '--tag', TAG, '--commit', COMMIT)
    if command == 'release':
        args += ('--repo', REPO, '--state', 'draft', '--json', tmp_path / 'release.json', '--assets', *PRIMARY)
    result = cli(*args, '--paired-release')
    assert result.returncode == 1 and not result.stdout
    assert 'Paired release requires' in result.stderr


def test_paired_options_cannot_silently_fall_back_to_independent_inventory(tmp_path):
    args = ('assets', '--tag', TAG, '--commit', COMMIT)
    result = cli(*args, '--paired-record', tmp_path / 'pair.json')
    assert result.returncode == 1 and not result.stdout
    assert 'require --paired-release' in result.stderr
    result = cli(*args, '--paired-release', '--ci')
    assert result.returncode == 1 and not result.stdout
    assert 'cannot use --ci' in result.stderr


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


def write_json(path, payload):
    path.write_text(json.dumps(payload))
    return path


@pytest.fixture
def paired_candidate(tmp_path, windows_candidate):
    windows_qualification, win_manifest, windows_paths, win_record, win_run, win_options = windows_candidate
    ui = {name: hashlib.sha256(name.encode()).hexdigest() for name in
          ('web/dist/index.html', 'web/dist/mark.svg', 'web/dist/assets/index-abcDEF01.js',
           'web/dist/assets/index-abcDEF02.css')}
    write_json(windows_paths[WINDOWS[2]], win_manifest | {'files': ui})
    write_json(win_record, windows_qualification())
    retained = tmp_path / 'linux'
    retained.mkdir()
    linux_paths = {name: retained / name for name in PRIMARY + FALLBACK}
    linux_paths[DEB].write_bytes(b'fixture .deb, not a real package')
    linux_paths[PRIMARY[1]].write_text(f'{hashlib.sha256(linux_paths[DEB].read_bytes()).hexdigest()}  {DEB}\n')
    write_json(linux_paths[PRIMARY[2]], dict(schema_version=1, tag=TAG, source_revision=COMMIT,
                                             platform='ubuntu24.04-amd64',
                                             files={'usr/lib/lmdash/' + name: digest for name, digest in ui.items()}))
    for name in FALLBACK:
        linux_paths[name].write_text(name)
    linux_run = write_json(tmp_path / 'linux-run.json', dict(id=2477, run_attempt=1, head_branch=TAG,
                           head_sha=COMMIT, event='push', status='completed', conclusion='success',
                           path='.github/workflows/release.yml', head_repository={'full_name': REPO}))

    def artifact(platform, label, run_file, paths, primary, artifact_id):
        run = json.loads(run_file.read_text())
        archive = tmp_path / f'{platform}-artifact.zip'
        with ZipFile(archive, 'w') as zf:
            for name, path in paths.items():
                zf.write(path, name)
        digest = 'sha256:' + hashlib.sha256(archive.read_bytes()).hexdigest()
        metadata = write_json(tmp_path / f'{platform}-artifact.json', dict(
            id=artifact_id, name=f'lmdash-{TAG}-{label}-run-{run["id"]}-attempt-{run["run_attempt"]}',
            expired=False, digest=digest, size_in_bytes=archive.stat().st_size,
            workflow_run=dict(id=run['id'], head_sha=COMMIT, head_branch=TAG)))
        record = dict(run_id=run['id'], run_attempt=run['run_attempt'], artifact_id=artifact_id, installed_ui=ui.copy(),
                      artifact_digest=digest, sha256={name: hashlib.sha256(paths[name].read_bytes()).hexdigest()
                                                      for name in primary})
        record['installed_manifest_sha256'] = record['sha256'][primary[2]]
        record['modes'] = {}
        for mode, models in (('starter', ['a']), ('workspace_cpu', ['b', 'c']), ('workspace_gpu', ['b', 'c'])):
            gpu = mode == 'workspace_gpu'
            model_proofs = [dict(sha256=key * 64, context=2048, completion=True,
                                 result='passed', evidence=f'fixture {key} completion') for key in models]
            proof = dict(kind=mode, source='physical-gpu-desktop' if gpu else 'clean-desktop', result='passed',
                         gpu_layers='all' if gpu else '0',
                         tag=TAG, source_revision=COMMIT, run_id=run['id'], run_attempt=run['run_attempt'],
                         artifact_digest=digest,
                         installer_sha256=record['sha256'][primary[0]], engine_build='llama.cpp fixture',
                         engine_sha256={'starter': 'd', 'workspace_cpu': 'd', 'workspace_gpu': 'e'}[mode] * 64,
                         evidence=f'fixture {platform}/{mode} run record', tester='Fixture tester',
                         os_build='Fixture OS', models=model_proofs)
            if gpu:
                proof.update(backend='vulkan', device='Fixture physical device', driver='Fixture driver')
                for model in model_proofs:
                    model.update(offloaded_layers=8, total_layers=8, model_buffer_bytes=2048,
                                 owned_process_activity=True, gpu_evidence='fixture PID-matched startup and activity')
            record['modes'][mode] = proof
        record['advanced'] = {}
        for mode in ('workspace_cpu', 'workspace_gpu'):
            proof = record['modes'][mode]
            advanced = {k: v for k, v in proof.items() if k not in ('models', 'evidence', 'gpu_layers')}
            def passed(**facts):
                return dict(result='passed', completion=True, cleanup=True, evidence=f'fixture {platform}/{mode} walkthrough', **facts)
            cases = dict(preset=passed(restart=True, upgrade=True, save_without_switch=True),
                         settings=passed(argv=True, effective_settings=True),
                         recovery=passed(restore=True, foreign_untouched=True),
                         mtp=passed(draft_tokens=12, off_draft_tokens=0, no_tensor_denied=True, unverified_denied=True),
                         effort=passed(default_applied=True, client_override=True),
                         vision=passed(distinct_images=True, detached_rejected=True),
                         mtp_vision=passed(draft_tokens=4, image_correct=True))
            if mode == 'workspace_gpu':
                cases['custom'] = passed(requested_layers=3, offloaded_layers=3, total_layers=8,
                                         model_buffer_bytes=2048, owned_process_activity=True,
                                         runtime_label=True, gpu_evidence='fixture PID and buffer')
            advanced.update(model_sha256='b' * 64, screenshot='fixture expanded workspace', cases=cases,
                            mtp_sha256='ac7c9d7a1b3e3695bb3bd50f8ceaa97f9c93e99ccc3d3d1a620301b6dd6d3d86',
                            projector_sha256='ea8519d0c6240e465a0265d6912f73d750a17ca7d42150281b778b8b59f05798',
                            effort_sha256='1bce504dfecd84153666928a41d8a66706f0158d3a317bc5196b72819d7dc529')
            record['advanced'][mode] = advanced
        return metadata, archive, record

    linux_meta, linux_zip, linux_record = artifact('linux', 'linux-amd64', linux_run, linux_paths, PRIMARY, 110)
    win_meta, win_zip, win_record = artifact('windows', 'windows11-x64', win_run, windows_paths, WINDOWS, 111)
    frontend = write_json(tmp_path / 'provenance.json', dict(schema_version=1, source_revision=COMMIT,
                          node_version='22.23.4', inputs={'web/package-lock.json': 'a' * 64}, outputs=ui))
    payload = dict(schema_version=1, kind='paired-workspace-release', tag=TAG, source_revision=COMMIT,
                   frontend_provenance_sha256=hashlib.sha256(frontend.read_bytes()).hexdigest(),
                   platforms={'ubuntu24.04-amd64': linux_record, 'windows11-x64': win_record})
    pair = write_json(tmp_path / 'pair.json', payload)
    options = ('--paired-release', '--paired-record', pair, '--frontend-provenance', frontend, '--qualified-dir', retained,
               '--run-id', '2477', '--run-attempt', '1', '--linux-run-json', linux_run,
               '--linux-artifact-json', linux_meta, '--linux-artifact-zip', linux_zip,
               '--windows-artifact-json', win_meta, '--windows-artifact-zip', win_zip, *win_options)
    return payload, pair, options, linux_paths | windows_paths


def test_paired_rejects_missing_advanced_proof(paired_candidate):
    payload, pair, options, _ = paired_candidate
    payload['platforms']['windows11-x64'].pop('advanced', None)
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'windows11-x64 advanced' in result.stderr


@pytest.mark.parametrize(('field', 'value'), [
    ('result', 'skipped'), ('result', 'failed'), ('kind', 'workspace_cpu'), ('source', 'hosted-runner'),
    ('engine_build', 'another pin'), ('engine_sha256', '0' * 64), ('installer_sha256', '1' * 64),
    ('source_revision', 'b' * 40), ('artifact_digest', 'sha256:' + '0' * 64), ('tag', TAG + '.1'),
    ('run_id', 0), ('run_attempt', True), ('os_build', 'other'), ('backend', 'cuda'),
    ('driver', 'updated'), ('device', 'other'), ('model_sha256', 'c' * 64), ('screenshot', ' '),
    ('mtp_sha256', 'a' * 64), ('projector_sha256', 'd' * 64), ('effort_sha256', 'c' * 64),
])
def test_paired_rejects_wrong_advanced_identity(paired_candidate, field, value):
    payload, pair, options, _ = paired_candidate
    payload['platforms']['windows11-x64']['advanced']['workspace_gpu'][field] = value
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout and 'advanced' in result.stderr


@pytest.mark.parametrize(('case', 'field', 'value'), [
    ('preset', None, None), ('settings', 'result', 'failed'), ('effort', 'result', 'skipped'),
    ('recovery', 'foreign_untouched', False), ('preset', 'restart', 1), ('preset', 'upgrade', False),
    ('mtp', 'draft_tokens', True), ('mtp', 'off_draft_tokens', False), ('mtp', 'unverified_denied', False),
    ('vision', 'detached_rejected', False), ('vision', 'completion', False), ('vision', 'evidence', ' '),
    ('mtp_vision', 'draft_tokens', 0), ('mtp_vision', 'image_correct', False), ('effort', 'client_override', False),
    ('custom', None, None), ('custom', 'cleanup', False), ('custom', 'result', 'skipped'),
    ('custom', 'requested_layers', 4), ('custom', 'total_layers', 3), ('custom', 'total_layers', 9),
    ('custom', 'offloaded_layers', True), ('custom', 'model_buffer_bytes', 0),
    ('custom', 'owned_process_activity', False), ('custom', 'gpu_evidence', ''),
    ('custom', 'device', 'different device'), ('mtp', 'engine_sha256', 'f' * 64),
])
def test_paired_rejects_incomplete_advanced_case(paired_candidate, case, field, value):
    payload, pair, options, _ = paired_candidate
    mode = 'workspace_gpu' if case == 'custom' else 'workspace_cpu'
    cases = payload['platforms']['ubuntu24.04-amd64']['advanced'][mode]['cases']
    if field is None:
        del cases[case]
    else:
        cases[case][field] = value
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout and 'advanced' in result.stderr


def test_paired_inventory_requires_both_exact_tag_artifacts_not_the_optional_tarball(paired_candidate):
    _, _, options, _ = paired_candidate
    assert checked('assets', '--tag', TAG, '--commit', COMMIT, *options).splitlines() == PRIMARY + WINDOWS


@pytest.mark.parametrize(('state', 'damaged'), [('draft', False), ('published', False), ('draft', True)])
def test_paired_release_rechecks_linux_asset_metadata(tmp_path, paired_candidate, state, damaged):
    _, _, options, paths = paired_candidate
    entries = []
    for name in PRIMARY + WINDOWS:
        data = paths[name].read_bytes()
        entries.append(dict(name=name, state='uploaded', size=len(data),
                            digest='sha256:' + hashlib.sha256(data).hexdigest(),
                            browser_download_url=f'https://github.com/{REPO}/releases/download/{TAG}/{name}'))
    if damaged:
        entries[0]['digest'] = 'sha256:' + 'a' * 64
    response = write_json(tmp_path / 'pair-release.json', dict(id=42, tag_name=TAG, draft=state == 'draft',
                                                             prerelease=True, assets=entries))
    args = ('release', '--tag', TAG, '--commit', COMMIT, *options, '--repo', REPO, '--state', state,
            '--expect-id', '42', '--json', response, '--assets', *PRIMARY, *WINDOWS)
    if damaged:
        result = cli(*args)
        assert result.returncode == 1 and not result.stdout
        assert 'asset metadata' in result.stderr
    else:
        assert checked(*args) == '42'
        index = args.index('--expect-id')
        result = cli(*args[:index], *args[index + 2:])
        assert result.returncode == 1 and not result.stdout
        assert 'requires the approved release ID' in result.stderr


@pytest.mark.parametrize(('layer', 'field', 'value', 'message'), [
    ('record', 'kind', 'ci-candidate', 'record kind'),
    ('record', 'source_revision', 'b' * 40, 'record kind'),
    ('record', 'tag', TAG + '.1', 'record kind'),
    ('platforms', 'windows11-x64', None, 'both platforms'),
    ('ubuntu', 'run_attempt', 2, 'tag run'),
    ('windows', 'run_attempt', 1, 'tag run'),
    ('windows', 'artifact_digest', 'sha256:' + 'b' * 64, 'artifact metadata'),
    ('linux_run', 'event', 'workflow_dispatch', 'tag push attempt'),
    ('linux_run', 'run_attempt', 2, 'tag push attempt'),
    ('linux_run', 'conclusion', 'skipped', 'tag push attempt'),
    ('linux_meta', 'expired', True, 'artifact metadata'),
    ('linux_meta', 'name', f'lmdash-{TAG}-linux-amd64-run-2477-attempt-2', 'artifact metadata'),
    ('linux_meta', 'workflow_run', {'id': 2480, 'head_sha': COMMIT, 'head_branch': TAG}, 'artifact metadata'),
])
def test_paired_rejects_wrong_record_or_attempt(paired_candidate, layer, field, value, message):
    payload, pair, options, _ = paired_candidate
    if layer in ('linux_run', 'linux_meta'):
        flag = {'linux_run': '--linux-run-json', 'linux_meta': '--linux-artifact-json'}[layer]
        path = options[options.index(flag) + 1]
        write_json(path, json.loads(path.read_text()) | {field: value})
    else:
        platforms = payload['platforms']
        obj = {'record': payload, 'platforms': platforms, 'ubuntu': platforms['ubuntu24.04-amd64'],
               'windows': platforms['windows11-x64']}[layer]
        if value is None:
            del obj[field]
        else:
            obj[field] = value
        write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert message in result.stderr


def test_paired_rejects_retained_files_not_in_the_exact_artifact(paired_candidate):
    payload, pair, options, paths = paired_candidate
    paths[PRIMARY[2]].write_bytes(paths[PRIMARY[2]].read_bytes() + b'\n')
    payload['platforms']['ubuntu24.04-amd64']['sha256'][PRIMARY[2]] = hashlib.sha256(paths[PRIMARY[2]].read_bytes()).hexdigest()
    write_json(pair, payload)  # The reviewed record alone cannot substitute different bytes.
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'archive member' in result.stderr


@pytest.mark.parametrize(('platform', 'modes'), [
    ('windows11-x64', []), ('ubuntu24.04-amd64', ['starter']),
    ('windows11-x64', ['starter', 'workspace_cpu']), ('ubuntu24.04-amd64', ['workspace_cpu', 'workspace_gpu']),
])
def test_paired_rejects_missing_mode_evidence(paired_candidate, platform, modes):
    payload, pair, options, _ = paired_candidate
    record = payload['platforms'][platform]
    record['modes'] = {mode: record['modes'][mode] for mode in modes}
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'starter, workspace CPU and workspace GPU' in result.stderr


@pytest.mark.parametrize(('field', 'value'), [
    ('kind', 'workspace_cpu'), ('source', 'hosted-runner'), ('result', 'skipped'),
    ('installer_sha256', 'f' * 64), ('engine_sha256', 'not a digest'), ('backend', 'cpu'),
    ('device', ''), ('driver', ''), ('tag', TAG + '.1'), ('source_revision', 'b' * 40),
    ('run_id', 2477), ('run_attempt', 1), ('artifact_digest', 'sha256:' + 'f' * 64), ('gpu_layers', '0'),
])
def test_paired_rejects_invalid_gpu_proof(paired_candidate, field, value):
    payload, pair, options, _ = paired_candidate
    payload['platforms']['windows11-x64']['modes']['workspace_gpu'][field] = value
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'windows11-x64 workspace_gpu' in result.stderr


@pytest.mark.parametrize(('field', 'value'), [
    ('result', 'skipped'), ('completion', False), ('offloaded_layers', 7), ('total_layers', 0),
    ('model_buffer_bytes', 0), ('owned_process_activity', False), ('gpu_evidence', ''), ('sha256', 'b' * 64),
])
def test_paired_rejects_missing_real_completion_or_full_offload_for_either_gguf(paired_candidate, field, value):
    payload, pair, options, _ = paired_candidate
    payload['platforms']['ubuntu24.04-amd64']['modes']['workspace_gpu']['models'][1][field] = value
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'ubuntu24.04-amd64 workspace_gpu' in result.stderr


def test_paired_requires_same_two_imports_on_both_platforms_and_modes(paired_candidate):
    payload, pair, options, _ = paired_candidate
    for mode in ('workspace_cpu', 'workspace_gpu'):
        payload['platforms']['windows11-x64']['modes'][mode]['models'][0]['sha256'] = 'f' * 64
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'same two imported GGUFs' in result.stderr


@pytest.mark.parametrize('layer', ['canonical digest', 'canonical source', 'installed bytes', 'installed manifest'])
def test_paired_rejects_ui_evidence_drift(paired_candidate, layer):
    payload, pair, options, _ = paired_candidate
    if layer.startswith('canonical'):
        frontend = options[options.index('--frontend-provenance') + 1]
        write_json(frontend, json.loads(frontend.read_text()) | {'source_revision': 'b' * 40})
        if layer == 'canonical source':
            payload['frontend_provenance_sha256'] = hashlib.sha256(frontend.read_bytes()).hexdigest()
    else:
        windows = payload['platforms']['windows11-x64']
        if layer == 'installed bytes':
            windows['installed_ui']['web/dist/index.html'] = 'b' * 64
        else:
            windows['installed_manifest_sha256'] = 'b' * 64
    write_json(pair, payload)
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'UI' in result.stderr


def test_paired_draft_readback_does_not_waive_the_optional_tarball_gate(tmp_path, paired_candidate):
    _, _, options, paths = paired_candidate
    names = PRIMARY + FALLBACK + WINDOWS
    entries = [dict(name=name, state='uploaded', size=paths[name].stat().st_size,
                    digest='sha256:' + hashlib.sha256(paths[name].read_bytes()).hexdigest(),
                    browser_download_url=f'https://github.com/{REPO}/releases/download/{TAG}/{name}') for name in names]
    response = write_json(tmp_path / 'pair-with-fallback.json', dict(id=42, tag_name=TAG, draft=True,
                                                                  prerelease=True, assets=entries))
    args = ('release', '--tag', TAG, '--commit', COMMIT, *options, '--repo', REPO, '--state', 'draft',
            '--expect-id', '42', '--json', response, '--assets', *names)
    assert cli(*args).returncode == 1

    def guest_record():
        return write_json(tmp_path / 'tarball-guest.json', dict(tag=TAG, source_revision=COMMIT, run_id=2477, run_attempt=1,
                          guest='Ubuntu fixture', evidence='Fixture only',
                          sha256={name: hashlib.sha256(paths[name].read_bytes()).hexdigest() for name in FALLBACK}))

    assert checked(*args, '--tarball-record', guest_record()) == '42'
    paths[FALLBACK[0]].write_bytes(b'another attempt')
    result = cli(*args, '--tarball-record', guest_record())
    assert result.returncode == 1 and not result.stdout
    assert 'archive member' in result.stderr


def test_paired_rejects_wrong_zip_even_with_unchanged_qualification(paired_candidate):
    _, _, options, _ = paired_candidate
    path = options[options.index('--linux-artifact-zip') + 1]
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])  # Same size; only a digest check detects this before reading.
    result = cli('assets', '--tag', TAG, '--commit', COMMIT, *options)
    assert result.returncode == 1 and not result.stdout
    assert 'archive size or digest' in result.stderr
