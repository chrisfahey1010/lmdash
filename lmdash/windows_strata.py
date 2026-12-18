"""Prepared Strata Control 0.1.79 contract. No production authority yet.

The native launcher can hand off to another build and repair unrelated configs.
Only a qualified, isolated installation may supply hold_install: it must pin the
whole runtime, engine dependencies and auxiliary assets, prevent handoff and
isolate the CLI's writable roots. No registration via HTTP or PATH discovery.
"""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import secrets

from .adapters import LaunchSpec
from .endpoints import LoopbackEndpoint, read_running_server_json
from .strata import (STRATA, DEFAULT_INFERENCE_PORT, _PROFILE, _MAX_CONFIG, _flag,
                     derived_config, effective_settings, validate_overrides)
from .windows_profile import hold_local_file_identity, hold_strata_config


BLOCKER = ('Strata 0.2.30 can switch builds and repair saved configurations. '
           'Managed Windows launches are disabled until profile isolation and Job ownership are verified.')


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


@contextmanager
def _private_inputs():
    # Don't expose native file names, loader output or configuration via the
    # generic OS error handler. Limit this boundary to validation, not dispatch.
    try:
        yield
    except (OSError, UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError('Strata files or CLI unavailable. Verify the installation and profiles again.') from exc


def _roles(args):
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError('Invalid Strata engine arguments.')
    paths = []
    for key in ('--native', '--ple-gguf'):
        if key == '--ple-gguf' and key not in args:
            continue
        path = _flag(args, key)
        if (args.count(key) != 1 or not path or not Path(path).is_absolute()
                or Path(path).suffix.lower() != '.gguf'):
            raise ValueError('Strata needs unambiguous prepared GGUF file roles.')
        paths.append(path)
    return paths


class WindowsStrata:
    id = STRATA

    def __init__(self, root, state, *, hold_install, approved, probe, launch,
                 hold_file=hold_local_file_identity, snapshot=hold_strata_config):
        self.snapshot = snapshot
        self.state, self.hold_install, self.hold_file = state, hold_install, hold_file
        self.cwd = root / 'python'
        self.prefix = (str(self.cwd / 'python.exe'), '-B', '-s', str(root / 'strata.py'))
        self.approved = dict(approved)  # locally reviewed path -> exact config hash
        self.probe, self._launch = probe, launch
        self._verified = None

    def describe(self):
        return {'can_verify': True, 'available': bool(self._verified), 'version': '0.2.30' if self._verified else None,
                'detail': None if self._verified else 'Verify the prepared Strata installation.'}

    def models(self):
        return deepcopy(self._verified[1]) if self._verified else []

    def _json(self, *args):
        try:
            raw = self.probe((*self.prefix, *args, '--output', 'json'), self.cwd, timeout=8)
            result = json.loads(raw) if len(raw) <= _MAX_CONFIG else None
            if isinstance(result, dict) and result.get('ok') is True and result.get('schema_version') == 1:
                return result
        except (OSError, ValueError, RecursionError):
            pass
        raise ValueError('Strata rejected the prepared profile or did not return a supported report.')

    def _listing(self):
        rows = self._json('profile', 'list').get('profiles')
        if not isinstance(rows, list) or len(rows) > 128:
            raise ValueError('Strata profile inventory is invalid or too large.')
        found = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('source_config'), str):
                continue
            if row['source_config'] not in self.approved:
                continue
            key = row.get('id')
            if (not isinstance(key, str) or not _PROFILE.fullmatch(key) or key in found
                    or not isinstance(row.get('revision'), str) or not row['revision']):
                raise ValueError('Invalid or ambiguous Strata profile identity.')
            found[key] = row
        return found

    def _inspect(self, stack, install, row):
        path, signature = stack.enter_context(self.hold_file(row['source_config']))
        with path.open('rb') as stream:
            raw = stream.read(_MAX_CONFIG + 1)
        if len(raw) > _MAX_CONFIG or sha256(raw).hexdigest() != self.approved[row['source_config']]:
            raise ValueError('The approved Strata configuration has changed.')
        cfg = json.loads(raw.decode('utf-8-sig'))
        if (not isinstance(cfg, dict) or not isinstance(cfg.get('model_name'), str) or not cfg['model_name']
                or cfg.get('api_key') or not isinstance(cfg.get('env', {}), dict) or cfg.get('env', {}).get('STRATA_API_KEY')
                or not isinstance(cfg.get('exe'), str) or not Path(cfg['exe']).is_absolute()):
            raise ValueError('Unsupported prepared Strata configuration.')
        args = []
        # args_written records the generated baseline for change detection;
        # it is not appended to the invocation (serve.server.engine_args).
        for field in ('args', 'user_args'):
            if not isinstance(cfg.get(field, []), list):
                raise ValueError('Invalid Strata argument layer.')
            args.extend(cfg.get(field, []))
        files = _roles(args)
        identities = [stack.enter_context(self.hold_file(p))[1] for p in [cfg['exe'], *files]]
        revision = _digest([install, row['id'], row['revision'], str(path), signature, self.approved[row['source_config']], identities])
        model = dict(id='strata:' + row['id'], engine=STRATA, profile=row['id'], name=cfg['model_name'],
                     revision=revision, available=True, weights=files[:1], companions=files[1:])
        return model, cfg

    def verify(self):
        self._verified = None
        models = []
        with _private_inputs(), self.hold_install() as install:
            version = self.probe((*self.prefix, '--version'), self.cwd, timeout=6)
            if not version.startswith('strata 0.2.30 (build 0.1.79; '):
                raise ValueError('Unverified Strata Control version.')
            for row in self._listing().values():
                with ExitStack() as stack:
                    models.append(self._inspect(stack, install, row)[0])
        self._verified = secrets.token_hex(16), models

    def _plan(self, base, cfg, path, port, files):
        plan = self._json(*base, '--plan').get('plan')
        effective = plan.get('effective') if isinstance(plan, dict) else None
        if (not isinstance(effective, dict) or effective.get('host') != '127.0.0.1' or effective.get('offline') is not True
                or effective.get('port') != port or plan.get('source_config') != str(path)
                or plan.get('model_name') != cfg['model_name'] or plan.get('engine_exe') != cfg['exe']
                or _roles(plan.get('engine_argv')) != files):
            raise ValueError('Strata did not confirm the reviewed offline launch, engine and weights.')
        return plan

    @contextmanager
    def _review(self, model, overrides):
        verified = self._verified
        if not verified or model not in verified[1]:
            raise ValueError('Verify Strata and refresh the library.')
        with self.hold_install() as install, ExitStack() as stack:
            row = self._listing().get(model['profile'])
            if not row:
                raise ValueError('The prepared Strata profile is no longer available.')
            current, cfg = self._inspect(stack, install, row)
            if current != model:
                raise ValueError('The Strata profile changed. Verify it again.')
            port = overrides.get('port', DEFAULT_INFERENCE_PORT)
            base = ['serve', '--profile', row['id'], '--host', '127.0.0.1', '--offline', '--port', str(port),
                    '--shutdown-timeout', '30']
            if 'parallel' in overrides:
                base.extend(['--parallel', str(overrides['parallel'])])
            files = model['weights'] + model['companions']
            native = self._plan(base, cfg, row['source_config'], port, files)
            if native.get('profile') != row['id'] or native.get('profile_revision') != row['revision']:
                raise ValueError('Strata resolved another profile revision.')
            derived = derived_config(cfg, native, overrides)
            derived['log'] = str(self.state / 'strata.engine.log')
            data = json.dumps(derived, sort_keys=True, allow_nan=False).encode()
            path, identity = stack.enter_context(self.snapshot(self.state, data))
            base[2] = str(path)
            plan = self._plan(base, cfg, path, port, files)
            settings = effective_settings(plan, overrides)
            report = self._json('doctor', '--profile', str(path)).get('report')
            if (not isinstance(report, dict) or report.get('ok') is not True or not settings['context'] or not settings['kv']
                    or self._verified is not verified or self._listing().get(row['id']) != row):
                raise ValueError('Strata could not validate the prepared configuration. Verify it again.')
            argv = [*self.prefix, *base, '--output', 'jsonl']
            key = _digest([model['revision'], identity, argv, str(self.cwd), settings, plan['engine_argv']])
            yield argv, port, settings, key, _digest([verified[0], key, overrides])

    def spec(self, model, options):
        if options.get('revision') != model['revision']:
            raise ValueError('Refresh and review the exact Strata revision.')
        overrides = validate_overrides({k: v for k, v in options.items() if k != 'revision'})
        with _private_inputs(), self._review(model, overrides) as reviewed:
            argv, port, settings, source, review = reviewed

        @contextmanager
        def hold():
            with ExitStack() as stack:
                with _private_inputs():
                    fresh = stack.enter_context(self._review(model, overrides))
                    if fresh != reviewed:
                        raise RuntimeError('Strata review changed before Switch.')
                yield

        def before_claim():
            if not self._verified or _digest([self._verified[0], source, overrides]) != review:
                raise RuntimeError('Strata verification changed before Switch.')

        return LaunchSpec(STRATA, argv, model['name'], port, settings, self.cwd, before_claim, review, hold,
                          source_key=source, policy=self)

    def launch(self, spec):
        return self._launch(tuple(spec.argv), self.cwd)

    def ready(self, spec, connected):
        def read(path):
            return read_running_server_json(LoopbackEndpoint(spec.port), path=path, connected=connected)

        health = read('/health')
        if health.get('service') != 'strata' or health.get('loaded') is not True:
            return False
        models = read('/v1/models').get('data')
        if not isinstance(models, list) or len(models) != 1 or not isinstance(models[0], dict):
            return False
        meta = models[0].get('meta')
        if (models[0].get('id') != spec.model_name or not isinstance(meta, dict)
                or meta.get('n_ctx') != spec.settings['context']):
            return False
        engine = read('/metrics').get('engine')
        return isinstance(engine, dict) and engine.get('kv') == spec.settings['kv']
