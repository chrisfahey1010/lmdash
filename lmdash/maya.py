"""Serve an existing Inkling 2 Mini installation; never install or download Maya assets."""
import hashlib
import json
import os
import tempfile
from functools import partial
from pathlib import Path

from .adapters import LaunchSpec

MAYA = 'maya'
MODEL_NAME = 'inkling-2-mini'
DEFAULT_PORT = 8080
STANDALONE_PORT = 18085
STANDALONE_UNITS = ('maya-ik2.service', 'maya-ik2-dspark.service')
_NATIVE = {'plain': 'inkling-2-mini.json', 'dspark': 'inkling-2-mini.dspark.json'}
_RANGES = {'context': (1024, 131072), 'max_output_tokens': (1, 131072),
           'idle_unload_s': (0, 86400), 'port': (1024, 65535)}
_CHOICES = {'profile': tuple(_NATIVE), 'kv': ('fp8', 'fp8-global', 'f16'),
            'reasoning_effort': ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')}


def validate_overrides(options):
    for key, value in options.items():
        if key in _RANGES:
            low, high = _RANGES[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'Maya {key.replace("_", " ")} must be an integer between {low} and {high}.')
        elif key in _CHOICES:
            if not isinstance(value, str) or value not in _CHOICES[key]:
                raise ValueError(f'Unsupported Maya {key.replace("_", " ")} selection.')
        elif key == 'vision':
            if type(value) is not bool:
                raise ValueError('Maya vision must be on or off.')
        else:
            raise ValueError(f'Unknown Maya launch option: {key}.')
    return dict(options)


def _file(root, value, label, *, executable=False):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError(f'Missing Maya {label} path.')
    path = root / value
    if not path.is_file() or not os.access(path, os.X_OK if executable else os.R_OK):
        raise ValueError(f'Maya {label} is missing or inaccessible: {path}')
    return path


def _flag_value(args, flag):
    if args.count(flag) != 1 or args[-1] == flag:
        raise ValueError(f'Expected exactly one {flag} value in the Maya profile.')
    return args[args.index(flag) + 1]


def parse_profile(data, mode, require):
    """Validate one prepared definition; the caller supplies platform file checks."""
    if len(data) > 1024 * 1024:
        raise ValueError('Maya profile is too large.')
    cfg = json.loads(data.decode('utf-8-sig'))
    if (not isinstance(cfg, dict) or cfg.get('model_name') != MODEL_NAME or cfg.get('backend') != 'hip'
            or cfg.get('cwd') or cfg.get('api_key') or cfg.get('mixed_gpus')):
        raise ValueError('Expected the prepared Inkling 2 Mini ROCm profile.')
    args, env = cfg.get('args'), cfg.get('env')
    if (not isinstance(args, list) or not args or not all(isinstance(a, str) and '\x00' not in a for a in args)
            or not isinstance(env, dict) or env.get('IK2_RESIDENT_ONLY') != '1'):
        raise ValueError('Maya profile must use the resident GPU configuration.')
    require(cfg.get('exe'), 'Inkling executable', executable=True)
    weights = require(_flag_value(args, '--model'), 'Inkling weights')
    if weights.suffix.lower() != '.gguf':
        raise ValueError('Expected Inkling GGUF weights.')
    tokenizer = cfg.get('tokenizer')
    if not isinstance(tokenizer, str) or not tokenizer:
        raise ValueError('Missing Maya tokenizer path.')
    require(str(Path(tokenizer) / 'vocab.json'), 'Inkling tokenizer')
    if mode == 'dspark':
        require(_flag_value(args, '--draft'), 'DSpark weights')
    elif '--draft' in args or any(a.startswith('--draft=') for a in args):
        raise ValueError('The plain Maya profile must not load a drafter.')
    vision = cfg.get('vision')
    if vision and not isinstance(vision, dict):
        raise ValueError('Invalid Maya vision configuration.')
    settings = validate_overrides({
        'profile': mode, 'context': int(_flag_value(args, '--max-context')),
        'kv': env.get('IK2_KV'), 'reasoning_effort': cfg.get('reasoning_effort'),
        'max_output_tokens': cfg.get('max_output_tokens'), 'vision': bool(vision),
        'idle_unload_s': cfg.get('idle_unload_s'), 'port': DEFAULT_PORT,
    })
    return cfg, settings


class Maya:
    id = MAYA

    def __init__(self, root: Path, *, config_dir: Path):
        self.root = root.absolute()
        self.config_dir = config_dir.absolute()
        # Keep the venv path, even when the executable is a symlink to system Python.
        self.python = self.root / '.venv/bin/python'

    def describe(self):
        status = {'available': True, 'version': None}
        try:
            _file(self.root, str(self.python), 'Python environment', executable=True)
            _file(self.root, 'serve/server.py', 'HTTP frontend')
        except ValueError as exc:
            return {**status, 'available': False, 'detail': f'{exc} Set maya_root to the prepared Maya installation.'}
        version_file = self.root / 'VERSION'
        if version_file.is_file():
            try:
                with version_file.open(encoding='utf-8') as fp:
                    version = fp.read(81).strip()
                if version.isprintable() and len(version) <= 80:
                    status['version'] = version
            except (OSError, UnicodeError):
                pass  # VERSION is informational; Maya can serve without one.
        return status

    def _profile(self, mode):
        path = _file(self.root, f'local/{_NATIVE[mode]}', f'{mode} profile')
        with path.open('rb') as fp:
            data = fp.read(1024 * 1024 + 1)
        cfg, settings = parse_profile(data, mode, partial(_file, self.root))
        return data, cfg, settings

    def _installation(self):
        model = {'id': f'{MAYA}:{MODEL_NAME}', 'engine': MAYA, 'name': 'Inkling 2 Mini',
                 'available': False, 'revision': None, 'profiles': {}}
        status = self.describe()
        if not status['available']:
            return {**model, 'error': status['detail']}, {}
        digest = hashlib.sha256(os.fsencode(self.root) + b'\0')
        profiles = {}
        for mode in _NATIVE:
            try:
                data, cfg, settings = self._profile(mode)
            except (OSError, ValueError, RecursionError) as exc:
                if mode == 'plain':
                    return {**model, 'error': f'Maya Inkling profile is unavailable: {exc}'}, {}
                continue  # A missing optional drafter must not hide the working text/vision profile.
            profiles[mode] = cfg
            model['profiles'][mode] = settings
            digest.update(mode.encode() + b'\0' + hashlib.sha256(data).digest())
        plain_weights = self.root / _flag_value(profiles['plain']['args'], '--model')
        if 'dspark' in profiles and (self.root / _flag_value(profiles['dspark']['args'], '--model')).resolve() != plain_weights.resolve():
            profiles.pop('dspark')
            model['profiles'].pop('dspark')
        # Read only the bounded GGUF directory, never tensor data. The catalog
        # uses the file's declared architecture, not the native profile name.
        from .library import _info
        try:
            architecture = _info(plain_weights)[1].get('general.architecture')
        except (OSError, ValueError):
            architecture = None
        return {**model, 'available': True, 'revision': digest.hexdigest(), 'architecture': architecture,
                'weights': [str(plain_weights)]}, profiles

    def models(self):
        return [self._installation()[0]]

    def _snapshot(self, cfg, mode):
        self.config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Separate managed native diagnostics from the standalone logs.
        cfg['log'] = str(self.config_dir / f'{mode}.engine.log')
        data = json.dumps(cfg, allow_nan=False, sort_keys=True).encode()
        path = self.config_dir / (hashlib.sha256(data).hexdigest() + '.json')
        if path.is_file() and path.read_bytes() == data:
            return path
        with tempfile.NamedTemporaryFile(dir=self.config_dir, delete=False) as fp:
            try:
                fp.write(data)
                fp.close()
                os.chmod(fp.name, 0o400)
                os.replace(fp.name, path)
            finally:
                Path(fp.name).unlink(missing_ok=True)
        return path

    def spec(self, model, options):
        current, profiles = self._installation()
        if not current['available']:
            raise ValueError(current['error'])
        if options.get('revision') != current['revision'] or model['revision'] != current['revision']:
            raise ValueError('The Maya installation changed. Refresh the library and review it before launching.')
        overrides = validate_overrides({key: val for key, val in options.items() if key != 'revision'})
        mode = overrides.get('profile', 'plain')
        if mode not in profiles:
            raise ValueError('The optional Maya DSpark profile or its weights are unavailable.')
        settings = {**current['profiles'][mode], **overrides}
        if settings['max_output_tokens'] > settings['context']:
            if 'max_output_tokens' in overrides:
                raise ValueError('Maya generation cap cannot exceed the context length.')
            settings['max_output_tokens'] = settings['context']
        cfg = profiles[mode]
        if settings['vision']:
            vision = cfg.get('vision') or {}
            _file(self.root, vision.get('exe'), 'vision encoder', executable=True)
            _file(self.root, vision.get('mmproj'), 'vision projector')
            _file(self.root, vision.get('model'), 'vision model')
        else:
            cfg.pop('vision', None)
        cfg['args'][cfg['args'].index('--max-context') + 1] = str(settings['context'])
        cfg['env'].update(IK2_KV=settings['kv'], MAYA_SERVER_LOG='0', MAYA_UPDATE_CHECK='0')
        cfg.update(reasoning_effort=settings['reasoning_effort'], max_output_tokens=settings['max_output_tokens'],
                   idle_unload_s=settings['idle_unload_s'], fit_max_tokens=True)
        path = self._snapshot(cfg, mode)
        argv = [str(self.python), '-m', 'serve.server', '--engine', MAYA,
                '--config', str(path), '--host', '127.0.0.1', '--port', str(settings['port'])]
        return LaunchSpec(MAYA, argv, MODEL_NAME, settings['port'], settings, cwd=self.root)
