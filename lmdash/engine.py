"""Construct local llama-server argv. This module does not launch inference."""
from collections.abc import Iterator
from functools import lru_cache
import os
from pathlib import Path
import re
import stat
import subprocess
from typing import Any, NamedTuple

from .dflash import local_drafter

_OLD_STARTER = 'version: 1.0.0-dev (build 12359, commit b1b770d90)'
STARTER_VERSION = 'version: 1.2.0-dev (build 13504, commit 53e4a1aa6)'


def _version_line(output: str) -> str:
    lines = [s.strip() for s in output.splitlines() if s.strip()]
    return next((s for s in lines if s.startswith('version:')), lines[-1] if lines else '')


def _help_options(output: str, *, pinned: bool) -> tuple[set[str], set[str]]:
    flags, types = set(), set()
    # A wrapped comma-separated type list can continue on an indented line.
    output = re.sub(r',\r?\n[ \t]+(?=[a-z])', ',', output)
    for line in output.splitlines():
        # b13504 starts every declaration at column zero. Its wrapped help
        # descriptions can themselves begin with a flag at column 40.
        if not pinned and len(line) - len(line.lstrip()) <= 8:
            line = line.lstrip()
        if declaration := re.match(r'^(-[\w-]+(?:,\s*-[\w-]+)*)(?=\s|$)', line):
            names = re.findall(r'-[\w-]+', declaration[1])
            flags.update(names)
            if '--spec-type' in names:
                choices = line[declaration.end():].strip().split()
                if choices:
                    types.update(choices[0].split(','))
    return flags, types


_WEBUI_ON = ('--webui', '--ui')
_WEBUI_OFF = ('--no-webui', '--no-ui')


class LlamaCapabilities(NamedTuple):
    version: str
    flags: tuple[str, ...]
    mtp: bool
    dflash: bool = False
    dflash2: bool = False

    def drafting(self):
        return dict(dflash=self.dflash, dflash2=self.dflash2,
                    draft_sampling='--spec-draft-sampling' in self.flags)

    def describe(self, *, verified: bool = False) -> dict:
        version = self.version
        if verified and not re.fullmatch(r'version: (?:\d+\.\d+\.\d+(?:-dev)? )?\(build \d+, commit [0-9a-f]+\)', version):
            # A fork may print arbitrary text in --version. Never pass it through
            # to a fresh dashboard; keep the original only for internal policy.
            version = ''
        return dict(available=True, version=version, flags=list(self.flags), mtp=self.mtp, **self.drafting(),
                    webui=not set(self.flags).isdisjoint(_WEBUI_ON),
                    reasoning_effort='--reasoning-effort' in self.flags)


def parse_capabilities(version_output: str, help_output: str) -> LlamaCapabilities:
    version = _version_line(version_output)
    flags, types = _help_options(help_output, pinned=version == STARTER_VERSION)
    mtp = 'draft-mtp' in types and '--spec-draft-n-max' in flags
    draft = {'-md', '--spec-draft-n-max', '--spec-draft-ngl', '--spec-draft-device', '-ctkd', '-ctvd'} <= flags
    classic = draft and 'draft-dflash' in types
    second = draft and 'draft-dflash2' in types
    return LlamaCapabilities(version, tuple(sorted(flags)), mtp, classic, second)


def file_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    # Windows st_ctime is (historically) creation time, not modification evidence.
    changed = info.st_mtime_ns if os.name == 'nt' else info.st_ctime_ns
    return info.st_dev, info.st_ino, changed, info.st_size


class EngineConfirmation(NamedTuple):
    path: Path
    identity: tuple[int, ...]
    capabilities: LlamaCapabilities

    def matches(self, binary: Path | None) -> bool:
        if self.path != binary:
            return False
        if self.path.name == 'llama-server' and os.name == 'posix':
            # Replacing a parent directory or changing its permissions need
            # not alter the executable inode. Recheck before using the grant.
            from .settings import safe_engine_path
            if not safe_engine_path(self.path, owner=None, local_build=True):
                return False
        try:
            return (self.path.resolve(strict=True) == self.path
                    and tuple(file_signature(self.path)) == self.identity)
        except (OSError, RuntimeError, ValueError):
            return False


