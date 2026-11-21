"""Construct local llama-server argv. This module does not launch inference."""
from functools import lru_cache
import os
from pathlib import Path
import re
import stat
import subprocess


@lru_cache(maxsize=16)
def _probe(path, fingerprint):
    """Cache successful probes by executable identity, not just the pathname."""
    def run(flag):
        result = subprocess.run([path, flag], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=6, check=True, text=True, errors='replace')
        return result.stdout

    version_text, help_text = run('--version'), run('--help')
    lines = [s.strip() for s in version_text.splitlines() if s.strip()]
    version = next((s for s in lines if s.startswith('version:')), lines[-1] if lines else '')
    flags, mtp_type = set(), False
    for line in help_text.splitlines():
        # Only recognize declarations, not flags casually mentioned in help prose.
        declaration = re.match(r'^(-[\w-]+(?:,\s*-[\w-]+)*)\b', line)
        if declaration:
            names = re.findall(r'-[\w-]+', declaration[1])
            flags.update(names)
            if '--spec-type' in names:
                mtp_type = bool(re.search(r'(?<![\w-])draft-mtp(?![\w-])', line))
    if not flags or not version:
        raise ValueError('llama-server returned no recognizable version or option declarations.')
    return version, tuple(sorted(flags)), mtp_type and '--spec-draft-n-max' in flags


def capabilities(binary: Path) -> dict:
    try:
        path = Path(binary).expanduser().resolve(strict=True)
        st = path.stat()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError('Not an executable file.')
        version, flags, mtp = _probe(str(path), (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size))
        return dict(available=True, version=version, mtp=mtp, flags=list(flags),
                    reasoning_effort='--reasoning-effort' in flags)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        return dict(available=False, version='', mtp=False, flags=[], reasoning_effort=False,
                    error=f'Cannot probe llama-server at {binary}: {exc}')


_INTEGER = {'context': (1, 2_097_152), 'draft_max': (1, 64), 'port': (1, 65535),
            'top_k': (0, 1_000_000)}
_REAL = {'temperature': (0, 10), 'top_p': (0, 1), 'min_p': (0, 1), 'repeat_penalty': (0, 10)}
_CACHES = 'f32 f16 bf16 q8_0 q4_0 q4_1 iq4_nl q5_0 q5_1'.split()
_CHOICE = {'cache_k': _CACHES, 'cache_v': _CACHES, 'reasoning': ('off', 'on', 'auto')}
REASONING_LEVELS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max')
_REQUIRED = (_INTEGER.keys() | _REAL.keys() | _CHOICE.keys() | {'alias', 'gpu_layers', 'mtp', 'projector'}) - {'port'}


def validate_options(options: dict) -> dict:
    """Strict JSON types and bounded values, shared with preset storage."""
    if not isinstance(options, dict):
        raise ValueError('Options must be an object.')
    extra = options.keys() - (_REQUIRED | {'port', 'reasoning_budget', 'reasoning_effort'})
    missing = _REQUIRED - options.keys()
    if extra or missing:
        raise ValueError(('Unknown options: ' + ', '.join(sorted(map(str, extra)))) if extra else
                         ('Missing options: ' + ', '.join(sorted(missing))))
    o = {'port': 8080, **options}
    for key, (low, high) in {**_INTEGER, **_REAL}.items():
        types = (int,) if key in _INTEGER else (int, float)
        if type(o[key]) not in types or not low <= o[key] <= high:
            raise ValueError(f'{key} must be {"an integer" if key in _INTEGER else "a number"} from {low} to {high}.')
    for key, values in _CHOICE.items():
        if o[key] not in values:
            raise ValueError(f'{key} must be one of: {", ".join(values)}.')
    if type(o['mtp']) is not bool:
        raise ValueError('mtp must be a boolean.')
    if not isinstance(o['alias'], str) or not re.fullmatch(r'[\w][\w .:/+\-]{0,127}', o['alias']):
        raise ValueError('alias must be a single model name (1–128 letters, numbers, spaces, or .:/+_-).')
    layers = o['gpu_layers']
    if layers != 'all' and not (isinstance(layers, str) and re.fullmatch(r'[0-9]{1,4}', layers)):
        raise ValueError('gpu_layers must be "all" or 0–9999 as a string.')
    budget = o.get('reasoning_budget')
    if budget is not None and (type(budget) is not int or not 0 <= budget <= o['context']):
        raise ValueError('reasoning_budget must be null or an integer between 0 and context.')
    effort = o.get('reasoning_effort')
    if effort is not None and effort not in REASONING_LEVELS:
        raise ValueError('reasoning_effort must be null or a supported template level.')
    if effort is not None and o['reasoning'] == 'off':
        raise ValueError('Reasoning effort cannot be set when reasoning is off.')
    if not isinstance(o['projector'], str) or '\x00' in o['projector']:
        raise ValueError('projector must be a file path or an empty string.')
    return o


