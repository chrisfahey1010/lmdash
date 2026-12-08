"""Read-only LMDash beta promotion checks. This tool cannot create or edit releases."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess

REPO = r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+'
TAG = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+-([A-Za-z0-9]+)(?:\.[A-Za-z0-9]+)*')
SHA = re.compile(r'[0-9a-f]{40}')  # Full GitHub commit/object ID, not an abbreviated revision.
WINDOWS_WORKFLOW = '.github/workflows/release-windows.yml'
LMDASH_REPO = 'chrisfahey1010/lmdash'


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
    fingerprints = {}
    for name in fallback:
        with (args.qualified_dir / name).open('rb') as file:
            fingerprints[name] = hashlib.file_digest(file, 'sha256').hexdigest()
    if record.get('sha256') != fingerprints:
        raise ValueError('Tarball guest record hashes do not match the retained files.')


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
    common = dict(schema_version=1, tag=args.tag, source_revision=args.commit, platform='windows11-x64', arch='x64')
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
    if not retained.is_dir() or retained.is_symlink():
        raise ValueError('Expected a real Windows retained directory.')
    files = {}
    for name in names:
        path = retained / name
        if not path.is_file() or path.is_symlink():
            raise ValueError(f'Missing regular retained Windows file: {name}.')
        with path.open('rb') as file:
            files[name] = (hashlib.file_digest(file, 'sha256').hexdigest(), path.stat().st_size)
    if record.get('sha256') != {name: digest for name, (digest, _) in files.items()}:
        raise ValueError('Windows qualification record hashes do not match all three retained files.')
    if (retained / checksum).read_bytes() != f'{files[setup][0]}  {setup}\n'.encode('ascii'):
        raise ValueError('Windows installer checksum or filename differs from its sidecar.')
    package = load_object(retained / manifest)
    if not matches(package, common | dict(run_id=run_id, run_attempt=attempt, installer=setup,
                                         project_version=args.tag[1:].partition('-')[0],
                                         release_tag=args.tag, build_label=args.tag, signing=signing)):
        raise ValueError('Windows installer manifest does not identify the exact tag candidate and signing status.')
    return files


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
    if expected not in (Counter(approved), Counter(approved + fallback)):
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
        if name in windows:
            digest, size = windows[name]
            if not matches(entry, dict(digest=f'sha256:{digest}', size=size)):
                raise ValueError(f'Windows release asset metadata does not match retained bytes: {name}.')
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
    assets.add_argument('--qualified-dir', type=Path)
    assets.add_argument('--run-id', type=int)
    assets.add_argument('--run-attempt', type=int)
    def positive_decimal(value):
        if not re.fullmatch(r'[1-9][0-9]{0,19}', value):
            raise argparse.ArgumentTypeError('expected a canonical positive decimal integer')
        return value

    for command in (assets, release):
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
        if args.command == 'tag':
            print(check_tag(args))
        elif args.command == 'assets':
            primary, fallback = inventories(args.tag)
            if args.tarball_record:
                check_tarball_record(args, fallback)
            windows = check_windows_record(args)
            print(*primary, *(fallback if args.ci or args.tarball_record else ()), *windows, sep='\n')
        else:
            print(check_release(args))
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Cannot verify promotion: {exc}\n')


if __name__ == '__main__':
    main()