@lru_cache(maxsize=16)
def _probe(path, fingerprint):
    """Cache successful probes by executable identity, not just the pathname."""
    def run(flag):
        result = subprocess.run([path, flag], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=6, check=True, text=True, errors='replace')
        return result.stdout

    result = parse_capabilities(run('--version'), run('--help'))
    if not result.flags or not result.version:
        raise ValueError('llama-server returned no recognizable version or option declarations.')
    return result


def capabilities(binary: Path) -> dict:
    try:
        path = Path(binary).expanduser().resolve(strict=True)
        st = path.stat()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError('Not an executable file.')
        return _probe(str(path), file_identity(st)).describe()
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
_SIZES = {'batch_size': '-b', 'ubatch_size': '-ub', 'cache_ram': '--cache-ram',
          'image_max_tokens': '--image-max-tokens'}
_SWITCHES = {'webui', 'auto_threads', 'flash_attention', 'fit_off', 'jinja'}
_OPTIONAL = _SIZES.keys() | _SWITCHES | {'port', 'reasoning_budget', 'reasoning_effort', 'load_mode',
                                        'dflash', 'draft_sampling'}
_BASIC_REQUIRED = {'alias', 'context', 'gpu_layers'}
_ENGINE_DEFAULT_FIELDS = _REAL.keys() | _CHOICE.keys() | {'top_k'}


def validate_options(options: dict, *, basic: bool = False, default_port: int = 8080) -> dict:
    """Strict JSON types and bounded values, shared with preset storage."""
    if not isinstance(options, dict):
        raise ValueError('Options must be an object.')
    extra = options.keys() - (_REQUIRED | _OPTIONAL)
    missing = (_BASIC_REQUIRED if basic else _REQUIRED) - options.keys()
    if extra or missing:
        raise ValueError(('Unknown options: ' + ', '.join(sorted(map(str, extra)))) if extra else
                         ('Missing options: ' + ', '.join(sorted(missing))))
    o: dict[str, Any] = {'port': default_port}
    if basic:
        o.update(dict.fromkeys(_ENGINE_DEFAULT_FIELDS))
        o.update(mtp=False, projector='', draft_max=2)
    o.update(options)
    for key, (low, high) in {**_INTEGER, **_REAL}.items():
        if basic and key in _ENGINE_DEFAULT_FIELDS and o[key] is None:
            continue
        types = (int,) if key in _INTEGER else (int, float)
        if type(o[key]) not in types or not low <= o[key] <= high:
            raise ValueError(f'{key} must be {"an integer" if key in _INTEGER else "a number"} from {low} to {high}.')
    for key, values in _CHOICE.items():
        if basic and o[key] is None:
            continue
        if o[key] not in values:
            raise ValueError(f'{key} must be one of: {", ".join(values)}.')
    for key in _SWITCHES & o.keys():
        if type(o[key]) is not bool:
            raise ValueError(f'{key} must be a boolean.')
    for key in _SIZES.keys() & o.keys():
        minimum = 0 if key == 'cache_ram' else 1
        if type(o[key]) is not int or not minimum <= o[key] <= 1_048_576:
            raise ValueError(f'{key} must be an integer from {minimum} to 1048576.')
    if o.get('ubatch_size', 0) > o.get('batch_size', 1_048_576):
        raise ValueError('Micro-batch size must not exceed batch size.')
    if 'load_mode' in o and o['load_mode'] not in ('dio', 'mmap'):
        raise ValueError('Load mode must be dio or mmap.')
    if type(o['mtp']) is not bool:
        raise ValueError('mtp must be a boolean.')
    if 'dflash' in o:
        if not isinstance(o['dflash'], str) or not o['dflash'] or '\x00' in o['dflash']:
            raise ValueError('DFlash requires a drafter path.')
        if o['mtp']:
            raise ValueError('Choose either MTP or DFlash, not both.')
    if 'draft_sampling' in o and ('dflash' not in o or o['draft_sampling'] not in ('greedy', 'probabilistic')):
        raise ValueError('DFlash sampling must be greedy or probabilistic and requires a drafter.')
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
    return list(file_identity(st))


