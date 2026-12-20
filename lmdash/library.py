"""Local GGUF catalog. Only inspect metadata and the tensor directory, never weights."""
from contextlib import contextmanager, nullcontext
from functools import lru_cache, partial
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from threading import Lock
from time import monotonic
import uuid

from . import dflash
from .engine import REASONING_LEVELS, _starter_options, file_signature, validate_options
from .strata import validate_overrides
from .maya import validate_overrides as validate_maya_overrides


def _model_file_issue(model, signature=file_signature):
    changed = False
    for path in model['shards']:
        try:
            if signature(path) != model['file_signatures'].get(path):
                changed = True
        except (FileNotFoundError, NotADirectoryError):
            return 'missing', 'A model file is missing. Restore it at its saved path, then recheck it.'
        except (OSError, ValueError):
            return 'unreadable', 'A model file cannot be read. Check the file and its permissions, then recheck it.'
    if changed:
        return 'changed', 'File changed since it was added. Recheck it to use the current file.'
    return None


def _reasoning_effort(template):
    # Recognize an explicit template whitelist, not a name, architecture or
    # mention of reasoning_effort. Never execute templates during a scan.
    assignment = re.search(
        r'''\{%-?\s*set\s+(\w+)\s*=\s*reasoning_effort\s*\|\s*default\(\s*(['"])(\w+)\2\s*(?:,\s*true\s*)?\)\s*-?%\}''',
        template,
    )
    if not assignment:
        return None
    variable, _, default = assignment.groups()
    allowed = re.search(
        rf'\{{%-?\s*if\s+{variable}\s+not\s+in\s*[(\[]([^\])]+)[)\]]\s*-?%\}}\s*\{{\{{-?\s*raise_exception\(',
        template,
    )
    # Glimmer uses a validated name -> numeric strength map instead of a list.
    mapped = not allowed
    if mapped:
        allowed = re.search(
            r'\{%-?\s*set\s+reasoning_effort_map\s*=\s*\{([^{}]+)\}\s*-?%\}'
            rf'\s*\{{%-?\s*if\s+not\s*\({variable} is string and {variable} in reasoning_effort_map\)'
            r'\s*-?%\}\s*\{\{-?\s*raise_exception\(', template)
        if not allowed:
            return None
    declared = set()
    for item in allowed[1].split(','):
        if mapped:
            item, _, strength = item.partition(':')
            if not strength.strip().isdecimal():
                return None
        value = re.fullmatch(r'''\s*(['"])(\w+)\1\s*''', item)
        if not value:
            return None
        declared.add(value[2])
    if default not in declared or not declared.issubset(REASONING_LEVELS):
        return None
    return {'levels': [level for level in REASONING_LEVELS if level in declared], 'default': default}


