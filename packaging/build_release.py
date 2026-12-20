"""Assemble a Linux x86-64 candidate from reviewed source and a fresh Vite build."""

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import tomllib

# Allow the builder to run with Python's isolated mode.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_web import ROOT, git_source, hashes, verified_web

PLATFORM = 'linux-x86_64'
TAG = re.compile(r'v([0-9]+\.[0-9]+\.[0-9]+)(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?')
# New modules/public assets must be reviewed and added here explicitly.
APP_FILES = (
    'install.py', 'pyproject.toml', 'uv.lock', 'README.md', 'SETUP.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md',
    'examples/config.example.toml',
    'packaging/install_user.py', 'packaging/lmdash.svg',
    'lmdash/__init__.py', 'lmdash/__main__.py', 'lmdash/_listener_metadata.py', 'lmdash/adapters.py',
    'lmdash/api.py', 'lmdash/endpoints.py', 'lmdash/integration_metadata.py', 'lmdash/engine.py', 'lmdash/dflash.py', 'lmdash/library.py', 'lmdash/locks.py',
    'lmdash/maya.py', 'lmdash/runs.py', 'lmdash/runtime_capabilities.py', 'lmdash/services.py', 'lmdash/settings.py', 'lmdash/setup.py',
    'lmdash/llama_discovery.py', 'lmdash/setup_dashboard.py', 'lmdash/starter_assets.py', 'lmdash/strata.py', 'lmdash/supervisor.py', 'lmdash/telemetry.py',
)


def candidate_inputs(root, tag, out, stage, *, extra_inputs=()):
    version = TAG.fullmatch(tag)
    if not version or len(tag) > 48:
        raise ValueError('Expected a candidate tag such as v0.1.0-rc.1.')
    if not out.is_absolute():
        raise ValueError('--output-dir must be an absolute path.')
    if not stage.is_absolute() or stage.resolve().is_relative_to(root.resolve()):
        raise ValueError('--web-build must be an absolute path outside the checkout.')
    if any(out.resolve().is_relative_to(p.resolve()) for p in (root / 'web/dist', stage)):
        raise ValueError('Package output must be outside web/dist and the frontend stage.')
    revision, source, _ = git_source(root)
    required = {*APP_FILES, *extra_inputs, 'web/package-lock.json', 'web/public/mark.svg',
                'packaging/build_web.py', 'packaging/build_release.py'}
    if missing := required - source.keys():
        raise ValueError(f'Candidate inputs are missing from Git HEAD: {sorted(missing)}')
    if tomllib.loads(source['pyproject.toml'].decode())['project']['version'] != version[1]:
        raise ValueError('Candidate tag does not match the project version.')
    payload = {name: source[name] for name in APP_FILES}
    payload.update(verified_web(stage, revision, source))
    return version[1], revision, payload, {name: source[name] for name in extra_inputs}


def build(tag, out, stage):
    _, revision, payload, _ = candidate_inputs(ROOT, tag, out, stage)
    metadata = dict(schema_version=1, tag=tag, source_revision=revision, platform=PLATFORM,
                    python='3.12', files=hashes(payload))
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
    parser.add_argument('--web-build', required=True, type=Path, help='Absolute stage from build_web.py.')
    args = parser.parse_args()
    try:
        build(args.tag, args.output_dir, args.web_build)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(1, f'Cannot build release: {exc}\n')


if __name__ == '__main__':
    main()