def files_current(signatures):
    try:
        return all(file_signature(path) == saved for path, saved in signatures.items())
    except (OSError, ValueError):
        return False


class UnsupportedLlamaFeature(ValueError):
    """The executable could be probed but does not advertise a required option."""


def _drafter(model, path):
    if local_drafter(model['path'], path):
        for draft in model.get('drafters', []):
            if draft['path'] == path:
                return draft
    raise ValueError('Select a matching DFlash drafter for this model. Refresh the file list if it changed.')


def validate_model_options(model, o):
    if path := o.get('dflash'):
        draft = _drafter(model, path)
        if o['draft_max'] > draft['max_tokens']:
            raise ValueError(f"This DFlash drafter supports at most {draft['max_tokens']} draft tokens.")
        if o.get('draft_sampling') == 'probabilistic' and draft['variant'] != 'dflash2':
            raise ValueError('Probabilistic draft sampling requires DFlash-2.')
    if o['mtp'] and model.get('mtp') != 'present':
        raise ValueError('MTP requires verified next-token prediction metadata and tensors for this model.')
    effort = o.get('reasoning_effort')
    if effort is not None and effort not in (model.get('reasoning_effort') or {}).get('levels', []):
        raise ValueError('This reasoning effort is not confirmed by the model’s chat template.')
    if o['projector'] and o['projector'] not in model.get('projectors', []):
        raise ValueError('Select an available projector listed for this model.')


def _model_options(model, o, caps, *, basic, device=None):
    """File-specific opt-ins; preserve the legacy order and validation."""
    validate_model_options(model, o)
    if caps.get('version') == _OLD_STARTER and model.get('pre_tokenizer') == 'inkling2':
        raise UnsupportedLlamaFeature('This build predates the inkling2 tokenizer. Verify a newer llama-server.')
    if o['mtp']:
        if not caps['mtp']:
            message = 'This llama-server build does not advertise draft-mtp with --spec-draft-n-max.'
            if basic:
                raise UnsupportedLlamaFeature(f'Unsupported MTP (--spec-type): {message}')
            raise ValueError(message)
        yield 'MTP', '--spec-type', 'draft-mtp'
        yield 'MTP draft limit', '--spec-draft-n-max', o['draft_max']
    if path := o.get('dflash'):
        variant = _drafter(model, path)['variant']
        if not caps.get(variant):
            raise UnsupportedLlamaFeature('Verify a llama-server build that supports this DFlash drafter.')
        cpu = o['gpu_layers'] != 'all' and int(o['gpu_layers']) == 0
        yield 'DFlash drafter', '-md', path
        yield 'DFlash mode', '--spec-type', 'draft-' + variant
        yield 'DFlash layers', '--spec-draft-ngl', '0' if cpu else 'all'
        if cpu or device:
            yield 'DFlash device', '--spec-draft-device', device or 'none'
        yield 'DFlash draft limit', '--spec-draft-n-max', o['draft_max']
        if sampling := o.get('draft_sampling'):
            yield 'DFlash sampling', '--spec-draft-sampling', sampling
        yield 'DFlash key cache', '-ctkd', 'f16'
        yield 'DFlash value cache', '-ctvd', 'f16'
    if o['projector']:
        if (caps.get('version') == _OLD_STARTER and
                model.get('projector_types', {}).get(o['projector']) == 'muse-glimmer-1.5'):
            raise UnsupportedLlamaFeature('This build predates the Glimmer 1.5 projector. Select None for text only.')
        yield 'vision projector', '--mmproj', o['projector']
    for key, flag in _SIZES.items():
        if key in o:
            yield key, flag, o[key]
    if 'load_mode' in o:
        yield 'loading mode', '--load-mode', o['load_mode']
    if o.get('fit_off') and not device:
        yield 'disable automatic fit', '--fit', 'off'
    if o.get('reasoning_budget') is not None:
        yield 'reasoning budget', '--reasoning-budget', o['reasoning_budget']
    if (effort := o.get('reasoning_effort')) is not None:
        yield 'reasoning effort', '--reasoning-effort', effort


