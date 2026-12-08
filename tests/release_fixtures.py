"""Local committed source and minimal allowlisted UI for builder tests."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tomllib

ROOT = Path(__file__).resolve().parents[1]
NODE_VERSION = '22.23.4'
PROJECT_VERSION = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']


def git(root, *args):
    return subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null', *args], cwd=root, text=True).strip()


def commit(source):
    git(source, 'add', '-u')
    git(source, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
    return git(source, 'rev-parse', 'HEAD')


def candidate_source(source):
    source.mkdir()
    for name in ('lmdash', 'packaging', 'examples', 'web/public'):
        shutil.copytree(ROOT / name, source / name, ignore=shutil.ignore_patterns('__pycache__'))
    for name in ('install.py', 'pyproject.toml', 'uv.lock', 'README.md', 'SETUP.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copyfile(ROOT / name, source / name)
    (source / '.gitignore').write_text('/web/dist/\n/web/node_modules/\n/web/.env.local\n')
    (source / 'frontend-config.txt').write_text('committed root input')
    package = {'name': 'lmdash-fixture', 'version': '1.0.0', 'scripts': {'build': 'node build.cjs'}}
    (source / 'web/package.json').write_text(json.dumps(package))
    (source / 'web/package-lock.json').write_text(json.dumps({
        'name': package['name'], 'version': package['version'], 'lockfileVersion': 3,
        'packages': {'': {'name': package['name'], 'version': package['version']}},
    }))
    (source / 'web/build.cjs').write_text('''const fs = require('node:fs');
if (fs.existsSync('.env.local') || fs.existsSync('dist') || fs.existsSync('node_modules/untracked')) {
  throw Error('untracked input made it into the build');
}
fs.mkdirSync('dist/assets', {recursive: true});
fs.copyFileSync('public/mark.svg', 'dist/mark.svg');
fs.writeFileSync('dist/index.html', '<link href="/mark.svg"><link href="/assets/index-abcDEF02.css"><script src="/assets/index-abcDEF01.js"></script>');
fs.writeFileSync('dist/assets/index-abcDEF01.js', fs.readFileSync('../frontend-config.txt'));
fs.writeFileSync('dist/assets/index-abcDEF02.css', 'body {}');
''')
    git(source, 'init', '-q')
    git(source, 'add', '.')
    commit(source)
    return source


def map_bytes(files):
    return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


def output_hashes(dist):
    return map_bytes({f'web/dist/{p.relative_to(dist).as_posix()}': p.read_bytes()
                      for p in sorted(dist.rglob('*')) if p.is_file()})


def synthetic_stage(source, stage):
    """Model a stage without a Node dependency in package-format unit tests."""
    dist = stage / 'dist'
    assets = dist / 'assets'
    assets.mkdir(parents=True)
    (assets / 'index-abcDEF01.js').write_text((source / 'frontend-config.txt').read_text())
    (assets / 'index-abcDEF02.css').write_text('body {}')
    (dist / 'index.html').write_text(
        '<link href="/mark.svg"><link href="/assets/index-abcDEF02.css">'
        '<script src="/assets/index-abcDEF01.js"></script>')
    shutil.copyfile(source / 'web/public/mark.svg', dist / 'mark.svg')
    stamp = dict(schema_version=1, source_revision=git(source, 'rev-parse', 'HEAD'), node_version=NODE_VERSION,
                 inputs=map_bytes({name: (source / name).read_bytes() for name in git(source, 'ls-files').splitlines()}),
                 outputs=output_hashes(dist))
    (stage / 'provenance.json').write_text(json.dumps(stamp))
    return stage