def _readable(path):
    try:
        return Path(path).is_absolute() and Path(path).is_file() and os.access(path, os.R_OK)
    except (TypeError, ValueError, OSError):
        return False


def file_signature(path):
    st = Path(path).stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError('not a regular file')
    return [st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size]


def files_current(signatures):
    try:
        return all(file_signature(path) == saved for path, saved in signatures.items())
    except (OSError, ValueError):
        return False


def build_argv(binary: Path, model: dict, options: dict) -> list[str]:
    o = validate_options(options)
    if not model.get('available') or not all(_readable(p) for p in [model.get('path'), *model.get('shards', [])]):
        raise ValueError('Model unavailable: a model file or shard is missing, unreadable or invalid.')
    if not files_current(model.get('file_signatures', {})):
        raise ValueError('Model files have changed since inspection. Rescan before launching.')
    if o['projector'] and (o['projector'] not in model.get('projectors', []) or not _readable(o['projector'])):
        raise ValueError('Select an available projector listed for this model.')
    if o['projector'] and 'projector_signatures' in model:
        if not files_current({o['projector']: model['projector_signatures'].get(o['projector'])}):
            raise ValueError('The selected projector has changed since inspection. Rescan before launching.')
    caps = capabilities(binary)
    if not caps['available']:
        raise ValueError(caps['error'])
    argv = [str(Path(binary).expanduser().resolve()), '-m', model['path'], '--alias', o['alias'],
            '-c', str(o['context']), '-ctk', o['cache_k'], '-ctv', o['cache_v'],
            '--jinja', '--reasoning', o['reasoning'], '--reasoning-preserve',
            '-ngl', o['gpu_layers'], '-np', '1', '--temp', str(o['temperature']),
            '--top-k', str(o['top_k']), '--top-p', str(o['top_p']), '--min-p',
            str(o['min_p']), '--repeat-penalty', str(o['repeat_penalty']), '-fa',
            'on', '--metrics', '--cors-origins', 'localhost', '--host', '127.0.0.1',
            '--port', str(o['port'])]
    if o['mtp']:
        if model.get('mtp') != 'present':
            raise ValueError('MTP requires verified next-token prediction metadata and tensors for this model.')
        if not caps['mtp']:
            raise ValueError('This llama-server build does not advertise draft-mtp with --spec-draft-n-max.')
        argv.extend(['--spec-type', 'draft-mtp', '--spec-draft-n-max', str(o['draft_max'])])
    if o['projector']:
        argv.extend(['--mmproj', o['projector']])
    if o.get('reasoning_budget') is not None:
        argv.extend(['--reasoning-budget', str(o['reasoning_budget'])])
    if (effort := o.get('reasoning_effort')) is not None:
        if effort not in (model.get('reasoning_effort') or {}).get('levels', []):
            raise ValueError('This reasoning effort is not confirmed by the model’s chat template.')
        argv.extend(['--reasoning-effort', effort])
    missing = [s for s in argv if s.startswith('-') and s not in caps['flags']]
    if missing:
        raise ValueError('llama-server does not advertise: ' + ', '.join(missing))
    return argv