class _BasicFlag(NamedTuple):
    feature: str
    names: tuple[str, ...]
    value: str | int | None = None
    required: bool = True


def _webui_flag(options: dict) -> _BasicFlag:
    if options.get('webui'):
        return _BasicFlag('enable WebUI', _WEBUI_ON)
    return _BasicFlag('disable WebUI', _WEBUI_OFF, required=False)


def _basic_flags(*, pinned: bool, cpu: bool, text_only: bool, model_path: str | None = None,
                 options: dict | None = None) -> Iterator[_BasicFlag]:
    """Semantic flags, in launch order. Registration checks the same requirements."""
    o = {} if options is None else options
    # Never infer model identity, loopback address, context, or offload from defaults.
    yield _BasicFlag('local model file', ('-m', '--model'), model_path)
    yield _BasicFlag('served alias', ('--alias',), o.get('alias'))
    yield _BasicFlag('loopback binding', ('--host',), '127.0.0.1')
    yield _BasicFlag('inference port', ('--port',), o.get('port'))
    yield _BasicFlag('context length', ('-c', '--ctx-size'), o.get('context'))
    yield _BasicFlag('GPU layers', ('-ngl', '--gpu-layers', '--n-gpu-layers'), o.get('gpu_layers'))

    # The tested starter promises explicit CPU, text-only, and offline settings.
    # Other builds can retain their own device, networking, slot, and UI defaults.
    if cpu:
        yield _BasicFlag('disable device offload', ('--device', '-dev'), 'none', pinned)
        yield _BasicFlag('disable KV offload', ('--no-kv-offload', '-nkvo'), required=pinned)
        yield _BasicFlag('disable operation offload', ('--no-op-offload',), required=pinned)
    if pinned and text_only:
        yield _BasicFlag('text-only mode', ('--no-mmproj',))
    yield _BasicFlag('parallel slots', ('-np', '--parallel'), 1, False)
    if not o.get('auto_threads'):
        yield _BasicFlag('inference threads', ('-t', '--threads'), 4, False)
        yield _BasicFlag('batch threads', ('-tb', '--threads-batch'), 4, False)
        yield _BasicFlag('HTTP threads', ('--threads-http',), 2, False)
    yield _BasicFlag('offline mode', ('--offline',), required=pinned)
    yield _webui_flag(o)
    if o.get('webui'):
        yield _BasicFlag('same-origin WebUI', ('--cors-origins',), 'localhost', required=pinned)


def supports_basic_cpu_launch(caps: LlamaCapabilities) -> bool:
    """Check an approved probe's output against the basic text-only CPU policy."""
    flags = set(caps.flags)
    policy = _basic_flags(pinned=caps.version == STARTER_VERSION, cpu=True, text_only=True)
    return bool(caps.version) and all(not item.required or not flags.isdisjoint(item.names) for item in policy)


_OVERRIDES = (
    ('cache_k', 'key cache type', '-ctk', '--cache-type-k'),
    ('cache_v', 'value cache type', '-ctv', '--cache-type-v'),
    ('reasoning', 'thinking mode', '--reasoning'),
    ('temperature', 'temperature', '--temp'),
    ('top_k', 'top K', '--top-k'),
    ('top_p', 'top P', '--top-p'),
    ('min_p', 'min P', '--min-p'),
    ('repeat_penalty', 'repeat penalty', '--repeat-penalty'),
)


def windows_features(checked: LlamaCapabilities) -> dict[str, bool]:
    flags = set(checked.flags)
    result = {key: not flags.isdisjoint(names) for key, _, *names in _OVERRIDES}
    return dict(result, mtp=checked.mtp, **checked.drafting(), webui=not flags.isdisjoint(_WEBUI_ON),
                reasoning_effort='--reasoning-effort' in flags,
                reasoning_budget='--reasoning-budget' in flags, projector='--mmproj' in flags and not flags.isdisjoint(('--mmproj-device', '-mmdev')),
                flash_attention=not flags.isdisjoint(('--flash-attn', '-fa')))


