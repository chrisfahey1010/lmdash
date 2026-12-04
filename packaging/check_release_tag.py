"""Read-only Ubuntu beta promotion checks. This tool cannot create or edit releases."""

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


def inventories(tag):
    def assets(base):
        return [base, base + '.sha256', base + '.manifest.json']

    return (assets(f'lmdash-{tag}-ubuntu24.04-amd64.deb'), assets(f'lmdash-{tag}-linux-x86_64.tar.gz'))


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


def check_release(args):
    if not re.fullmatch(REPO, args.repo):
        raise ValueError('Expected exact GitHub OWNER/REPO.')
    primary, fallback = inventories(args.tag)
    expected = Counter(args.assets)
    if expected not in (Counter(primary), Counter(primary + fallback)):
        raise ValueError('Expected the three primary assets, optionally with the three separately qualified fallback assets.')
    with args.json.open('rb') as file:
        release = json.load(file)
    if (not isinstance(release, dict) or release.get('tag_name') != args.tag
            or release.get('draft') is not (args.state == 'draft') or release.get('prerelease') is not True
            or type(release.get('id')) is not int or release['id'] < 1
            or (args.expect_id is not None and release['id'] != args.expect_id)):
        raise ValueError('Release ID, tag or requested draft/prerelease state does not match.')
    seen = Counter()
    entries = release.get('assets')
    if not isinstance(entries, list):
        raise ValueError('Missing release asset inventory.')
    for entry in entries:
        name = entry.get('name') if isinstance(entry, dict) else None
        if not isinstance(name, str) or name not in expected or entry.get('state') != 'uploaded' or (
                entry.get('browser_download_url') != f'https://github.com/{args.repo}/releases/download/{args.tag}/{name}'):
            raise ValueError('Unexpected release asset name, state, or URL.')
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
            print(*primary, *(fallback if args.ci or args.tarball_record else ()), sep='\n')
        else:
            print(check_release(args))
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Cannot verify promotion: {exc}\n')


if __name__ == '__main__':
    main()
