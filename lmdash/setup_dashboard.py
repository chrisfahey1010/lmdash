"""Same-origin setup view; independent of managed run ownership."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import shlex
import stat
from threading import Lock
import tomllib
from typing import Protocol, TypedDict

from . import endpoints
from .adapters import LlamaCpp
from .endpoints import ListenerKind, LoopbackEndpoint, ProbeState, probe_models
from .engine import file_signature, files_current, pinned_cpu_starter_argv
from .library import Library
from .settings import ProfilePaths, Settings, profile_directory, read_config_file
from .setup import (SCHEMA_VERSION, Check, Result, SetupChoices, apply, engine_candidates, plan,
                    plan_engine_candidate)
from .supervisor import Supervisor


_CANDIDATE_LABELS = {
    'configured': 'Locally configured llama.cpp',
    'pinned': 'llama.cpp CPU starter (b12359)',
    'system': 'System llama.cpp package',
    'system_local': 'Locally installed llama.cpp',
}
_REGISTER_COMMAND = '.venv/bin/python -B -m lmdash setup plan --details --llama-binary "/absolute/path/to/llama-server"'
# The basic foreground offer is for the tested b12359 Linux x64 CPU pair only.
_STARTER_BINARY = 'engines/llama-b12359/llama-server'
_STARTER_FILE = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
_STARTER_ENGINE = (17864, 'cf07a7d6b6d2c61064105cc0a81360cb5830aacd3d1a949b80eaea3a96fa409f')
_STARTER_MODEL = (491400032, '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db')


@dataclass(frozen=True)
class _ManualPreview:
    binary: tuple
    signatures: dict
    port: int
    command: str


class Observation(TypedDict):
    port: int
    state: str
    reason: str
    model_ids: list[str]
    verified: bool


class ListenerClassifier(Protocol):
    def __call__(self, endpoint: LoopbackEndpoint, *, registered_binary: Path | None) -> ListenerKind: ...


def _unverified(port: int, state: str, reason: str) -> Observation:
    return {'port': port, 'state': state, 'reason': reason, 'model_ids': [], 'verified': False}


def _engine_identity(binary: Path | None) -> tuple | None:
    if binary is not None:
        try:
            return binary, *file_signature(binary)
        except (OSError, ValueError):
            pass
    return None


def _matches_asset(path: Path, asset: tuple[int, str]) -> bool:
    size, digest = asset
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
        with os.fdopen(fd, 'rb') as file:
            info = os.fstat(fd)
            if info.st_size != size or not stat.S_ISREG(info.st_mode):
                return False
            checksum = sha256()
            while size > 0:
                data = file.read(min(size, 1024 * 1024))
                if not data:
                    return False
                checksum.update(data)
                size -= len(data)
            return os.fstat(fd).st_ctime_ns == info.st_ctime_ns and checksum.hexdigest() == digest
    except OSError:
        return False


class SetupDashboard:
    def __init__(self, *, paths: ProfilePaths, port: int, library: Library,
                 llama: LlamaCpp, supervisor: Supervisor,
                 classify: ListenerClassifier | None = None):
        self.paths, self.port = paths, port
        self.library, self.llama, self.supervisor = library, llama, supervisor
        self._classify = classify
        self._saved_observation: Observation | None = None
        self._verified_engine: tuple | None = None
        self._manual: _ManualPreview | None = None
        self._transaction = Lock()

    def _profile(self) -> tuple[Settings, Path | None]:
        try:
            with profile_directory(self.paths.config_path.parent) as directory:
                snapshot = read_config_file(self.paths.config_path.name, directory=directory)
        except FileNotFoundError:
            snapshot = None
        raw = snapshot.raw if snapshot is not None else None
        settings = Settings.parse(self.paths, raw)
        # A legacy PATH/home fallback is not an owner registration.
        explicitly_registered = raw is not None and 'llama_binary' in tomllib.loads(raw.decode('utf-8'))
        return settings, settings.binary if explicitly_registered else None

    def _settings(self) -> Settings:
        return self._profile()[0]

    def _reserved(self, port: int, settings: Settings) -> bool:
        return port in (self.port, settings.port, settings.comfyui_port)

    def _observation(self, settings: Settings) -> Observation | None:
        port = settings.observe_llm_port
        if port is None:
            return None
        if self._reserved(port, settings):
            return _unverified(port, 'conflict', 'port_conflicts_with_config')
        if (saved := self._saved_observation) is not None and saved['port'] == port:
            return saved
        return _unverified(port, 'skipped', 'endpoint_configured_not_checked')

    def observation(self) -> Observation | None:
        try:
            return self._observation(self._settings())
        except (OSError, ValueError, RuntimeError):
            # An unreadable setup config must not hide the existing runtime view.
            return None

    def test_connection(self, port: int) -> Observation:
        with self._transaction:
            return self._test_connection(port)

    def _test_connection(self, port: int) -> Observation:
        endpoint = LoopbackEndpoint(port)
        settings, registered = self._profile()
        if self._reserved(port, settings):
            return _unverified(port, 'conflict', 'port_conflicts_with_config')
        # The Linux classifier is an independent adapter; missing evidence
        # (including builds that omit the classifier) never permits probing.
        classify = self._classify or getattr(endpoints, 'classify_listener', None)
        kind = (classify(endpoint, registered_binary=registered) if classify is not None
                else ListenerKind.UNIDENTIFIED)
        result = probe_models(endpoint, listener=kind)
        observed: Observation = {'port': port, 'state': result.state.value, 'reason': result.reason.value,
                                 'model_ids': list(result.model_ids), 'verified': result.connection_verified}
        if settings.observe_llm_port == port:
            self._saved_observation = observed
        return observed

    def _apply(self, proposed: Result) -> Result:
        return apply(proposed.plan_id, paths=self.paths) if proposed.plan_id is not None else proposed

    def connect(self, port: int) -> Observation:
        with self._transaction:
            observed = self._test_connection(port)
            # An empty, valid OpenAI model list is connected but not verified.
            if observed['state'] != ProbeState.REACHABLE:
                return observed
            result = self._apply(plan(SetupChoices(observe_llm_port=port), paths=self.paths))
            if result.status != 'ok':
                check = next(iter(result.checks.values()))
                return _unverified(port, 'conflict', check.reason)
            if self._settings().observe_llm_port != port:
                return _unverified(port, 'conflict', 'plan_stale')
            self._saved_observation = observed
            return observed

    def register_engine(self, candidate_id: str) -> dict:
        if candidate_id not in _CANDIDATE_LABELS:
            raise ValueError('Choose a listed engine candidate.')
        with self._transaction:
            proposed = plan_engine_candidate(candidate_id, paths=self.paths)
            result = self._apply(proposed)
            if result.status != 'ok':
                check = next(iter(result.checks.values()))
                return self._status(engine_issue=check)
            selected = proposed.checks['change_llama_binary'].details['after']
            deployed = self._settings().binary
            if deployed != Path(selected):
                return self._status(engine_issue=Check('conflict', 'plan_stale'))
            self.llama.binary = deployed
            verified = result.checks.get('llama_binary')
            if verified is not None and verified.status == 'available':
                self._verified_engine = _engine_identity(deployed)
            self._prepare_manual(self._settings())
            return self._status()

    def indexed_models_changed(self) -> None:
        with self._transaction:
            try:
                self._prepare_manual(self._settings())
            except (OSError, ValueError, RuntimeError):
                # An unavailable setup command must not invalidate Add/Scan.
                self._manual = None

    def recheck(self) -> dict:
        """Recheck prerequisites explicitly; never probe a server or launch a workload."""
        self.indexed_models_changed()
        return self.status()

    def _prepare_manual(self, settings: Settings) -> None:
        if self._manual_command(settings) is not None:
            return
        self._manual = None
        binary = settings.binary
        if (self.supervisor.available or not self.llama.basic or binary is None
                or self.llama.binary != binary or binary != settings.data / _STARTER_BINARY):
            return
        identity = _engine_identity(binary)
        if identity is None or not _matches_asset(binary, _STARTER_ENGINE):
            return
        port = self.llama.default_port
        if self._reserved(port, settings):
            return
        for model in self.library.models():
            path = Path(model['path'])
            if (not model['available'] or path.name != _STARTER_FILE or not str(path).isprintable()
                    or model['shards'] != [str(path)] or not _matches_asset(path, _STARTER_MODEL)):
                continue
            try:
                argv = pinned_cpu_starter_argv(binary, model, port=port)
            except (OSError, ValueError, RuntimeError):
                continue
            self._manual = _ManualPreview(identity, model['file_signatures'], port, shlex.join(argv))
            return

    def _manual_command(self, settings: Settings) -> str | None:
        manual = self._manual
        if (manual is not None and manual.binary == _engine_identity(settings.binary)
                and not self._reserved(manual.port, settings)
                and files_current(manual.signatures)):
            return manual.command
        return None

    def _status(self, *, engine_issue: Check | None = None) -> dict:
        settings = self._settings()
        checks = engine_candidates(paths=self.paths)
        candidates = [{'id': key, 'label': label} for key, label in _CANDIDATE_LABELS.items()
                      if key in checks and checks[key].status == 'candidate']
        configured = checks.get('configured')
        if engine_issue is not None:
            state = 'unsupported' if engine_issue.status == 'unsupported' else 'needs_input'
            reason = engine_issue.reason
        elif configured is not None and configured.status != 'candidate':
            state, reason = configured.status, configured.reason
        elif configured is not None and settings.binary is not None and settings.binary == self.llama.binary:
            # A locally selected path is an explicit registration, not a newly
            # discovered binary. Do not run even this binary on guide reads.
            registered = _engine_identity(settings.binary)
            state = 'available'
            reason = ('engine_capabilities_verified' if registered and registered == self._verified_engine
                      else 'engine_registered')
        elif candidates:
            state, reason = 'candidate', 'engine_candidate_found'
        elif (settings.legacy and settings.binary is not None and os.access(settings.binary, os.X_OK)
              and _engine_identity(settings.binary) is not None):
            state, reason = 'available', 'legacy_engine_configured'
        else:
            state, reason = 'not_configured', 'engine_not_configured'
        model_available = any(model['available'] for model in self.library.models())
        return {
            'version': SCHEMA_VERSION,
            'legacy': settings.legacy,
            'engine': {'state': state, 'reason': reason, 'candidates': candidates},
            'model': {'state': 'available' if model_available else 'not_configured',
                      'reason': 'gguf_available' if model_available else 'gguf_not_configured'},
            'supervisor': self.supervisor.describe(),
            'observation': self._observation(settings),
            'manual_command': self._manual_command(settings),
            'engine_register_command': _REGISTER_COMMAND,
        }

    def status(self) -> dict:
        return self._status()