def _basic_argv(executable, model, o, caps, *, device: str | None = None, windows=False):
    argv, flags = [executable], set(caps['flags'])
    pinned = caps.get('version') == STARTER_VERSION

    def add(feature, value, *names, required=True):
        for name in names:
            if name in flags:
                argv.append(name)
                if value is not None:
                    argv.append(str(value))
                return
        if required:
            raise UnsupportedLlamaFeature(
                f'Unsupported llama-server feature: {feature}. This build does not advertise {" or ".join(names)}.'
            )

    # Every validated numeric spelling of zero needs the same CPU protections;
    # leave the caller's literal value in the argv and saved options.
    layers = o['gpu_layers']
    cpu = layers != 'all' and int(layers) == 0
    for item in _basic_flags(pinned=pinned, cpu=cpu, text_only=not o['projector'],
                             model_path=model['path'], options=o):
        add(item.feature, item.value, *item.names, required=item.required)

    if device is not None:
        add('disable automatic fit', 'off', '--fit')
        add('selected Vulkan device', device, '--device')
        add('disable multi-GPU splitting', 'none', '--split-mode')

    if o.get('jinja'):
        add('Jinja template', None, '--jinja')
    if o.get('flash_attention'):
        add('Flash Attention', 'on', '-fa', '--flash-attn')
    elif windows and o['cache_v'] not in (None, 'f32', 'f16', 'bf16'):
        add('Flash Attention for quantized value cache', 'on', '--flash-attn', '-fa')
    for key, label, *names in _OVERRIDES:
        if o[key] is not None:
            value = float(o[key]) if o.get('dflash') and key in ('temperature', 'repeat_penalty') else o[key]
            add(label, value, *names)
    for label, flag, value in _model_options(model, o, caps, basic=True, device=device):
        add(label, value, flag)
    if windows and o['projector']:
        add('vision projector placement', device or 'none', '--mmproj-device', '-mmdev')
    return argv


def validate_model_files(model, o):
    if not model.get('available') or not all(_readable(p) for p in [model.get('path'), *model.get('shards', [])]):
        raise ValueError('Model unavailable: a model file or shard is missing, unreadable or invalid.')
    if not files_current(model.get('file_signatures', {})):
        raise ValueError('Model files have changed since inspection. Rescan before launching.')
    if path := o.get('dflash'):
        _drafter(model, path)  # Check membership before any client-selected file access.
        if not _readable(path) or not files_current({path: model.get('drafter_signatures', {}).get(path)}):
            raise ValueError('The DFlash drafter changed or is unreadable. Recheck the model.')
    if o['projector'] and (o['projector'] not in model.get('projectors', []) or not _readable(o['projector'])):
        raise ValueError('Select an available projector listed for this model.')
    if o['projector'] and 'projector_signatures' in model:
        if not files_current({o['projector']: model['projector_signatures'].get(o['projector'])}):
            raise ValueError('The selected projector has changed since inspection. Rescan before launching.')


def _starter_options(model: dict) -> dict:
    return {'alias': Path(model['path']).stem, 'context': 2048, 'gpu_layers': '0', 'reasoning': 'off'}


def pinned_cpu_starter_argv(binary: Path, model: dict, *, port: int) -> list[str]:
    """Format the tested foreground command after the caller checks both asset hashes."""
    o = validate_options(_starter_options(model), basic=True, default_port=port)
    validate_model_files(model, o)
    # These exact spellings were checked against the b13504 Linux x64 CPU bundle.
    # Do not use this static capability set for other builds or advanced options.
    flags = ('-m', '--alias', '--host', '--port', '-c', '-ngl', '--device', '--no-kv-offload',
             '--no-op-offload', '--no-mmproj', '-np', '-t', '-tb', '--threads-http', '--offline', '--no-webui', '--reasoning')
    return _basic_argv(str(binary.resolve()), model, o, {'version': STARTER_VERSION, 'flags': flags})