class _Header:
    # Limit both traversal distance and work on variable-length items. Offsets from
    # the GGUF file never determine an allocation or a seek into tensor payloads.
    LIMIT = 64 << 20
    WIDTHS = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1,
              10: 8, 11: 8, 12: 8}

    def __init__(self, stream, size):
        self.stream = stream
        self.end = min(size, self.LIMIT)
        self.steps = 2_000_000

    def check(self, n):
        if n > self.end - self.stream.tell():
            raise ValueError('truncated GGUF or header exceeds inspection limit')

    def take(self, n):
        self.check(n)
        b = self.stream.read(n)
        if len(b) != n:
            raise ValueError('truncated GGUF')
        return b

    def num(self, n):
        return int.from_bytes(self.take(n), 'little')

    def skip(self, n):
        self.check(n)
        self.stream.seek(n, 1)

    def text(self):
        n = self.num(8)
        if n > 16384:
            raise ValueError('oversized GGUF identifier')
        return self.take(n).decode('utf-8')

    def skip_value(self, t, info, key):
        if t == 8:
            self.skip(self.num(8))
        elif t == 9:
            element, count = self.num(4), self.num(8)
            if key == 'dflash.target_layers':
                if element not in (4, 5) or not 1 <= count <= 1024:
                    raise ValueError('invalid DFlash target layers')
                info[key] = [self.num(4) for _ in range(count)]
            elif element == 8:
                if key == 'tokenizer.ggml.tokens':
                    info['vocab_size'] = count
                self.steps -= count
                if self.steps < 0:
                    raise ValueError('GGUF array exceeds inspection limit')
                for _ in range(count):
                    self.skip(self.num(8))
            elif element in self.WIDTHS:
                self.skip(self.WIDTHS[element] * count)
            else:
                raise ValueError('unknown GGUF array type')
        elif t in self.WIDTHS:
            self.skip(self.WIDTHS[t])
        else:
            raise ValueError('unknown GGUF metadata type')

    def inspect(self):
        if self.take(4) != b'GGUF' or self.num(4) not in (2, 3):
            raise ValueError('not a supported little-endian GGUF v2/v3 file')
        tensors, fields = self.num(8), self.num(8)
        if tensors > 131072 or fields > 16384:
            raise ValueError('GGUF directory exceeds inspection limit')
        info = {'tensor_count': tensors}
        for _ in range(fields):
            key, kind = self.text(), self.num(4)
            if key in ('split.count', 'split.no', 'split.tensors.count') and key in info:
                raise ValueError('duplicate GGUF split metadata')
            if kind == 8 and key in ('general.architecture', 'general.name', 'general.type', 'tokenizer.ggml.pre',
                                       'clip.vision.projector_type'):
                info[key] = self.text()
            elif kind == 8 and key == 'tokenizer.chat_template':
                size = self.num(8)
                if size <= 256 << 10:
                    info['reasoning_effort'] = _reasoning_effort(self.take(size).decode('utf-8', errors='replace'))
                else:
                    self.skip(size)
            elif kind == 4 and (key in dflash.FIELDS or key.endswith(
                    ('.nextn_predict_layers', '.block_count', '.embedding_length'))):
                info[key] = self.num(4)
            elif kind == 2 and key in ('split.count', 'split.no'):
                info[key] = self.num(2)
            elif kind == 5 and key == 'split.tensors.count':
                info[key] = self.num(4)
            else:
                self.skip_value(kind, info, key)
        for _ in range(tensors):
            name, dims = self.text(), self.num(4)
            if not 1 <= dims <= 4:
                raise ValueError('invalid tensor dimensions')
            if name in dflash.SHAPES:
                info[name] = [self.num(8) for _ in range(dims)]
                self.skip(12)
            else:
                self.skip(dims * 8 + 12)
            if '.nextn.' in name:
                info['nextn_tensor'] = name
        return info


_VERIFIED = 'Qwen3.5-9B-HauhauCS-Q4_K_M'
_ALIASES = {
    _VERIFIED: ('Qwen3.5 9B Uncensored · Q4_K_M', 'Qwen3.5-9B-Uncensored'),
    'Qwen3.8-27B-UD-Q4_K_M': ('Qwen3.8 27B · UD-Q4_K_M', 'Qwen3.8-27B-Q4_K_M'),
    'Qwen3.8-27B-Uncensored-HauhauCS-Aggressive-Q4_K_P':
        ('Qwen3.8 27B Uncensored · Q4_K_P', 'Qwen3.8-27B-Uncensored'),
}
_BASELINE, _PLAIN, _MTP = 'Verified 9B baseline', 'Suggested · untested', 'Suggested MTP · untested'
_CPU_STARTER = 'CPU starter'


def _parts(file):
    match = re.fullmatch(r'(.+)-(\d{5})-of-(\d{5})', file.stem)
    if not match:
        return file.stem, [file]
    base, number, count = match.groups()
    if not 1 <= int(number) <= int(count) <= 1024:
        raise ValueError('Invalid GGUF shard number or too many shards.')
    return base, [file.with_name(f'{base}-{i:05}-of-{count}{file.suffix}')
                  for i in range(1, int(count) + 1)]


def _model_id(first):
    return hashlib.sha256(str(first).encode()).hexdigest()


@lru_cache(maxsize=512)
def _inspect(path, device, inode, changed, size):
    with open(path, 'rb', opener=lambda p, f: os.open(p, f | getattr(os, 'O_NONBLOCK', 0))) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('not a regular file')
        if stream.read(4) != b'GGUF':
            raise ValueError('not a GGUF file')
        stream.seek(0)
        try:
            return _Header(stream, size).inspect()
        except ValueError as exc:
            return {'error': str(exc)}


