"""Build a fresh, locked frontend from clean Git HEAD into a private release stage."""

import argparse
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NODE_VERSION = '22.23.4'
STAMP = 'provenance.json'
ASSET = re.compile(r'/assets/index-[A-Za-z0-9_-]{8}\.(js|css)')


def read_regular(root, name):
    path = root / name
    for parent in path.relative_to(root).parents:
        if not stat.S_ISDIR((root / parent).lstat().st_mode):
            raise ValueError(f'Not a real directory: {root / parent}')
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(f'Not a standalone regular file: {path}')
    return path.read_bytes()


def git_source(root):
    """Snapshot all tracked paths, including root configs and future build inputs."""
    env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_OPTIONAL_LOCKS': '0'}

    def git(*args):
        return subprocess.run(['git', '-c', 'core.fsmonitor=false', *args], cwd=root, env=env,
                              check=True, capture_output=True, timeout=60).stdout

    try:
        if Path(os.fsdecode(git('rev-parse', '--show-toplevel').rstrip(b'\n'))).resolve() != root.resolve():
            raise ValueError('Build from the Git checkout root; source exports are not accepted.')
        revision = git('rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
        entries = git('ls-tree', '-rz', '--full-tree', revision).split(b'\0')
        algorithm = 'sha256' if len(revision) == 64 else 'sha1'
        source = {}
        executable = set()
        for entry in filter(None, entries):
            header, path = entry.split(b'\t', 1)
            mode, kind, oid = header.split()
            name = path.decode('utf-8')
            if kind != b'blob' or mode not in {b'100644', b'100755'}:
                raise ValueError(f'Only tracked regular files are supported: {name}')
            if name == 'web/dist' or name.startswith('web/dist/') or 'node_modules' in Path(name).parts:
                raise ValueError(f'Generated frontend path is tracked: {name}')
            try:
                data = read_regular(root, name)
            except FileNotFoundError as exc:
                raise ValueError(f'Tracked input is missing: {name}') from exc
            # status alone can miss content hidden by assume-unchanged, skip-worktree,
            # or a cached stat. Compare the exact bytes to the committed blob ID.
            blob = hashlib.new(algorithm, f'blob {len(data)}\0'.encode(), usedforsecurity=False)
            blob.update(data)
            if blob.hexdigest().encode() != oid:
                raise ValueError(f'Tracked input differs from Git HEAD: {name}. Commit or restore it and rebuild.')
            source[name] = data
            if mode == b'100755':
                executable.add(name)
        if git('status', '--porcelain=v1', '--untracked-files=no') or revision != git('rev-parse', 'HEAD').decode().strip():
            raise ValueError('Tracked checkout or index differs from Git HEAD. Commit or restore it and rebuild.')
        return revision, source, executable
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ValueError('Cannot verify the Git checkout root and committed inputs; source exports are not accepted.') from exc


def hashes(files):
    return {name: hashlib.sha256(content).hexdigest() for name, content in files.items()}


class AssetLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend(value for name, value in attrs if name in {'href', 'src'})


def web_files(stage, mark):
    dist = stage / 'dist'
    index = read_regular(stage, 'dist/index.html')
    html = AssetLinks()
    html.feed(index.decode('utf-8'))
    assets = [link for link in html.links if link and ASSET.fullmatch(link)]
    if (len(assets) != 2 or {Path(link).suffix for link in assets} != {'.css', '.js'}
            or sorted(html.links, key=str) != sorted(['/mark.svg', *assets])):
        raise ValueError('Unexpected resource links in web/dist/index.html; review the Vite output.')
    if {path.name for path in dist.iterdir()} != {'assets', 'index.html', 'mark.svg'}:
        raise ValueError('Unapproved entries in web/dist.')
    files = {'web/dist/index.html': index}
    for link in ['/mark.svg', *assets]:
        files[f'web/dist{link}'] = read_regular(stage, f'dist{link}')
    if {path.name for path in (dist / 'assets').iterdir()} != {Path(link).name for link in assets}:
        raise ValueError('Unapproved entries in web/dist/assets.')
    if files['web/dist/mark.svg'] != mark:
        raise ValueError('Built mark.svg differs from its reviewed source.')
    return files


def verified_web(stage, revision, source):
    try:
        stamp = json.loads(read_regular(stage, STAMP))
    except FileNotFoundError as exc:
        raise ValueError(f'Missing frontend provenance record ({STAMP}); run build_web.py.') from exc
    except ValueError as exc:
        raise ValueError(f'Invalid frontend provenance record ({STAMP}): {exc}') from exc
    if {p.name for p in stage.iterdir()} != {'dist', STAMP}:
        raise ValueError('Unapproved entries in frontend stage.')
    if (not isinstance(stamp, dict) or set(stamp) != {'schema_version', 'node_version', 'source_revision', 'inputs', 'outputs'}
            or type(stamp['schema_version']) is not int or stamp['schema_version'] != 1
            or stamp['node_version'] != NODE_VERSION):
        raise ValueError(f'Invalid frontend provenance record ({STAMP}); use build_web.py to rebuild.')
    if stamp['source_revision'] != revision:
        raise ValueError('Frontend source revision differs from Git HEAD; rebuild the frontend.')
    if stamp['inputs'] != hashes(source):
        raise ValueError('Frontend input hashes differ from committed inputs; rebuild the frontend.')
    files = web_files(stage, source['web/public/mark.svg'])
    if stamp['outputs'] != hashes(files):
        raise ValueError('Frontend output hashes differ from the staged bytes; rebuild the frontend.')
    return files  # These checked bytes, not a second read of the mutable stage, enter the package.


def build(root, stage, *, offline=False):
    if not stage.is_absolute() or stage.resolve().is_relative_to(root.resolve()):
        raise ValueError('--output-dir must be an absolute path outside the checkout.')
    if stage.exists() or stage.is_symlink():
        raise ValueError(f'Frontend stage already exists: {stage}. Choose a new directory.')
    revision, source, executable = git_source(root)
    for required in ('web/package.json', 'web/package-lock.json', 'web/public/mark.svg'):
        if required not in source:
            raise ValueError(f'Required frontend input is not committed: {required}')
    lock = json.loads(source['web/package-lock.json'])
    if (not isinstance(lock, dict) or lock.get('lockfileVersion') != 3
            or not isinstance(lock.get('packages'), dict) or '' not in lock['packages']):
        raise ValueError('Expected npm v3 lockfile with a root package in web/package-lock.json.')
    npm, node = shutil.which('npm'), shutil.which('node')
    if not npm or not node:
        raise ValueError(f'Put Node {NODE_VERSION} and npm on PATH.')
    cache = Path.home() / '.npm'
    stage.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.lmdash-web-', dir=stage.parent) as temp:
        scratch = Path(temp)
        snapshot = scratch / 'source'
        for name, data in source.items():
            target = snapshot / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o700 if name in executable else 0o600)
        home = scratch / 'home'
        home.mkdir()
        # Honor only committed project config, not ambient npm, Node or Vite settings.
        env = {'PATH': os.environ['PATH'], 'HOME': str(home), 'LC_ALL': 'C.UTF-8', 'TMPDIR': str(scratch),
               'NPM_CONFIG_USERCONFIG': str(home / '.npmrc'), 'NPM_CONFIG_GLOBALCONFIG': '/dev/null',
               'NPM_CONFIG_CACHE': str(cache)}
        web = snapshot / 'web'
        version = subprocess.check_output([node, '--version'], cwd=web, env=env, text=True, timeout=30).strip()
        if version != f'v{NODE_VERSION}':
            raise ValueError(f'Expected Node {NODE_VERSION}, got {version}.')
        for args in (['ci', '--no-audit', '--no-fund', *(['--offline'] if offline else [])], ['run', 'build']):
            try:
                subprocess.run([npm, *args], cwd=web, env=env, check=True, timeout=300)
            except subprocess.CalledProcessError as exc:
                raise ValueError(f'npm {" ".join(args)} exited with status {exc.returncode}.') from exc
        outputs = web_files(web, source['web/public/mark.svg'])
        pending = scratch / 'stage'
        pending.mkdir(mode=0o700)
        for name, data in outputs.items():
            target = pending / name.removeprefix('web/')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        stamp = dict(schema_version=1, source_revision=revision, node_version=NODE_VERSION,
                     inputs=hashes(source), outputs=hashes(outputs))
        (pending / STAMP).write_text(json.dumps(stamp, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        pending.rename(stage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', required=True, type=Path, help='New absolute staging directory outside the checkout.')
    parser.add_argument('--offline', action='store_true', help='Use only npm packages already in ~/.npm.')
    args = parser.parse_args()
    try:
        build(ROOT, args.output_dir, offline=args.offline)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Cannot build frontend: {exc}\n')
    print(args.output_dir)


if __name__ == '__main__':
    main()
