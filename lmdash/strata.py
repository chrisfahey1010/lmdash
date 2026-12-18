"""Launch already prepared Strata profiles, not Strata's download/setup workflow."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .adapters import LaunchSpec

STRATA = 'strata'
DEFAULT_INFERENCE_PORT = 8080
_PROFILE = re.compile(r'[a-z][a-z0-9_-]{0,63}\Z')
_MAX_CONFIG = 1024 * 1024
_ENGINE_FLAGS = {
    'context': '--max-context', 'kv': '--kv', 'vram_reserve_mib': '--vram-reserve-mib',
    'conversation_cache_mib': '--conversation-cache-mib',
}
_RANGES = {'context': (1024, 1048576), 'parallel': (1, 8), 'port': (1024, 65535),
           'vram_reserve_mib': (0, 65536), 'conversation_cache_mib': (0, 65536)}
_CHOICES = {'kv': ('fp16', 'int8', 'q4_0', 'k8v4'), 'drafting': ('auto', 'off', 'dflash2', 'mtp')}


def _flag(args, key):
    # The last occurrence is the effective value when Strata layers overrides.
    for index in range(len(args) - 2, -1, -1):
        if args[index] == key and isinstance(args[index + 1], str):
            return args[index + 1]
    return None


def _number(value):
    return int(value) if isinstance(value, str) and re.fullmatch(r'[0-9]{1,9}', value) else None


def _read_config(path):
    if not path.is_absolute() or not path.is_file():
        raise ValueError('Missing prepared run config')
    with path.open('rb') as source:
        data = source.read(_MAX_CONFIG + 1)
    if len(data) > _MAX_CONFIG:
        raise ValueError('Oversized profile config')
    cfg = json.loads(data.decode('utf-8-sig'))
    if not isinstance(cfg, dict):
        raise ValueError('Invalid profile config')
    return data, cfg


def _revision(path, native, data):
    return hashlib.sha256(os.fsencode(path) + b'\0' + native.encode() + b'\0' + data).hexdigest()


def _replace_flags(args, flags):
    kept = []
    drop = False
    for arg in args:
        if not isinstance(arg, str):
            raise ValueError('Invalid argument in native Strata configuration.')
        if arg.startswith('--'):
            drop = arg.partition('=')[0] in flags
        if not drop:
            kept.append(arg)
    return kept


def validate_overrides(options):
    for key, value in options.items():
        if key in _RANGES:
            low, high = _RANGES[key]
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f'Strata {key.replace("_", " ")} must be an integer between {low} and {high}.')
        elif key in _CHOICES:
            if not isinstance(value, str) or value not in _CHOICES[key]:
                raise ValueError(f'Unsupported Strata {key} selection.')
        else:
            raise ValueError(f'Unknown Strata launch option: {key}.')
    return dict(options)


def derived_config(source, native_plan, overrides):
    cfg: dict[str, Any] = {**source, 'open_browser': False}
    # A file reference bypasses the profile layer. Retain its effective serving overrides.
    for key in ('parallel', 'batch_groups', 'max_queue', 'queue_timeout', 'batch_telemetry'):
        value = native_plan['effective'].get(key)
        if value is not None:
            cfg[key] = value
    flags = {flag: str(overrides[key]) for key, flag in _ENGINE_FLAGS.items() if key in overrides}
    for key in ('args', 'args_written', 'user_args'):
        if isinstance(cfg.get(key), list):
            cfg[key] = _replace_flags(cfg[key], flags)
    user_args = cfg.get('user_args', [])
    if not isinstance(user_args, list):
        raise ValueError('Invalid user_args in native Strata configuration.')
    cfg['user_args'] = [*user_args, *(token for item in flags.items() for token in item)]
    if 'drafting' in overrides:
        cfg['drafting'] = overrides['drafting']
    return cfg


def effective_settings(plan, overrides):
    args = plan.get('engine_argv')
    args = args if isinstance(args, list) else []
    settings = {
        'context': _number(_flag(args, '--max-context')),
        'kv': _flag(args, '--kv'),
        'drafting': _flag(args, '--draft') or ('mtp' if '--mtp' in args else 'off'),
        'parallel': plan['effective'].get('parallel'),
        'vram_reserve_mib': _number(_flag(args, '--vram-reserve-mib')),
        'conversation_cache_mib': _number(_flag(args, '--conversation-cache-mib')),
    }
    if any(key in settings and value != settings[key] for key, value in overrides.items()
           if (key, value) != ('drafting', 'auto')):
        raise ValueError('Strata could not apply all overrides. Check compatibility with this prepared profile.')
    return settings


class Strata:
    id = STRATA

    def __init__(self, binary: Path, *, config_dir: Path | None = None):
        self.binary = binary
        self.config_dir = config_dir

    def _cli(self, *args):
        try:
            return subprocess.run([str(self.binary), *args], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, errors='replace', timeout=8)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError('Could not run the local Strata CLI. Check your Strata installation.') from exc

    def _json(self, *args, failure):
        result = self._cli(*args, '--output', 'json')
        if result.returncode == 0 and len(result.stdout) <= 2 * _MAX_CONFIG:
            try:
                payload = json.loads(result.stdout)
                if isinstance(payload, dict) and payload.get('ok') is True and payload.get('schema_version') == 1:
                    return payload
            except (ValueError, RecursionError):
                pass
        # Do not echo arbitrary native configuration/error fields to the browser.
        raise ValueError(failure)

    def describe(self):
        detail = 'Strata CLI not found. Install Strata or set strata_binary in LMDash config.'
        status = {'available': False, 'version': None, 'mtp': False, 'detail': detail}
        if not self.binary.is_file() or not os.access(self.binary, os.X_OK):
            return status
        try:
            probe = self._cli('--version')
            match = re.match(r'strata\s+([\w.\-]+)', probe.stdout)
            if probe.returncode == 0 and match:
                return {**status, 'available': True, 'version': match[1], 'detail': None}
        except ValueError:
            pass
        return {**status, 'detail': 'Strata CLI did not report a version. Check your Strata installation.'}

    def _profiles(self):
        listing = self._json('profile', 'list', failure='Unable to read Strata profiles. Run strata profile list in a terminal.')
        if not isinstance(listing.get('profiles'), list):
            raise ValueError('Strata returned an unreadable profile list.')
        for row in listing['profiles']:
            if isinstance(row, dict) and isinstance(name := row.get('id'), str) and _PROFILE.fullmatch(name):
                yield row

    def _model(self, row):
        profile = row['id']
        model: dict[str, Any] = dict(id=f'{self.id}:{profile}', engine=self.id, name=profile, profile=profile,
                     revision=None, available=False)
        try:
            path = Path(row['source_config'])
            native_revision = row['revision']
            if not isinstance(native_revision, str) or not native_revision:
                raise ValueError('Missing profile metadata')
            data, cfg = _read_config(path)
            if not isinstance(name := cfg.get('model_name'), str) or not name:
                raise ValueError('Missing model name')
        except (KeyError, TypeError, OSError, ValueError, RecursionError):
            return {**model, 'error': 'Strata profile has no readable prepared run config.'}
        revision = _revision(path, native_revision, data)
        if cfg.get('api_key') or os.environ.get('STRATA_API_KEY') or (
            isinstance(cfg.get('env'), dict) and cfg['env'].get('STRATA_API_KEY')
        ):
            return {**model, 'name': name, 'error': 'LMDash currently requires a Strata profile without API key authentication.'}
        args = [arg for key in ('args', 'args_written', 'user_args')
                if isinstance(cfg.get(key), list) for arg in cfg[key]]
        if primary := _flag(args, '--native'):
            model['weights'] = [primary]
            if ple := _flag(args, '--ple-gguf'):
                model['companions'] = [ple]
        return {**model, 'name': name, 'revision': revision, 'available': True}

    def models(self):
        return [self._model(row) for row in self._profiles()]

    def check_gguf(self, path):
        """Ask the installed CLI to classify a local file, without setup or serving."""
        result = self._cli('launch', '--model-path', path, '--access', 'local',
                           '--vision', 'off', '--drafting', 'off', '--tune', 'skip',
                           '--plan', '--output', 'json')
        try:
            report = json.loads(result.stdout) if len(result.stdout) <= _MAX_CONFIG else None
        except (ValueError, RecursionError):
            report = None
        if isinstance(report, dict) and report.get('schema_version') == 1:
            if result.returncode == 0 and report.get('ok') is True:
                return {'status': 'plan_accepted', 'detail': 'Strata accepted the plan. Prepare a matching serving profile before launching from LMDash. This check did not load the model.'}
            error = report.get('error')
            if (report.get('ok') is False and isinstance(error, dict) and error.get('code') == 5
                    and 'model type is not supported by the Strata engine' in str(error.get('message', ''))):
                return {'status': 'unsupported', 'detail': 'The installed Strata engine reports that this model type is not supported.'}
        return {'status': 'unverified', 'detail': 'Strata did not confirm compatibility for this file. Check it in the Strata setup tool; no model was started.'}

    def _plan(self, base, port, model_name):
        plan = self._json(*base, '--plan', failure='Strata rejected these settings. Check the native profile and launch overrides.').get('plan')
        if not isinstance(plan, dict):
            raise ValueError('Strata returned an unreadable launch plan.')
        effective = plan.get('effective')
        if (not isinstance(effective, dict) or plan.get('model_name') != model_name
                or effective.get('host') != '127.0.0.1' or effective.get('port') != port
                or effective.get('offline') is not True):
            raise ValueError('Strata could not confirm a loopback launch for this profile.')
        return plan

    def _snapshot(self, source, native_plan, overrides):
        if self.config_dir is None:
            raise ValueError('Strata override storage is not configured.')
        cfg = derived_config(source, native_plan, overrides)
        # Preserve the source's paths/device environment, but keep custom run logs separate.
        self.config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        cfg['log'] = str(self.config_dir / 'engine.log')
        data = json.dumps(cfg, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
        path = self.config_dir / (hashlib.sha256(data).hexdigest() + '.json')
        if path.is_file() and path.read_bytes() == data:
            return path
        with tempfile.NamedTemporaryFile(dir=self.config_dir, delete=False) as tmp:
            try:
                tmp.write(data)
                tmp.close()
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        return path

    def spec(self, model, options):
        if not model['available']:
            raise ValueError(model['error'])
        if options.get('revision') != model['revision']:
            raise ValueError('The Strata profile changed. Refresh the library and review it before launching.')
        overrides = validate_overrides({key: val for key, val in options.items() if key != 'revision'})
        profile = model['profile']
        port = overrides.get('port', DEFAULT_INFERENCE_PORT)
        base = ['serve', '--profile', profile, '--host', '127.0.0.1', '--offline', '--shutdown-timeout', '30',
                '--port', str(port)]
        if 'parallel' in overrides:
            base += ['--parallel', str(overrides['parallel'])]
        native_plan = self._plan(base, port, model['name'])
        if native_plan.get('profile') != profile:
            raise ValueError('Strata did not resolve the selected profile.')
        ref, plan = profile, native_plan
        row = next((r for r in self._profiles() if r['id'] == profile), None)
        if (not row or row.get('revision') != native_plan.get('profile_revision')
                or row.get('source_config') != native_plan.get('source_config')
                or self._model(row)['revision'] != model['revision']):
            raise ValueError('The Strata profile changed. Refresh the library and review it before launching.')
        if _ENGINE_FLAGS.keys() & overrides.keys() or 'drafting' in overrides:
            path = Path(row['source_config'])
            data, cfg = _read_config(path)
            if _revision(path, row['revision'], data) != model['revision']:
                raise ValueError('The Strata profile changed. Refresh the library and review it before launching.')
            ref = base[2] = str(self._snapshot(cfg, native_plan, overrides))
            plan = self._plan(base, port, model['name'])
            if plan.get('source_config') != ref:
                raise ValueError('Strata did not resolve the generated run configuration.')
        report = self._json('doctor', '--profile', ref,
                            failure='Strata profile or installed components failed validation. Run strata doctor --profile to inspect.').get('report')
        if not isinstance(report, dict) or report.get('ok') is not True:
            raise ValueError('Strata profile or installed components failed validation. Run strata doctor --profile to inspect.')
        settings = effective_settings(plan, overrides)
        if not any(candidate['id'] == model['id'] and candidate['revision'] == model['revision'] for candidate in self.models()):
            raise ValueError('The Strata profile changed. Refresh the library and review it before launching.')
        argv = [str(self.binary), *base, '--output', 'jsonl']
        return LaunchSpec(self.id, argv, model['name'], port, settings)