def _info(path):
    signature = file_signature(path)
    return signature, _inspect(path, *signature)


def _projector(path, info):
    return ('mmproj' in path.stem.casefold() or info.get('general.architecture') == 'clip'
            or info.get('general.type') == 'mmproj')


def _attachment(path, info):
    return _projector(path, info) or info.get('general.architecture') == 'dflash'


def _siblings(directory, guard, deadline=None, *, nested=False):
    candidates, models, drafts = {}, set(), {}
    # On Windows the caller holds the model and every NTFS ancestor. Use
    # directory entries for names only; guard each literal before stat/open.
    with os.scandir(directory) as entries:
        for index, entry in enumerate(entries):
            if (guard or nested) and (index >= 4096 or deadline is not None and monotonic() >= deadline):
                return {}, set(), {}  # An incomplete listing cannot establish a family.
            p = directory / entry.name
            if not nested and entry.name == 'dflash':
                try:
                    if guard:
                        from .windows_profile import hold_local_directory
                        source = hold_local_directory(p)
                    elif entry.is_dir(follow_symlinks=False):
                        source = nullcontext(p)
                    else:
                        continue
                    with source as held:
                        drafts.update(_siblings(held, guard, deadline, nested=True)[2])
                except (OSError, ValueError):
                    pass  # An inaccessible attachment must not block plain launch.
                continue
            if p.suffix.casefold() != '.gguf':
                continue
            try:
                with guard(p) if guard else nullcontext(p) as checked:
                    sig, info = _info(checked)
                if 'error' not in info:
                    if info.get('general.architecture') == 'dflash':
                        if len(_parts(p)[1]) == 1:
                            drafts[str(p)] = sig, info
                    elif _projector(p, info):
                        if not guard or info.get('general.architecture') == 'clip' or info.get('general.type') == 'mmproj':
                            candidates[str(p)] = sig, info.get('clip.vision.projector_type')
                    else:
                        models.add(_parts(p)[0])
            except (ValueError, OSError):
                continue
    return candidates, models, drafts


def _projectors(model_stem, candidates, models):
    if len(models) <= 1 and (not models or model_stem in models):
        return candidates
    # In mixed folders, a bare mmproj-F16 says nothing about which model it
    # belongs to. Only offer projectors whose own family prefix matches.
    compatible = {}
    for path, sig in candidates.items():
        prefix, sep, _ = Path(path).stem.casefold().partition('mmproj')
        prefix = prefix.rstrip('-_. ')
        if sep and prefix and (model_stem.casefold() + '-').startswith(prefix + '-'):
            compatible[path] = sig
    return compatible


def _seed(stem, model, *, basic, default_port, starter):
    fallback = re.sub(r'[^\w.+\-]+', '-', stem).strip('-.+')[:128] or 'local-model'
    if basic:
        options = _starter_options(model) if starter else dict(alias=fallback, context=2048, gpu_layers='0')
        return {_CPU_STARTER: validate_options(options, basic=True, default_port=default_port)}
    verified = stem == _VERIFIED and model['architecture'] == 'qwen35' and model['mtp'] == 'absent'
    alias = _ALIASES.get(stem, (stem, fallback))[1]
    options = dict(alias=alias,
                   context=65000 if verified else 8192, cache_k='q4_0' if verified else 'q8_0',
                   cache_v='q4_0' if verified else 'q8_0', reasoning='off', gpu_layers='all',
                   temperature=1.0, top_k=20, top_p=0.95, min_p=0, repeat_penalty=1.0,
                   mtp=False, draft_max=2, projector='', port=8080)
    seeds = {_BASELINE if verified else _PLAIN: options}
    if model['mtp'] == 'present':
        seeds[_MTP] = dict(options, mtp=True)
    return seeds