def supports_windows_cpu_starter(checked: LlamaCapabilities) -> bool:
    return (checked.version == STARTER_VERSION and supports_basic_cpu_launch(checked)
            and '--reasoning' in checked.flags and not set(checked.flags).isdisjoint(_WEBUI_OFF))


def windows_cpu_starter_argv(binary: Path, model: dict, *, port: int, checked: LlamaCapabilities) -> list[str]:
    return windows_cpu_argv(binary, model, _starter_options(model), port=port, checked=checked)


def windows_placement(layers: str) -> str:
    if layers == '0':
        return 'cpu'
    if layers == 'all':
        return 'full'
    if isinstance(layers, str) and re.fullmatch(r'[1-9][0-9]{0,3}', layers):
        return 'custom'
    raise ValueError('GPU layers must be 0, all or a whole number from 1 to 9999 without leading zeros.')


def windows_workspace_options(options: dict, default_port: int, *, model: dict) -> dict:
    o = validate_options(options, basic=True, default_port=default_port)
    if o['port'] < 1024:
        raise ValueError('Windows inference port must be from 1024 to 65535.')
    placement = windows_placement(o['gpu_layers'])
    if placement == 'custom' and (blocks := model.get('block_count')) and int(o['gpu_layers']) > blocks + 1:
        raise ValueError(f'This GGUF has at most {blocks + 1} offloadable layers. Reduce GPU layers.')
    return o


def windows_cpu_argv(binary: Path, model: dict, options: dict, *, port: int, checked: LlamaCapabilities,
                     diagnostics: bool = False) -> list[str]:
    """Build the same verified offline CPU recipe for the guide and workspace."""
    if not supports_windows_cpu_starter(checked):
        raise ValueError('The Windows starter engine did not advertise the required offline CPU-only options.')
    o = validate_options(options, basic=True, default_port=port)
    if windows_placement(o['gpu_layers']) != 'cpu':
        raise ValueError('The verified Windows CPU engine requires CPU-only settings.')
    validate_model_files(model, o)
    argv = _basic_argv(str(binary), model, o, checked.describe(), windows=True)
    return argv + _workspace_log_argv(checked) if diagnostics else argv


# In b13504, GGML INFO (device, layer count and model buffer) is at
# verbosity 4; the default also adds timestamps and level prefixes.
_WINDOWS_WORKSPACE_LOG = (('--verbosity', '4'), ('--no-log-prefix', None),
                          ('--no-log-timestamps', None), ('--log-colors', 'off'))


def _workspace_log_argv(checked: LlamaCapabilities) -> list[str]:
    if any(flag not in checked.flags for flag, _value in _WINDOWS_WORKSPACE_LOG):
        raise ValueError('The pinned engine did not advertise the required workspace logging options.')
    return [arg for flag, value in _WINDOWS_WORKSPACE_LOG for arg in (flag, value) if arg is not None]


def supports_windows_vulkan(checked: LlamaCapabilities) -> bool:
    flags = set(checked.flags)
    return (checked.version == STARTER_VERSION and {'-ngl', '--fit', '--device', '--split-mode', '--list-devices'} <= flags
            and all(flag in flags for flag, _value in _WINDOWS_WORKSPACE_LOG)
            and all(not flag.required or not flags.isdisjoint(flag.names)
                    for flag in _basic_flags(pinned=True, cpu=False, text_only=True)))


def windows_vulkan_argv(binary: Path, model: dict, options: dict, *, checked: LlamaCapabilities, device: str) -> list[str]:
    if not supports_windows_vulkan(checked) or not re.fullmatch(r'Vulkan[0-9]{1,3}', device):
        raise ValueError('The verified Windows Vulkan engine or its selected device is unavailable.')
    o = validate_options(options, basic=True)
    if windows_placement(o['gpu_layers']) == 'cpu':
        raise ValueError('The verified Windows Vulkan engine requires positive GPU layers.')
    validate_model_files(model, o)
    argv = _basic_argv(str(binary), model, o, checked.describe(), device=device, windows=True)
    return argv + _workspace_log_argv(checked)


