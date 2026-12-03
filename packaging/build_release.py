"""Assemble a Linux x86-64 candidate from reviewed source and a fresh Vite build."""

import argparse
import gzip
import hashlib
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = 'linux-x86_64'
TAG = re.compile(r'v([0-9]+\.[0-9]+\.[0-9]+)(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?')
REVISION = re.compile(r'[0-9a-f]{40}|[0-9a-f]{64}')
ASSET = re.compile(r'/assets/index-[A-Za-z0-9_-]{8}\.(js|css)')
# New modules/public assets must be reviewed and added here explicitly.
APP_FILES = (
    'install.py', 'pyproject.toml', 'uv.lock', 'README.md', 'SETUP.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
    'examples/config.example.toml',
    'packaging/install_user.py', 'packaging/lmdash.svg',
    'lmdash/__init__.py', 'lmdash/__main__.py', 'lmdash/_listener_metadata.py', 'lmdash/adapters.py',
    'lmdash/api.py', 'lmdash/endpoints.py', 'lmdash/engine.py', 'lmdash/library.py', 'lmdash/locks.py',
    'lmdash/maya.py', 'lmdash/runs.py', 'lmdash/services.py', 'lmdash/settings.py', 'lmdash/setup.py',
    'lmdash/setup_dashboard.py', 'lmdash/starter_assets.py', 'lmdash/strata.py', 'lmdash/supervisor.py', 'lmdash/telemetry.py',
)


def read_regular(root, name):
    path = root / name
    for parent in path.relative_to(root).parents:
        if not stat.S_ISDIR((root / parent).lstat().st_mode):
            raise ValueError(f'Not a real directory: {root / parent}')
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError(f'Not a standalone regular file: {path}')
    return path.read_bytes()


class AssetLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        self.links.extend(value for name, value in attrs if name in {'href', 'src'})


def web_files(root):
    dist = root / 'web/dist'
    index = read_regular(root, 'web/dist/index.html')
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
        name = f'web/dist{link}'
        files[name] = read_regular(root, name)
    if {path.name for path in (dist / 'assets').iterdir()} != {Path(link).name for link in assets}:
        raise ValueError('Unapproved entries in web/dist/assets.')
    if files['web/dist/mark.svg'] != read_regular(root, 'web/public/mark.svg'):
        raise ValueError('Built mark.svg differs from its reviewed source.')
    return files


def git_revision(root, extra_inputs=(), env=None):
    def git(*args):
        return subprocess.run(['git', *args], cwd=root, env=env, check=True,
                              capture_output=True, text=True).stdout.strip()

    try:
        if Path(git('rev-parse', '--show-toplevel')).resolve() != root.resolve():
            raise ValueError('Package from the Git checkout root or pass --revision for a reviewed source export.')
        revision = git('rev-parse', 'HEAD')
        paths = (*APP_FILES, 'packaging/build_release.py', *extra_inputs, 'web/index.html', 'web/package.json',
                 'web/package-lock.json', 'web/tsconfig.json', 'web/public', 'web/src')
        if git('status', '--porcelain=v1', '--untracked-files=all', '--', *paths):
            raise ValueError('Commit the candidate inputs and rebuild web/dist before packaging.')
        if not set((*APP_FILES, *extra_inputs)).issubset(git('ls-tree', '-r', '--name-only', 'HEAD').splitlines()):
            raise ValueError('Candidate inputs are missing from Git HEAD.')
        return revision
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ValueError('Cannot read Git checkout provenance; source exports require --revision.') from exc


def candidate_identity(root, tag, revision, out, *, extra_inputs=(), git_env=None):
    version = TAG.fullmatch(tag)
    if not version or len(tag) > 48:
        raise ValueError('Expected a candidate tag such as v0.1.0-rc.1.')
    if not out.is_absolute():
        raise ValueError('--output-dir must be an absolute path.')
    if out.resolve().is_relative_to((root / 'web/dist').resolve()):
        raise ValueError('Output must be outside web/dist.')
    if revision is None:
        revision = git_revision(root, extra_inputs, git_env)
    elif (root / '.git').exists() or (root / '.git').is_symlink():
        raise ValueError('--revision is for a reviewed source export, not a Git checkout.')
    if not REVISION.fullmatch(revision):
        raise ValueError('Expected a full lowercase Git commit hash.')
    return version[1], revision


def release_files(root, version):
    payload = {name: read_regular(root, name) for name in APP_FILES}
    if tomllib.loads(payload['pyproject.toml'].decode())['project']['version'] != version:
        raise ValueError('Candidate tag does not match the project version.')
    payload.update(web_files(root))
    return payload


def build(tag, revision, out):
    version, revision = candidate_identity(ROOT, tag, revision, out)
    payload = release_files(ROOT, version)
    metadata = dict(schema_version=1, tag=tag, source_revision=revision, platform=PLATFORM,
                    python='3.12', files={name: hashlib.sha256(content).hexdigest()
                                          for name, content in payload.items()})
    payload['release.json'] = (json.dumps(metadata, indent=2, sort_keys=True) + '\n').encode()

    stem = f'lmdash-{tag}-{PLATFORM}'
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f'{stem}.tar.gz'
    with tempfile.TemporaryDirectory(dir=out) as temp:
        staged = Path(temp) / archive.name
        with staged.open('wb') as output, gzip.GzipFile(filename='', fileobj=output, mode='wb', mtime=0) as zipped:
            with tarfile.open(fileobj=zipped, mode='w', format=tarfile.USTAR_FORMAT) as tar:
                for name, content in sorted(payload.items()):
                    info = tarfile.TarInfo(f'{stem}/{name}')
                    info.size, info.mode = len(content), 0o644
                    tar.addfile(info, io.BytesIO(content))
        digest = hashlib.sha256(staged.read_bytes()).hexdigest()
        sidecar = staged.with_suffix('.gz.sha256')
        sidecar.write_text(f'{digest}  {archive.name}\n', encoding='ascii')
        staged.replace(archive)
        sidecar.replace(archive.with_suffix('.gz.sha256'))
    print(archive)
    print(archive.with_suffix('.gz.sha256'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True, help='Reviewed label (does not create a Git tag).')
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--revision', help='Full commit hash for a reviewed source export without .git.')
    args = parser.parse_args()
    try:
        build(args.tag, args.revision, args.output_dir)
    except (ValueError, OSError) as exc:
        parser.exit(1, f'Cannot build release: {exc}\n')


if __name__ == '__main__':
    main()