class Library:
    def __init__(self, db_path: Path, root: Path | None, *, basic: bool = False, default_port: int = 8080,
                 check_catalog=None, open_local_file=None):
        self.db_path = Path(db_path)
        self.root = root if open_local_file or root is None else Path(root).expanduser().resolve()
        self.basic, self.default_port = basic, default_port
        self._check_catalog = check_catalog
        self._catalog_guard = Lock() if check_catalog is not None else nullcontext()
        self._open_local_file = open_local_file
        if self._check_catalog is None:
            self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                os.close(os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass  # Leave original catalog permissions and contents intact.
        with self._db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS removed_models(model_id TEXT PRIMARY KEY REFERENCES models(id));
                CREATE TABLE IF NOT EXISTS presets(id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL REFERENCES models(id), name TEXT NOT NULL COLLATE NOCASE,
                    options TEXT NOT NULL, UNIQUE(model_id, name));
                CREATE TABLE IF NOT EXISTS strata_presets(id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
                    options TEXT NOT NULL, customized INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(model_id, name));
                CREATE TABLE IF NOT EXISTS maya_presets(id TEXT PRIMARY KEY,
                    model_id TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
                    options TEXT NOT NULL, customized INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(model_id, name));
            ''')
            db.execute('BEGIN IMMEDIATE')
            if not any(r['name'] == 'customized' for r in db.execute('PRAGMA table_info(presets)')):
                db.execute('ALTER TABLE presets ADD COLUMN customized INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def _db(self):
        # On Windows preflight the fixed database and sidecar paths. Serialize
        # their validation with this process's SQLite opens and closes.
        with self._catalog_guard:
            if self._check_catalog is not None:
                self._check_catalog()
            db = sqlite3.connect(self.db_path, timeout=12)
            try:
                db.row_factory = sqlite3.Row
                db.execute('PRAGMA foreign_keys=ON')
                with db:
                    yield db
            finally:
                db.close()

    def _file_operation(self, path, read):
        if self._open_local_file is None:
            return read(path)
        with self._open_local_file(path) as checked:
            return read(checked)

    def add(self, path: str, *, starter: bool = False) -> dict:
        # Only guided Add after asset verification opts into the starter defaults.
        # A matching filename alone must not change an imported model's preset.
        model = self._index(path, starter=starter)
        assert model is not None  # Explicit Add always indexes, including removed models.
        return model

    def recheck(self, path: str, model_id: str) -> dict | None:
        return self._index(path, expected_id=model_id)

    def _index(self, path: str, *, discover=False, expected_id=None, starter=False) -> dict | None:
        if self._open_local_file is None:
            # Preserve logical filenames of GGUF snapshots symlinked to blobs.
            p = Path(path).expanduser()
            file = p.parent.resolve() / p.name
            if file.suffix.casefold() != '.gguf' or not file.is_file():
                raise ValueError('Choose an existing regular .gguf file.')
            source = nullcontext(file)
        else:
            # Guard the original literal before normalization. Keep the model and
            # its ancestors held from classification through sibling discovery.
            if Path(path).suffix.casefold() != '.gguf':
                raise ValueError('Choose an existing regular .gguf file.')
            source = self._open_local_file(path)
        try:
            with source as file:
                return self._index_file(file, discover, expected_id, starter=starter)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f'Unable to inspect GGUF: {exc}') from exc

    def _index_file(self, file, discover, expected_id, *, siblings=None, deadline=None, starter=False):
        _, selected = _info(file)
        if selected.get('general.architecture') == 'dflash':
            raise ValueError('A DFlash drafter is an attachment. Add the target model instead.')
        if _projector(file, selected):
            raise ValueError('A projector is an attachment, not a launchable model.')
        name, parts = _parts(file)
        info, signatures, size, problems = {}, {}, 0, []
        split = self._open_local_file is not None and len(parts) > 1
        tensors = 0
        for index, part in enumerate(parts):
            if deadline is not None and monotonic() >= deadline:
                raise TimeoutError('Scan time limit reached while inspecting shards.')
            try:
                sig, header = self._file_operation(part, _info)
                signatures[str(part)] = sig
                size += sig[-1]
                if 'error' in header:
                    problems.append(f'{part.name}: {header["error"]}')
                if split:
                    tensors += header.get('tensor_count', 0)
                    for key in ('general.name', 'split.tensors.count'):
                        if key in info and key in header and header[key] != info[key]:
                            problems.append(f'{part.name}: inconsistent {key} across shards.')
                if split and (
                        not {'split.count', 'split.no'} <= header.keys() or _attachment(part, header)):
                    problems.append(f'{part.name}: expected a numbered model shard with split metadata.')
                if header.get('split.count', len(parts)) != len(parts) or header.get('split.no', index) != index:
                    problems.append(f'{part.name}: shard numbering disagrees with its GGUF metadata.')
                if ('general.architecture' in header and 'general.architecture' in info and
                        header['general.architecture'] != info['general.architecture']):
                    problems.append(f'{part.name}: shard architectures do not match.')
                info.update(header)
            except (OSError, ValueError) as exc:
                problems.append(f'{part.name}: {exc}')
        if split and info.get('split.tensors.count', tensors) != tensors:
            problems.append('The shard set does not contain the declared tensor count.')
        try:
            projectors, models, drafts = siblings or _siblings(file.parent, self._open_local_file)
            candidates = _projectors(name, projectors, models)
        except (OSError, ValueError):
            if self._open_local_file is None:
                raise
            candidates, drafts = {}, {}  # Missing directory listing rights need not block text.
        file = parts[0]
        arch = info.get('general.architecture', 'unknown')
        layer_key = f'{arch}.nextn_predict_layers'
        layers = info.get(layer_key, 0)
        tensor = info.get('nextn_tensor')
        if problems or arch == 'unknown':
            mtp, evidence = 'unknown', '; '.join(problems) or 'No architecture metadata.'
        elif layers and tensor:
            mtp, evidence = 'present', f'{layer_key}={layers}; tensor {tensor}'
        elif layers or tensor:
            mtp, evidence = 'unknown', f'Incomplete evidence: {layer_key}={layers}; nextn tensor: {tensor or "not found"}.'
        else:
            mtp, evidence = 'absent', 'No positive nextn_predict_layers or .nextn. tensor found in the GGUF directory.'
        model_id = _model_id(file)
        display = name if self.basic else _ALIASES.get(name, (name,))[0]
        model = dict(id=model_id, name=display, path=str(file), size_bytes=size,
                     gguf_name=info.get('general.name'), pre_tokenizer=info.get('tokenizer.ggml.pre'),
                     architecture=arch, mtp=mtp, mtp_evidence=evidence, available=not problems,
                     file_signatures=signatures, shards=list(map(str, parts)),
                     reasoning_effort=info.get('reasoning_effort'),
                     projectors=sorted(candidates), projector_signatures={p: v[0] for p, v in candidates.items()},
                     projector_types={p: v[1] for p, v in candidates.items() if v[1]})
        model['drafters'] = [dict(path=p, **match) for p, (_, header) in sorted(drafts.items())
                             if not problems and (match := dflash.match(info, header))]
        model['drafter_signatures'] = {d['path']: drafts[d['path']][0] for d in model['drafters']}
        # b13504 load_tensors reports block_count plus the output layer.
        if arch != 'unknown' and (blocks := info.get(f'{arch}.block_count')):
            model['block_count'] = blocks
        if problems:
            model['error'] = '; '.join(problems)
        if deadline is not None and monotonic() >= deadline:
            raise TimeoutError('Scan time limit reached while inspecting the model.')
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT data FROM models WHERE id=?', (model_id,)).fetchone()
            if expected_id is not None and (prior is None or expected_id != model_id):
                return None
            removed = db.execute('SELECT 1 FROM removed_models WHERE model_id=?', (model_id,)).fetchone()
            if removed and (discover or expected_id is not None):
                return None  # A scan or recheck racing a removal must not undo it.
            if prior is not None:
                # Refresh evidence, not identity or presets. Automatic seeds
                # from earlier releases are pinned just like user-saved rows.
                model['name'] = json.loads(prior['data'])['name']
                db.execute('UPDATE models SET data=? WHERE id=?', (json.dumps(model), model_id))
            else:
                db.execute('INSERT INTO models VALUES (?, ?)', (model_id, json.dumps(model)))
                seeds = _seed(name, model, basic=self.basic, default_port=self.default_port, starter=starter)
                for label, options in seeds.items():
                    db.execute('INSERT INTO presets(id, model_id, name, options) VALUES (?, ?, ?, ?)',
                               (str(uuid.uuid4()), model_id, label, json.dumps(options)))
            if removed:
                db.execute('DELETE FROM removed_models WHERE model_id=?', (model_id,))
        return model

    def remove(self, model_ids: list[str]) -> bool:
        # Mark only existing GGUF records, as a group. Keep all files and presets.
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if any(db.execute('SELECT 1 FROM models WHERE id=?', (model_id,)).fetchone() is None
                   for model_id in model_ids):
                return False
            db.executemany('INSERT OR IGNORE INTO removed_models(model_id) VALUES (?)',
                           ((model_id,) for model_id in model_ids))
        return True

    def scan(self):
        if self.root is None:
            raise ValueError('No GGUF folder configured. Add a GGUF by path first, or configure a model folder.')
        seen, errors = set(), []
        with self._db() as db:
            removed = {r[0] for r in db.execute('SELECT model_id FROM removed_models')}
        if self._open_local_file:
            return self._scan_local(self.root, removed)
        external = (Path(p) for m in self.models() if not Path(m['path']).is_relative_to(self.root)
                    for p in m['shards'] if Path(p).is_file())
        for p in chain(self.root.rglob('*.[Gg][Gg][Uu][Ff]'), external):
            try:
                p = p.parent.resolve() / p.name
                first = _parts(p)[1][0]
                if first in seen or _model_id(first) in removed or _attachment(p, _info(p)[1]):
                    continue
                if self._index(str(p), discover=True) is not None:
                    seen.add(first)
            except (ValueError, OSError, RuntimeError) as exc:
                errors.append(f'{p}: {exc}')
        return {'scanned': len(seen), 'errors': errors}

    def _scan_local(self, root, removed):
        from .windows_profile import hold_local_directory

        pending, seen, errors = [(root, 0)], set(), []
        remaining, deadline = 8192, monotonic() + 20
        while pending:
            if monotonic() >= deadline or len(errors) >= 64:
                errors.append('Scan limit reached. Choose a smaller folder or add files directly.')
                break
            directory, depth = pending.pop()
            try:
                with hold_local_directory(directory) as held, os.scandir(held) as entries:
                    siblings = None
                    for entry in entries:
                        if remaining <= 0 or monotonic() >= deadline or len(errors) >= 64:
                            errors.append('Scan limit reached. Choose a smaller folder or add files directly.')
                            return {'scanned': len(seen), 'errors': errors}
                        remaining -= 1
                        path = held / entry.name
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if depth >= 16:
                                    errors.append(f'{path}: subfolder depth limit reached.')
                                else:
                                    pending.append((path, depth + 1))
                                continue
                            if path.suffix.casefold() != '.gguf':
                                continue
                            first = _parts(path)[1][0]
                            if first in seen or _model_id(first) in removed:
                                continue
                            with self._open_local_file(path) as file:
                                if _attachment(file, _info(file)[1]):
                                    continue
                                if siblings is None:
                                    siblings = _siblings(held, self._open_local_file, deadline)
                                model = self._index_file(file, True, None, siblings=siblings, deadline=deadline)
                            if model is not None:
                                seen.add(first)
                                if not model['available']:
                                    errors.append(model['error'][:512])
                        except (OSError, ValueError, RuntimeError) as exc:
                            errors.append(f'{path}: {exc}'[:512])
            except (OSError, ValueError) as exc:
                errors.append(f'{directory}: {exc}'[:512])
                if len(errors) >= 64:
                    errors.append('Too many inaccessible folders. Scan stopped.')
                    break
        return {'scanned': len(seen), 'errors': errors}

    def has_records(self) -> bool:
        """Whether the catalog has been populated, even if all entries are hidden."""
        with self._db() as db:
            return db.execute('SELECT 1 FROM models LIMIT 1').fetchone() is not None

    def models(self) -> list[dict]:
        with self._db() as db:
            models = [json.loads(r[0]) for r in db.execute('''SELECT data FROM models
                WHERE NOT EXISTS (SELECT 1 FROM removed_models WHERE model_id=models.id)''')]
        # Older scans could index a drafter as a standalone model. Keep the saved rows, not the target.
        visible = (m for m in models if m.get('architecture') != 'dflash')
        return sorted(map(self._check_files, visible), key=lambda m: (m['name'].casefold(), m['path']))

    def removed_model(self, model_id: str) -> dict | None:
        """Find a retained record for recovery of an existing managed run."""
        with self._db() as db:
            row = db.execute('''SELECT data FROM models JOIN removed_models ON model_id=models.id
                WHERE models.id=?''', (model_id,)).fetchone()
        return self._check_files(json.loads(row[0])) if row is not None else None

    def _check_files(self, model):
        if (issue := _model_file_issue(model, lambda p: self._file_operation(p, file_signature))) is not None:
            kind, reason = issue
            model.update(available=False, mtp='unknown', mtp_evidence=reason,
                         error=reason, file_issue=kind, reasoning_effort=None)
        elif 'reasoning_effort' not in model:  # Catalogs indexed before effort support.
            model['reasoning_effort'] = None
            if model['available']:
                try:
                    model['reasoning_effort'] = self._file_operation(model['path'], _info)[1].get('reasoning_effort')
                except (ValueError, OSError):
                    pass
        def current(path, signatures):
            try:
                return self._file_operation(path, file_signature) == signatures.get(path)
            except (ValueError, OSError):
                return False
        model['projectors'] = [p for p in model['projectors']
                               if (not self._open_local_file or Path(p).parent == Path(model['path']).parent)
                               and current(p, model['projector_signatures'])]
        model['drafters'] = [d for d in model.get('drafters', []) if model['available']
                             and dflash.local_drafter(model['path'], d['path'])
                             and current(d['path'], model.get('drafter_signatures', {}))]
        return model

    def _preset_store(self, model_id):
        if model_id.startswith('strata:'):
            return 'strata_presets', validate_overrides
        if model_id.startswith('maya:'):
            return 'maya_presets', validate_maya_overrides
        return 'presets', partial(validate_options, basic=self.basic, default_port=self.default_port)

    def presets(self, model_id: str) -> list[dict]:
        table, _ = self._preset_store(model_id)
        with self._db() as db:
            rows = db.execute(f'SELECT id, model_id, name, options FROM {table} WHERE model_id=? ORDER BY rowid', (model_id,))
            return [dict(dict(r), options=json.loads(r['options'])) for r in rows]

    def save_preset(self, model_id: str, name: str, options: dict, *, create_only=False) -> dict:
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or not name.isprintable():
            raise ValueError('Preset name must contain 1–100 printable characters.')
        name = name.strip()
        table, validate = self._preset_store(model_id)
        reserved = (_BASELINE, _PLAIN, _MTP)
        if table == 'presets' and self.basic:
            reserved += (_CPU_STARTER,)
        if name.casefold() in {s.casefold() for s in reserved}:
            raise ValueError('Choose a different name; that name is reserved for a supplied preset.')
        options = validate(options)
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if table == 'presets' and not db.execute('SELECT 1 FROM models WHERE id=?', (model_id,)).fetchone():
                raise ValueError('Unknown model ID.')
            conflict = 'NOTHING' if create_only else 'UPDATE SET options=excluded.options'
            row = db.execute(f'''INSERT INTO {table}(id, model_id, name, options) VALUES (?, ?, ?, ?)
                ON CONFLICT(model_id, name) DO {conflict}
                RETURNING id, model_id, name''', (str(uuid.uuid4()), model_id, name, json.dumps(options))).fetchone()
            if row is None:
                raise RuntimeError('A preset already has that name. Choose another name or use Save to update the selected preset.')
            return dict(row, options=options)

    def update_preset(self, model_id: str, preset_id: str, options: dict) -> dict | None:
        table, validate = self._preset_store(model_id)
        options = validate(options)
        with self._db() as db:
            row = db.execute(f'''UPDATE {table} SET options=?, customized=1
                WHERE model_id=? AND id=? RETURNING id, model_id, name''',
                (json.dumps(options), model_id, preset_id)).fetchone()
            return dict(row, options=options) if row is not None else None
