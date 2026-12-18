"""Read-only LMDash beta promotion checks. This tool cannot create or edit releases."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess
from zipfile import BadZipFile, ZipFile

REPO = r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+'
TAG = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+-([A-Za-z0-9]+)(?:\.[A-Za-z0-9]+)*')
SHA = re.compile(r'[0-9a-f]{40}')  # Full GitHub commit/object ID, not an abbreviated revision.
SHA256 = re.compile(r'[0-9a-f]{64}')
LINUX_WORKFLOW = '.github/workflows/release.yml'
WINDOWS_WORKFLOW = '.github/workflows/release-windows.yml'
LMDASH_REPO = 'chrisfahey1010/lmdash'
LINUX_PLATFORM = 'ubuntu24.04-amd64'
WINDOWS_PLATFORM = 'windows11-x64'
UI_PREFIX = 'web/dist/'
UI_ASSET = re.compile(r'web/dist/assets/index-[A-Za-z0-9_-]{8}\.(js|css)')


def valid_sha(value):
    return SHA.fullmatch(value) and value != '0' * 40


def validate(tag, commit):
    match = TAG.fullmatch(tag)
    if not match or len(tag) > 48 or match[1].lower() == 'ci':
        raise ValueError('Invalid release tag syntax; use a dotted prerelease label, not a CI label.')
    if not valid_sha(commit):
        raise ValueError('Expected a full lowercase GitHub commit SHA.')


def resolve_tag(output, tag):
    ref = f'refs/tags/{tag}'
    allowed = {ref, ref + '^{}'}
    refs = {}
    for row in output.removesuffix('\n').split('\n') if output else ():
        sha, sep, name = row.partition('\t')
        if not sep or name not in allowed or name in refs or not valid_sha(sha):
            raise ValueError('Ambiguous or invalid remote tag ref.')
        refs[name] = sha
    if ref not in refs:
        raise ValueError('Remote exact tag ref is missing.')
    return refs.get(ref + '^{}', refs[ref])


def check_tag(args):
    remote = args.remote
    if not (Path(remote).is_absolute() or re.fullmatch(f'https://github\\.com/{REPO}\\.git', remote)):
        raise ValueError('Use an exact public GitHub HTTPS URL or an absolute local bare Git path.')
    ref = f'refs/tags/{args.tag}'
    env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_ALLOW_PROTOCOL': 'https:file',
           'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
    try:
        result = subprocess.run(['git', '-c', 'credential.helper=', '-c', 'http.followRedirects=false', 'ls-remote',
                                 '--exit-code', '--', remote, ref, ref + '^{}'],
                                cwd='/', env=env, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise ValueError('Could not read remote tag ref.') from exc
    if result.returncode == 2 and not result.stdout:
        raise ValueError('Remote exact tag ref is missing.')
    if result.returncode != 0:
        raise ValueError('Could not read remote tag ref.')
    found = resolve_tag(result.stdout, args.tag)
    if found != args.commit:
        raise ValueError(f'Remote exact tag resolves to {found}, not the expected commit {args.commit}.')
    return found


def with_sidecars(base):
    return [base, base + '.sha256', base + '.manifest.json']


def inventories(tag):
    return (with_sidecars(f'lmdash-{tag}-ubuntu24.04-amd64.deb'), with_sidecars(f'lmdash-{tag}-linux-x86_64.tar.gz'))


def hash_retained(directory, names, label):
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError(f'Expected a real {label} retained directory.')
    files = {}
    for name in names:
        path = directory / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f'Missing regular retained {label} file: {name}.')
        with path.open('rb') as stream:
            files[name] = (hashlib.file_digest(stream, 'sha256').hexdigest(), path.stat().st_size)
    return files


def fingerprints(files):
    return {name: digest for name, (digest, _) in files.items()}


def check_tarball_record(args, fallback):
    if args.qualified_dir is None or not (args.run_id and args.run_id > 0 and args.run_attempt and args.run_attempt > 0):
        raise ValueError('A tarball guest record needs the retained directory, exact run ID and attempt.')
    with args.tarball_record.open('rb') as file:
        record = json.load(file)
    if (not isinstance(record, dict) or record.get('tag') != args.tag or record.get('source_revision') != args.commit
            or type(record.get('run_id')) is not int or record['run_id'] != args.run_id
            or type(record.get('run_attempt')) is not int or record['run_attempt'] != args.run_attempt
            or any(not isinstance(record.get(key), str) or not record[key].strip() for key in ('guest', 'evidence'))):
        raise ValueError('Tarball guest record does not identify the exact tag, commit, run and attempt with guest evidence.')
    files = hash_retained(args.qualified_dir, fallback, 'tarball')
    if record.get('sha256') != fingerprints(files):
        raise ValueError('Tarball guest record hashes do not match the retained files.')
    return files


def load_object(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'Duplicate JSON key: {key!r}.')
            result[key] = value
        return result

    with path.open('rb') as file:
        obj = json.load(file, object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError(f'Expected a JSON object in {path.name}.')
    return obj


def matches(record, fields):
    return all(type(record.get(key)) is type(value) and record[key] == value for key, value in fields.items())


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


PAIRED_EVIDENCE = ('paired_record', 'frontend_provenance', 'linux_run_json', 'linux_artifact_json', 'linux_artifact_zip',
                   'windows_artifact_json', 'windows_artifact_zip')


def check_paired_intent(args):
    if not args.paired_release:
        if (any(getattr(args, name) is not None for name in PAIRED_EVIDENCE)
                or (args.command == 'release' and any(value is not None for value in
                    (args.tarball_record, args.qualified_dir, args.run_id, args.run_attempt)))):
            raise ValueError('Paired evidence options require --paired-release.')
        return
    if getattr(args, 'ci', False):
        raise ValueError('Paired release cannot use --ci.')
    if (any(getattr(args, name) is None for name in PAIRED_EVIDENCE)
            or args.qualified_dir is None or not positive_int(args.run_id) or not positive_int(args.run_attempt)):
        raise ValueError('Paired release requires the qualification record, both artifact snapshots and ZIPs, '
                         'and the retained Linux directory and exact Linux tag-run evidence.')
    if args.command == 'release' and not positive_int(args.expect_id):
        raise ValueError('Paired readback requires the approved release ID via --expect-id.')


def positive_int(value):
    return type(value) is int and value > 0


def sha256(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def check_workspace_modes(args, platform, record, installer_digest):
    modes = record.get('modes')
    if not isinstance(modes, dict) or set(modes) != {'starter', 'workspace_cpu', 'workspace_gpu'}:
        raise ValueError(f'{platform}: paired qualification requires separate starter, workspace CPU and workspace GPU proof.')
    identity = dict(tag=args.tag, source_revision=args.commit, run_id=record['run_id'],
                    run_attempt=record['run_attempt'], artifact_digest=record['artifact_digest'],
                    installer_sha256=installer_digest)
    models = {}
    for mode, proof in modes.items():
        gpu = mode == 'workspace_gpu'
        source = 'physical-gpu-desktop' if gpu else 'clean-desktop'
        if (not isinstance(proof, dict) or not matches(proof, identity | dict(kind=mode, source=source,
                                                                              result='passed', gpu_layers='all' if gpu else '0'))
                or not sha256(proof.get('engine_sha256'))
                or not all(has_text(proof.get(k)) for k in ('tester', 'os_build', 'engine_build', 'evidence'))):
            raise ValueError(f'{platform} {mode}: expected passing desktop proof for the exact installer, run and engine.')
        gpu_backends = ('vulkan',) if platform == WINDOWS_PLATFORM else ('vulkan', 'cuda', 'hip', 'rocm', 'sycl')
        if gpu and (proof.get('backend') not in gpu_backends
                    or not all(has_text(proof.get(k)) for k in ('device', 'driver'))):
            raise ValueError(f'{platform} {mode}: missing qualified hardware backend, device or driver.')
        tested = proof.get('models')
        expected_count = 1 if mode == 'starter' else 2
        if not isinstance(tested, list) or len(tested) != expected_count:
            raise ValueError(f'{platform} {mode}: expected {expected_count} model completion record(s).')
        seen = set()
        for model in tested:
            if (not isinstance(model, dict) or not matches(model, dict(result='passed', completion=True))
                    or not sha256(model.get('sha256')) or model['sha256'] in seen
                    or not positive_int(model.get('context')) or not has_text(model.get('evidence'))):
                raise ValueError(f'{platform} {mode}: missing distinct model digest or real passing completion evidence.')
            seen.add(model['sha256'])
            if gpu and (not positive_int(model.get('total_layers'))
                        or not matches(model, dict(offloaded_layers=model['total_layers'], owned_process_activity=True))
                        or not positive_int(model.get('model_buffer_bytes')) or not has_text(model.get('gpu_evidence'))):
                raise ValueError(f'{platform} {mode}: require full offload, a GPU model buffer and owned process activity.')
        models[mode] = seen
    if models['workspace_cpu'] != models['workspace_gpu'] or models['starter'] & models['workspace_cpu']:
        raise ValueError(f'{platform}: workspace modes must use the same two imported GGUFs distinct from the starter.')
    return models['workspace_cpu']


# Keep this isolated (-I -S) guard independent of the checkout and test imports.
# Pinned Apache-2.0 input revisions and filenames: docs/windows-parity.md.
ADVANCED_INPUTS = {
    'mtp_sha256': 'ac7c9d7a1b3e3695bb3bd50f8ceaa97f9c93e99ccc3d3d1a620301b6dd6d3d86',
    'projector_sha256': 'ea8519d0c6240e465a0265d6912f73d750a17ca7d42150281b778b8b59f05798',
    'effort_sha256': '1bce504dfecd84153666928a41d8a66706f0158d3a317bc5196b72819d7dc529',
}


def check_advanced_cases(label, cases, full):
    required = {
        'preset': dict(restart=True, upgrade=True, save_without_switch=True),
        'settings': dict(argv=True, effective_settings=True),
        'recovery': dict(restore=True, foreign_untouched=True),
        'mtp': dict(off_draft_tokens=0, no_tensor_denied=True, unverified_denied=True),
        'effort': dict(default_applied=True, client_override=True),
        'vision': dict(distinct_images=True, detached_rejected=True),
        'mtp_vision': dict(image_correct=True),
    }
    if full is not None:
        required['custom'] = dict(total_layers=full['total_layers'], owned_process_activity=True, runtime_label=True)
    if not isinstance(cases, dict) or set(cases) != set(required):
        raise ValueError(f'{label}: expected advanced cases {sorted(required)}.')
    for name, facts in required.items():
        case = cases[name]
        fields = dict(result='passed', completion=True, cleanup=True) | facts
        keys = set(fields) | {'evidence'}
        if name in ('mtp', 'mtp_vision'):
            keys.add('draft_tokens')
        if name == 'custom':
            keys.update(('requested_layers', 'offloaded_layers', 'model_buffer_bytes', 'gpu_evidence'))
        if (not isinstance(case, dict) or set(case) != keys or not matches(case, fields)
                or not has_text(case.get('evidence'))):
            raise ValueError(f'{label} {name}: missing passing completion, cleanup or capability proof.')
        if name in ('mtp', 'mtp_vision') and not positive_int(case.get('draft_tokens')):
            raise ValueError(f'{label} {name}: require actual positive drafting activity.')
        if name == 'custom':
            count = case.get('requested_layers')
            if (not positive_int(count) or count > 9999 or count >= case['total_layers']
                    or not matches(case, dict(offloaded_layers=count))
                    or not positive_int(case.get('model_buffer_bytes')) or not has_text(case.get('gpu_evidence'))):
                raise ValueError(f'{label}: require exact, strictly partial placement on the same physical GPU.')


def check_advanced(platform, record):
    advanced = record.get('advanced')
    if not isinstance(advanced, dict) or set(advanced) != {'workspace_cpu', 'workspace_gpu'}:
        raise ValueError(f'{platform} advanced: require separate CPU and physical GPU walkthroughs.')
    for mode, proof in advanced.items():
        # check_workspace_modes has already bound these identities to the retained artifacts.
        base = record['modes'][mode]
        keys = ('kind', 'source', 'result', 'tag', 'source_revision', 'run_id', 'run_attempt', 'artifact_digest',
                'installer_sha256', 'engine_build', 'engine_sha256', 'tester', 'os_build')
        gpu = mode == 'workspace_gpu'
        if gpu:
            keys += ('backend', 'device', 'driver')
        identity = {key: base[key] for key in keys} | ADVANCED_INPUTS
        if (not isinstance(proof, dict) or set(proof) != set(identity) | {'model_sha256', 'screenshot', 'cases'}
                or not matches(proof, identity) or not has_text(proof.get('screenshot'))
                or proof.get('model_sha256') not in [m['sha256'] for m in base['models']]):
            raise ValueError(f'{platform} advanced {mode}: wrong desktop, build, engine, model or screenshot.')
        model = next(m for m in base['models'] if m['sha256'] == proof['model_sha256'])
        check_advanced_cases(f'{platform} advanced {mode}', proof.get('cases'), model if gpu else None)
    if advanced['workspace_gpu']['model_sha256'] != advanced['workspace_cpu']['model_sha256']:
        raise ValueError(f'{platform} advanced: use the same imported model for CPU and GPU.')
    return advanced['workspace_cpu']['model_sha256']


def check_frontend(args, digest):
    if not sha256(digest) or hashlib.sha256(args.frontend_provenance.read_bytes()).hexdigest() != digest:
        raise ValueError('Canonical UI provenance digest does not match the paired record.')
    source = load_object(args.frontend_provenance)
    outputs, inputs = source.get('outputs'), source.get('inputs')
    if (not matches(source, dict(schema_version=1, source_revision=args.commit))
            or not has_text(source.get('node_version')) or not isinstance(inputs, dict)
            or 'web/package-lock.json' not in inputs or not all(sha256(value) for value in inputs.values())
            or not isinstance(outputs, dict) or not all(sha256(value) for value in outputs.values())):
        raise ValueError('Canonical UI provenance has the wrong source or missing input/output hashes.')
    fixed = {UI_PREFIX + 'index.html', UI_PREFIX + 'mark.svg'}
    assets = set(outputs) - fixed
    if (not fixed <= outputs.keys() or len(assets) != 2 or not all(UI_ASSET.fullmatch(name) for name in assets)
            or {name.rsplit('.', 1)[-1] for name in assets} != {'js', 'css'}):
        raise ValueError('Missing or unexpected canonical UI file inventory.')
    return outputs


def check_platform_ui(platform, record, manifest, manifest_digest, prefix, expected):
    files = manifest.get('files')
    if (not isinstance(files, dict) or expected != {name.removeprefix(prefix): value for name, value in files.items()
                                                   if name.startswith(prefix + UI_PREFIX)}
            or record.get('installed_manifest_sha256') != manifest_digest or record.get('installed_ui') != expected):
        raise ValueError(f'{platform}: canonical UI, package manifest or installed bytes do not match.')


UNSIGNED_BETA_TAG = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+-beta\.[1-9][0-9]*')
UNSIGNED_BETA_NOTICE = ('**Windows 11 x64: unsigned beta.** Windows may warn or block this installer. '
                        'If Windows blocks it, stop. Do not turn off Windows protections.')


def check_windows_record(args, repo=LMDASH_REPO):
    unsigned_beta = args.allow_unsigned_windows_beta
    options = (args.windows_record, args.windows_dir, args.windows_run_json,
               args.windows_run_id, args.windows_run_attempt)
    if not unsigned_beta and all(value is None for value in options):
        return {}
    if not all(value is not None for value in options) or getattr(args, 'ci', False):
        raise ValueError('Windows publication needs a qualification record, retained directory and exact tag-run evidence; not --ci.')
    if unsigned_beta and not UNSIGNED_BETA_TAG.fullmatch(args.tag):
        raise ValueError('An unsigned Windows beta requires an exact vX.Y.Z-beta.N tag.')

    run_id, attempt = args.windows_run_id, args.windows_run_attempt
    run = load_object(args.windows_run_json)
    head = run.get('head_repository')
    if not matches(run, dict(id=int(run_id), run_attempt=int(attempt), head_sha=args.commit, head_branch=args.tag,
                             event='push', status='completed', conclusion='success', path=WINDOWS_WORKFLOW)) or (
            not isinstance(head, dict) or head.get('full_name') != repo):
        raise ValueError('Windows run evidence is not the exact successful tag push attempt of the installer workflow.')

    record = load_object(args.windows_record)
    common = dict(schema_version=1, tag=args.tag, source_revision=args.commit, platform=WINDOWS_PLATFORM, arch='x64')
    if not matches(record, common | dict(run_id=int(run_id), run_attempt=int(attempt))):
        raise ValueError('Windows qualification record does not match the exact tag, commit, x64 platform, run and attempt.')
    signing = record.get('signing')
    if unsigned_beta:
        if signing != 'unsigned':
            raise ValueError('The unsigned-beta option requires an unsigned installer and qualification record.')
    elif (not isinstance(signing, dict) or set(signing) != {'status', 'publisher'}
          or signing['status'] != 'authenticode' or not has_text(signing['publisher'])):
        raise ValueError('Windows qualification requires a verified Authenticode publisher.')
    tests = record.get('tests')
    if unsigned_beta:
        if (not isinstance(tests, dict) or set(tests) != {'clean'} or not isinstance(tests['clean'], dict)
                or not matches(tests['clean'], dict(browser_download=True, normal_protections=True))):
            raise ValueError('An unsigned Windows beta requires exact clean Windows browser-download evidence with normal protections.')
    elif not isinstance(tests, dict) or set(tests) != {'clean', 'laptop'}:
        raise ValueError('Windows qualification needs both clean desktop and physical laptop evidence.')
    for test in tests.values():
        if (not isinstance(test, dict) or test.get('arch') != 'x64' or test.get('result') != 'passed'
                or not all(has_text(test.get(k)) for k in ('tester', 'device', 'browser', 'protection_prompt', 'evidence'))
                or not isinstance(build := test.get('windows_build'), str)
                or not re.fullmatch(r'[1-9][0-9]{4,6}\.[0-9]{1,8}', build)
                or int(build.partition('.')[0]) < 26100):
            raise ValueError('Windows qualification needs a passing standard-user Windows 11 x64 record with exact build and browser evidence.')

    setup, checksum, manifest = names = with_sidecars(f'lmdash-{args.tag}-windows11-x64-setup.exe')
    retained = args.windows_dir
    files = hash_retained(retained, names, 'Windows')
    if record.get('sha256') != fingerprints(files):
        raise ValueError('Windows qualification record hashes do not match all three retained files.')
    if (retained / checksum).read_bytes() != f'{files[setup][0]}  {setup}\n'.encode('ascii'):
        raise ValueError('Windows installer checksum or filename differs from its sidecar.')
    package = load_object(retained / manifest)
    if not matches(package, common | dict(run_id=run_id, run_attempt=attempt, installer=setup,
                                         project_version=args.tag[1:].partition('-')[0],
                                         release_tag=args.tag, build_label=args.tag, signing=signing)):
        raise ValueError('Windows installer manifest does not identify the exact tag candidate and signing status.')
    return files


def check_paired_artifact(args, platform, record, files, inventory, *, optional=None):
    if platform == LINUX_PLATFORM:
        run_id, attempt = args.run_id, args.run_attempt
        metadata_path, zip_path, label = args.linux_artifact_json, args.linux_artifact_zip, 'linux-amd64'
    else:
        run_id, attempt = int(args.windows_run_id), int(args.windows_run_attempt)
        metadata_path, zip_path, label = args.windows_artifact_json, args.windows_artifact_zip, WINDOWS_PLATFORM
    if not isinstance(record, dict) or not matches(record, dict(run_id=run_id, run_attempt=attempt)):
        raise ValueError(f'{platform}: paired record does not match the exact tag run and attempt.')
    metadata = load_object(metadata_path)
    artifact_id = record.get('artifact_id')
    digest = record.get('artifact_digest')
    run = metadata.get('workflow_run')
    if (not positive_int(artifact_id) or not isinstance(digest, str) or not digest.startswith('sha256:')
            or not sha256(digest[7:]) or not isinstance(run, dict)
            or not matches(run, dict(id=run_id, head_branch=args.tag, head_sha=args.commit))
            or not matches(metadata, dict(id=artifact_id, expired=False, digest=digest,
                                          name=f'lmdash-{args.tag}-{label}-run-{run_id}-attempt-{attempt}'))):
        raise ValueError(f'{platform}: artifact metadata does not match the exact tag run, attempt and digest.')
    if record.get('sha256') != fingerprints(files):
        raise ValueError(f'{platform}: paired record hashes do not match the retained primary files.')
    if not zip_path.is_file() or zip_path.is_symlink():
        raise ValueError(f'{platform}: expected the regular retained artifact archive.')
    with zip_path.open('rb') as archive:
        if (not matches(metadata, {'size_in_bytes': zip_path.stat().st_size})
                or digest != 'sha256:' + hashlib.file_digest(archive, 'sha256').hexdigest()):
            raise ValueError(f'{platform}: artifact archive size or digest does not match the snapshot.')
        try:
            with ZipFile(archive) as zip_file:
                if Counter(zip_file.namelist()) != Counter(inventory):
                    raise ValueError(f'{platform}: artifact archive inventory differs from the workflow upload.')
                for name, (expected_digest, size) in (files | (optional or {})).items():
                    member = zip_file.getinfo(name)
                    if member.file_size != size:
                        raise ValueError(f'{platform}: artifact archive member size differs: {name}.')
                    with zip_file.open(member) as stream:
                        fingerprint = hashlib.sha256()
                        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                            fingerprint.update(chunk)
                    if fingerprint.hexdigest() != expected_digest:
                        raise ValueError(f'{platform}: artifact archive member hash differs: {name}.')
        except (BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise ValueError(f'{platform}: unreadable retained artifact ZIP.') from exc


def check_paired_record(args, primary, fallback, windows, repo=LMDASH_REPO):
    if not (windows and repo == LMDASH_REPO):
        raise ValueError('Paired release requires independently qualified Windows and Ubuntu installers for LMDash.')
    record = load_object(args.paired_record)
    if not matches(record, dict(schema_version=1, kind='paired-workspace-release', tag=args.tag,
                                source_revision=args.commit)):
        raise ValueError('Paired record kind, schema, tag or source revision does not match.')
    platforms = record.get('platforms')
    if not isinstance(platforms, dict) or set(platforms) != {LINUX_PLATFORM, WINDOWS_PLATFORM}:
        raise ValueError('Paired record must contain exactly both platforms.')

    run = load_object(args.linux_run_json)
    head = run.get('head_repository')
    if (not matches(run, dict(id=args.run_id, run_attempt=args.run_attempt, head_sha=args.commit, head_branch=args.tag,
                              event='push', status='completed', conclusion='success', path=LINUX_WORKFLOW))
            or not isinstance(head, dict) or head.get('full_name') != repo):
        raise ValueError('Linux run evidence is not the exact successful tag push attempt of the .deb workflow.')
    retained = args.qualified_dir
    linux = hash_retained(retained, primary, 'Ubuntu')
    tarball = check_tarball_record(args, fallback) if args.tarball_record else {}
    deb, checksum, manifest = primary
    if (retained / checksum).read_bytes() != f'{linux[deb][0]}  {deb}\n'.encode('ascii'):
        raise ValueError('Ubuntu installer checksum or filename differs from its sidecar.')
    package = load_object(retained / manifest)
    if not matches(package, dict(schema_version=1, tag=args.tag, source_revision=args.commit, platform=LINUX_PLATFORM)):
        raise ValueError('Ubuntu installer manifest does not identify the exact tag candidate.')
    linux_record, win_record = platforms[LINUX_PLATFORM], platforms[WINDOWS_PLATFORM]
    check_paired_artifact(args, LINUX_PLATFORM, linux_record, linux, primary + fallback, optional=tarball)
    win_setup, _, win_manifest = windows
    check_paired_artifact(args, WINDOWS_PLATFORM, win_record, windows, windows.keys())
    canonical_ui = check_frontend(args, record.get('frontend_provenance_sha256'))
    check_platform_ui(LINUX_PLATFORM, linux_record, package, linux[manifest][0], 'usr/lib/lmdash/', canonical_ui)
    check_platform_ui(WINDOWS_PLATFORM, win_record, load_object(args.windows_dir / win_manifest),
                      windows[win_manifest][0], '', canonical_ui)
    if (check_workspace_modes(args, LINUX_PLATFORM, linux_record, linux[deb][0]) !=
            check_workspace_modes(args, WINDOWS_PLATFORM, win_record, windows[win_setup][0])):
        raise ValueError('Both platforms must qualify the same two imported GGUFs.')
    if check_advanced(LINUX_PLATFORM, linux_record) != check_advanced(WINDOWS_PLATFORM, win_record):
        raise ValueError('Both advanced walkthroughs must qualify the same imported GGUF.')
    return linux | windows | tarball


def release_asset_root(args, release):
    root = f'https://github.com/{args.repo}/releases'
    if args.state == 'draft' and args.expect_id == release['id']:
        html = release.get('html_url')
        prefix = f'{root}/tag/'
        # Some GitHub drafts use a temporary slug. Accept it only on the exact
        # read-back draft ID, not on a public release or as a different per-asset slug.
        if (isinstance(html, str) and html.startswith(prefix)
                and re.fullmatch(r'untagged-[0-9a-f]+', slug := html[len(prefix):])
                and release.get('url') == f'https://api.github.com/repos/{args.repo}/releases/{release["id"]}'):
            return f'{root}/download/{slug}'
    return f'{root}/download/{args.tag}'


def check_release(args):
    if not re.fullmatch(REPO, args.repo):
        raise ValueError('Expected exact GitHub OWNER/REPO.')
    primary, fallback = inventories(args.tag)
    windows = check_windows_record(args, args.repo)
    approved = primary + list(windows)
    expected = Counter(args.assets)
    if args.paired_release:
        qualified = check_paired_record(args, primary, fallback, windows, args.repo)
        allowed = (Counter(qualified.keys()),)
    else:
        qualified = windows
        allowed = (Counter(approved), Counter(approved + fallback))
    if expected not in allowed:
        raise ValueError('Expected the three primary assets and only the selected, separately qualified optional assets.')
    release = load_object(args.json)
    if (release.get('tag_name') != args.tag
            or release.get('draft') is not (args.state == 'draft') or release.get('prerelease') is not True
            or type(release.get('id')) is not int or release['id'] < 1
            or (args.expect_id is not None and release['id'] != args.expect_id)):
        raise ValueError('Release ID, tag or requested draft/prerelease state does not match.')
    if args.allow_unsigned_windows_beta:
        body = release.get('body')
        if not isinstance(body, str) or body.splitlines()[:1] != [UNSIGNED_BETA_NOTICE]:
            raise ValueError('The GitHub prerelease is missing the required unsigned-beta notice.')
    seen = Counter()
    entries = release.get('assets')
    if not isinstance(entries, list):
        raise ValueError('Missing release asset inventory.')
    asset_root = release_asset_root(args, release)
    for entry in entries:
        name = entry.get('name') if isinstance(entry, dict) else None
        if not isinstance(name, str) or name not in expected or entry.get('state') != 'uploaded' or (
                entry.get('browser_download_url') != f'{asset_root}/{name}'):
            raise ValueError('Unexpected release asset name, state, or URL.')
        if name in qualified:
            digest, size = qualified[name]
            if not matches(entry, dict(digest=f'sha256:{digest}', size=size)):
                raise ValueError(f'Release asset metadata does not match retained bytes: {name}.')
        seen[name] += 1
    if seen != expected:
        raise ValueError('Release asset inventory does not exactly match the publication list.')
    return release['id']


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest='command', required=True)
    tag = sub.add_parser('tag', allow_abbrev=False)
    assets = sub.add_parser('assets', allow_abbrev=False)
    release = sub.add_parser('release', allow_abbrev=False)
    for command in (tag, assets, release):
        command.add_argument('--tag', required=True)
        command.add_argument('--commit', required=True)
    tag.add_argument('--remote', required=True)
    mode = assets.add_mutually_exclusive_group()
    mode.add_argument('--ci', action='store_true')
    mode.add_argument('--tarball-record', type=Path)
    release.add_argument('--tarball-record', type=Path)
    def positive_decimal(value):
        if not re.fullmatch(r'[1-9][0-9]{0,19}', value):
            raise argparse.ArgumentTypeError('expected a canonical positive decimal integer')
        return value

    for command in (assets, release):
        command.add_argument('--paired-release', action='store_true', help='Require exact paired workspace qualification.')
        for option in PAIRED_EVIDENCE:
            command.add_argument('--' + option.replace('_', '-'), type=Path)
        command.add_argument('--qualified-dir', type=Path)
        command.add_argument('--run-id', type=int)
        command.add_argument('--run-attempt', type=int)
        command.add_argument('--allow-unsigned-windows-beta', action='store_true',
                             help='Accept a separately qualified unsigned Windows installer only for an explicit beta tag.')
        command.add_argument('--windows-record', type=Path)
        command.add_argument('--windows-dir', type=Path)
        command.add_argument('--windows-run-json', type=Path)
        command.add_argument('--windows-run-id', type=positive_decimal)
        command.add_argument('--windows-run-attempt', type=positive_decimal)
    release.add_argument('--repo', required=True)
    release.add_argument('--state', choices=('draft', 'published'), required=True)
    release.add_argument('--json', required=True, type=Path)
    release.add_argument('--expect-id', type=int)
    release.add_argument('--assets', nargs='+', required=True)
    args = parser.parse_args()
    try:
        validate(args.tag, args.commit)
        if args.command != 'tag':
            check_paired_intent(args)
        if args.command == 'tag':
            print(check_tag(args))
        elif args.command == 'assets':
            primary, fallback = inventories(args.tag)
            if args.tarball_record and not args.paired_release:
                check_tarball_record(args, fallback)
            windows = check_windows_record(args)
            if args.paired_release:
                check_paired_record(args, primary, fallback, windows)
            print(*primary, *(fallback if args.ci or args.tarball_record else ()), *windows, sep='\n')
        else:
            print(check_release(args))
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Cannot verify promotion: {exc}\n')


if __name__ == '__main__':
    main()