def build_argv(binary: Path, model: dict, options: dict, *, basic: bool = False,
               default_port: int = 8080, checked: EngineConfirmation | None = None) -> list[str]:
    o = validate_options(options, basic=basic, default_port=default_port)
    validate_model_files(model, o)
    if checked is not None:
        caps = checked.capabilities.describe()
        executable = str(checked.path)
    else:
        caps = capabilities(binary)
        if not caps['available']:
            raise ValueError(caps['error'])
        executable = str(Path(binary).expanduser().resolve())
    if basic:
        return _basic_argv(executable, model, o, caps)
    argv = [executable, '-m', model['path'], '--alias', o['alias'],
            '-c', str(o['context']), '-ctk', o['cache_k'], '-ctv', o['cache_v'],
            '--jinja', '--reasoning', o['reasoning'], '--reasoning-preserve',
            '-ngl', o['gpu_layers'], '-np', '1', '--temp', str(o['temperature']),
            '--top-k', str(o['top_k']), '--top-p', str(o['top_p']), '--min-p',
            str(o['min_p']), '--repeat-penalty', str(o['repeat_penalty']), '-fa',
            'on', '--metrics', '--cors-origins', 'localhost', '--host', '127.0.0.1',
            '--port', str(o['port'])]
    ui = _webui_flag(o)
    if flag := next((name for name in ui.names if name in caps['flags']), None):
        argv.append(flag)
    elif ui.required:
        raise UnsupportedLlamaFeature('This llama-server build does not advertise WebUI support.')
    for _, flag, value in _model_options(model, o, caps, basic=False):
        argv.extend([flag, str(value)])
    missing = [s for s in argv if s.startswith('-') and s not in caps['flags']]
    if missing:
        raise ValueError('llama-server does not advertise: ' + ', '.join(missing))
    return argv


def launch_suggestion(model, caps, *, windows=False):
    """Offer an editable recipe, never an automatic preset or a launch override."""
    if (not all(caps.get(k) for k in ('basic', 'dflash2', 'draft_sampling', 'webui', 'reasoning_effort'))
            or model.get('architecture') != 'muse-glimmer' or model.get('gguf_name') != 'Muse-Glimmer-1.5-30B'
            or 'high' not in (model.get('reasoning_effort') or {}).get('levels', ())
            or len(model.get('drafters', [])) != 1 or len(model.get('projectors', [])) != 1):
        return None
    draft, projector = model['drafters'][0], model['projectors'][0]
    if (draft['variant'] != 'dflash2' or draft['max_tokens'] < 7 or
            model.get('projector_types', {}).get(projector) != 'muse-glimmer-1.5'):
        return None
    options = dict(alias='muse-glimmer-1.5-30b', context=131072, gpu_layers='all', cache_k='f16', cache_v='f16',
                   webui=True, reasoning='auto', reasoning_effort='high', temperature=1.0, top_k=64, top_p=0.95,
                   min_p=0, repeat_penalty=1.0, projector=projector, mtp=False, dflash=draft['path'], draft_max=7,
                   draft_sampling='probabilistic', batch_size=512, ubatch_size=512, cache_ram=2048,
                   image_max_tokens=2048, load_mode='dio', fit_off=True, flash_attention=True, jinja=True,
                   auto_threads=True)
    # Use the real flag policy, including features absent on older builds.
    try:
        _basic_argv('llama-server', model, validate_options(options, basic=True), caps,
                    windows=windows, device='Vulkan0' if windows else None)
    except ValueError:
        return None
    return dict(label='Glimmer 128K', options=options)


def with_launch_suggestions(models, caps, *, windows=False):
    for model in models:
        if suggestion := launch_suggestion(model, caps, windows=windows):
            model = dict(model, suggestion=suggestion)
        yield model
