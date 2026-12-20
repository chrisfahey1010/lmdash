"""Same-origin setup view; independent of managed run ownership."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import secrets
import shlex
import stat
from threading import Lock
from time import monotonic
from typing import Callable, Literal, Protocol, TypedDict, cast

from . import endpoints, starter_assets
from ._listener_metadata import listener_inodes
from .adapters import LLAMA_CPP, LaunchSpec, LlamaCpp
from .endpoints import ListenerKind, LoopbackEndpoint, ProbeState, probe_models
from .engine import file_signature, files_current, pinned_cpu_starter_argv
from .library import Library
from .llama_discovery import clean_path, linux_hints
from .services import (LEGACY_SERVICE_IDS, LEGACY_SOCKET_ID, PRIVATE_SOCKET_ID, check_integration,
                       control as legacy_control, control_managed_comfyui, control_private_socket,
                       integration_control_lock, integration_issue, managed_comfyui, private_socket_row, services)
from .settings import (PUBLIC_SERVICES, FileSnapshot, ProfilePaths, PublicService, ReservationBusy, Settings,
                       UnsafeProfile, locked_config, locked_reservations, merge_config, publish_private,
                       read_config_file, validate_port)
from .setup import (SCHEMA_VERSION, Check, Result, SetupChoices, _candidate_paths, _raw, _snapshot, apply,
                    _plan, _trusted_candidate, engine_candidates, plan, plan_engine_candidate)
from .supervisor import Supervisor


_CANDIDATE_LABELS = {
    'configured': 'Locally configured llama.cpp',
    'pinned': f'llama.cpp CPU starter ({starter_assets.ENGINE.revision})',
    'system': 'System llama.cpp package',
    'system_local': 'Locally installed llama.cpp',
}

# The basic foreground offer is for the tested b13504 Linux x64 CPU pair only.
_STARTER_ENGINE = starter_assets.MANUAL_ENGINE
_STARTER_MODEL = starter_assets.MANUAL_MODEL


@dataclass(frozen=True)
class _ManualPreview:
    model_id: str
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


@dataclass(frozen=True)
class _ObservationCheck:
    observation: Observation
    sockets: frozenset[str] = frozenset()


def _listener_snapshot(port: int) -> frozenset[str]:
    """Bounded local metadata only; ambiguity cannot produce a match."""
    try:
        return listener_inodes(port, monotonic() + 0.1)
    except (OSError, ValueError):
        return frozenset()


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
                 classify: ListenerClassifier | None = None, boot_settings: Settings | None = None,
                 run_port_claimed: Callable[[int], bool] | None = None,
                 install_kind: Literal['source', 'bundle', 'deb'] = 'source'):
        self.paths, self.port = paths, port
        self.library, self.llama, self.supervisor = library, llama, supervisor
        self.install_kind = install_kind
        self._classify = classify
        self._boot_settings = boot_settings
        self._read_safe_profile = False
        self._run_port_claimed = run_port_claimed
        self._saved_observation: _ObservationCheck | None = None
        self._integration_checks: dict[PublicService, dict] = {}
        self._manual: _ManualPreview | None = None
        self._starter = starter_assets.StarterAssets(paths.data)
        self._verified_starter_engine: tuple | None = None
        self._verified_starter_model: tuple | None = None
        self._transaction = Lock()
        self._action_key = secrets.token_bytes(32)

    def _profile(self) -> tuple[Settings, Path | None]:
        settings = Settings.parse(self.paths, _raw(_snapshot(self.paths)))
        self._read_safe_profile = True
        # A legacy PATH/home fallback is not an owner registration.
        return settings, settings.registered_llama_binary

    def _settings(self) -> Settings:
        return self._profile()[0]

    def _reserved(self, port: int, settings: Settings) -> bool:
        return port in (self.port, settings.port, *settings.integration_ports(legacy_defaults=True))

    def integration_port_reserved(self, port: int) -> bool:
        try:
            settings = self._settings()
        except (OSError, RuntimeError, ValueError) as exc:
            settings = self._legacy_fallback(exc)
            if settings is None or not settings.legacy:
                raise RuntimeError('The local port reservations could not be verified.') from exc
        return self._port_reserved_in_config(port, settings)

    @staticmethod
    def _port_reserved_in_config(port: int, settings: Settings) -> bool:
        return port in (*settings.integration_ports(legacy_defaults=True), settings.observe_llm_port)

    def legacy_probe_allowed(self, port: int) -> bool:
        # Boot settings suffice for launch reservations, but never authorize
        # passive HTTP to an unowned listener when the profile cannot be read safely.
        try:
            settings = self._settings()
        except (OSError, RuntimeError, ValueError):
            return False
        return self._legacy(settings) and not self._port_reserved_in_config(port, settings)

    def _integration_reserved(self, service: PublicService, port: int, settings: Settings) -> bool:
        if port in (self.port, self.llama.default_port, *settings.integration_conflicts(service)):
            return True
        try:
            return self._run_port_claimed is not None and self._run_port_claimed(port)
        except RuntimeError:
            return True  # An unreadable ownership record cannot safely be ruled out.

    def _legacy(self, settings: Settings) -> bool:
        # Deleting a versioned config while running must not enable implicit
        # legacy discovery just because the catalog now exists.
        return settings.legacy and (self._boot_settings is None or self._boot_settings.legacy)

    def _legacy_fallback(self, exc: Exception) -> Settings | None:
        # Older installs did not require setup-writer permissions for reads.
        # Never fall back to implicit controls after reading newer settings.
        if not self._read_safe_profile and isinstance(exc, UnsafeProfile):
            return self._boot_settings
        return None

    @staticmethod
    def _legacy_excluded(settings: Settings) -> set[str]:
        excluded = {service for service in PUBLIC_SERVICES if not settings.uses_legacy_integration(service)}
        if settings.private_socket is not None and LEGACY_SOCKET_ID is not None:
            excluded.add(LEGACY_SOCKET_ID)
        return excluded

    def _action_token(self, snapshot: FileSnapshot, service: str, action: str, port: int | None, evidence) -> str:
        context = json.dumps((snapshot.identity, service, action, port, evidence), sort_keys=True).encode()
        return hmac.new(self._action_key, context + b'\0' + snapshot.raw, 'sha256').hexdigest()

    def _action_row(self, row: dict, snapshot: FileSnapshot | None, evidence) -> dict:
        if snapshot is not None and len(row['actions']) == 1:
            row['action_token'] = self._action_token(snapshot, row['id'], row['actions'][0], row.get('port'), evidence)
        return row

    def service_rows(self) -> list[dict] | None:
        # Let status distinguish reservations in flight from a confirmed empty list.
        with locked_reservations(self.paths.state):
            return self._service_rows()

    def _service_rows(self) -> list[dict] | None:
        try:
            snapshot = _snapshot(self.paths)
            settings = Settings.parse(self.paths, _raw(snapshot))
            self._read_safe_profile = True
        except (OSError, ValueError, RuntimeError) as exc:
            if (boot := self._legacy_fallback(exc)) is not None and boot.legacy:
                return services(exclude=self._legacy_excluded(boot))
            return None
        selected: dict[PublicService, int] = {service: port for service in PUBLIC_SERVICES
                                             if (port := settings.integration_port(service)) is not None
                                             and not (self._legacy(settings) and settings.uses_legacy_integration(service))}
        rows = services(exclude=self._legacy_excluded(settings)) if self._legacy(settings) else []
        if settings.private_socket is not None:
            row, evidence = private_socket_row(settings.private_socket, available=self.supervisor.available)
            rows.append(self._action_row(row, snapshot, evidence))
        checks = self._integration_checks
        for service, port in selected.items():
            unit = settings.comfyui_unit if service == 'comfyui' else None
            if self._integration_reserved(service, port, settings):
                rows.append(integration_issue(service, port, 'port_conflicts_with_config',
                                              mode='managed' if unit else 'observed'))
            elif unit is not None:
                row, evidence = managed_comfyui(port, unit, available=self.supervisor.available)
                rows.append(self._action_row(row, snapshot, evidence))
            elif (checked := checks.get(service)) is not None and checked['port'] == port:
                rows.append(dict(checked))
            else:
                rows.append(integration_issue(service, port, 'endpoint_configured_not_checked', mode='observed'))
        return rows

    def service_control(self, service: str, action: str, expected_action_token: str | None = None) -> dict:
        if action not in ('start', 'stop') or service not in (PRIVATE_SOCKET_ID, *LEGACY_SERVICE_IDS):
            raise ValueError('Unknown service or action')
        with locked_reservations(self.paths.state):
            return self._service_control(service, action, expected_action_token)

    def _service_control(self, service: str, action: str, expected_action_token: str | None) -> dict:
        changed = 'The integration changed. Refresh status before confirming again.'

        def compatibility_control(settings):
            return legacy_control(service, action, state_dir=self.paths.state,
                                  migrate_legacy_lock=True,
                                  port_reserved=lambda port: self._integration_reserved(cast(PublicService, service), port, settings))

        def authorize(snapshot, port, evidence):
            # The locked descriptor protects cooperating writers. Reopen the
            # current pathname too, in case a manual edit replaced the directory.
            if (not hmac.compare_digest(self._action_token(snapshot, service, action, port, evidence).encode(),
                                        (expected_action_token or '').encode())
                    or _snapshot(self.paths) != snapshot):
                raise RuntimeError(changed)

        try:
            settings = self._settings()
        except (OSError, ValueError, RuntimeError) as exc:
            if (expected_action_token is None and (boot := self._legacy_fallback(exc)) is not None
                    and boot.legacy and service != PRIVATE_SOCKET_ID
                    and service not in self._legacy_excluded(boot)):
                return compatibility_control(boot)
            raise RuntimeError('The local integration configuration could not be verified.') from exc
        if service == 'comfyui' and settings.comfyui_unit is not None:
            self.supervisor.require()
            if expected_action_token is None:
                raise RuntimeError(changed)
            with integration_control_lock(self.paths.state, service), locked_config(self.paths) as directory:
                snapshot = read_config_file(self.paths.config_path.name, directory=directory)
                settings = Settings.parse(self.paths, _raw(snapshot))
                port, unit = settings.comfyui_port, settings.comfyui_unit
                if snapshot is None or unit is None or port is None or self._integration_reserved('comfyui', port, settings):
                    raise RuntimeError('The managed integration or its port is not available.')
                return control_managed_comfyui(port, unit, action, lambda evidence: authorize(snapshot, port, evidence))
        if service == PRIVATE_SOCKET_ID and settings.private_socket is not None:
            self.supervisor.require()
            if expected_action_token is None:
                raise RuntimeError(changed)
            with integration_control_lock(self.paths.state, service), locked_config(self.paths) as directory:
                snapshot = read_config_file(self.paths.config_path.name, directory=directory)
                if snapshot is None or (mapping := Settings.parse(self.paths, _raw(snapshot)).private_socket) is None:
                    raise RuntimeError('The private socket integration is not configured.')
                return control_private_socket(mapping, action, lambda evidence: authorize(snapshot, None, evidence))
        if expected_action_token is not None:
            raise RuntimeError(changed)
        if (self._legacy(settings) and service != PRIVATE_SOCKET_ID and service not in self._legacy_excluded(settings)):
            return compatibility_control(settings)
        raise RuntimeError('This integration does not have managed controls.')

    def integration(self, service: PublicService, port: int, *, save: bool) -> dict:
        if service not in PUBLIC_SERVICES:
            raise ValueError('Choose a supported integration.')
        validate_port(port)
        try:
            with self._transaction, locked_reservations(self.paths.state):
                before = _snapshot(self.paths)
                raw = _raw(before)
                settings = Settings.parse(self.paths, raw)
                self._read_safe_profile = True
                if save and (issue := settings.observe_integration_issue(service)):
                    return integration_issue(service, port, issue)
                if self._integration_reserved(service, port, settings):
                    return integration_issue(service, port, 'port_conflicts_with_config')
                row = check_integration(service, port)
                saved = settings.integration_port(service) == port
                if save and row['state'] == 'running':
                    merged = merge_config(settings, raw, {f'{service}_port': port})
                    path = self.paths.config_path
                    with locked_config(self.paths, create=before is None) as directory:
                        if read_config_file(path.name, directory=directory) != before:
                            return integration_issue(service, port, 'plan_stale')
                        if self._integration_reserved(service, port, settings):
                            return integration_issue(service, port, 'port_conflicts_with_config')
                        if raw != merged:
                            publish_private(path, directory, merged, expected=before)
                        current = read_config_file(path.name, directory=directory)
                        if current is None or current.raw != merged:
                            return integration_issue(service, port, 'plan_stale')
                        saved = Settings.parse(self.paths, current.raw).integration_port(service) == port
                        if not saved:
                            return integration_issue(service, port, 'plan_stale')
                if saved:
                    self._integration_checks[service] = dict(row, mode='observed')
                return row
        except (ReservationBusy, BlockingIOError):
            return integration_issue(service, port, 'config_busy')
        except (OSError, ValueError, RuntimeError):
            return integration_issue(service, port, 'config_not_accessible')

    def _observation(self, settings: Settings) -> Observation | None:
        port = settings.observe_llm_port
        if port is None:
            return None
        if self._reserved(port, settings):
            return _unverified(port, 'conflict', 'port_conflicts_with_config')
        if (saved := self._saved_observation) is not None and saved.observation['port'] == port:
            return saved.observation
        return _unverified(port, 'skipped', 'endpoint_configured_not_checked')

    def observation(self) -> Observation | None:
        try:
            return self._observation(self._settings())
        except (OSError, ValueError, RuntimeError):
            # An unreadable setup config must not hide the existing runtime view.
            return None

    def observation_matches_listener(self, observation: Observation) -> bool:
        """Display hint only: correlate the listening sockets, not model health or ownership."""
        saved = self._saved_observation
        return bool(saved is not None and saved.observation is observation and saved.sockets
                    and saved.sockets == _listener_snapshot(observation['port'])
                    and saved is self._saved_observation)

    def test_connection(self, port: int) -> Observation:
        try:
            with self._transaction, locked_reservations(self.paths.state):
                return self._test_connection(port).observation
        except ReservationBusy:
            return _unverified(port, 'conflict', 'config_busy')

    def _test_connection(self, port: int) -> _ObservationCheck:
        endpoint = LoopbackEndpoint(port)
        settings, registered = self._profile()
        if self._reserved(port, settings):
            return _ObservationCheck(_unverified(port, 'conflict', 'port_conflicts_with_config'))
        try:
            if self._run_port_claimed is not None and self._run_port_claimed(port):
                return _ObservationCheck(_unverified(port, 'conflict', 'port_conflicts_with_config'))
        except RuntimeError:
            return _ObservationCheck(_unverified(port, 'conflict', 'port_conflicts_with_config'))
        # Collect evidence on both sides of the explicit check. The snapshot is not
        # a substitute for the existing classifier or an authorization to probe.
        before = _listener_snapshot(port)
        # The Linux classifier is an independent adapter; missing evidence
        # (including builds that omit the classifier) never permits probing.
        classify = self._classify or getattr(endpoints, 'classify_listener', None)
        kind = (classify(endpoint, registered_binary=registered) if classify is not None
                else ListenerKind.UNIDENTIFIED)
        result = probe_models(endpoint, listener=kind)
        observed: Observation = {'port': port, 'state': result.state.value, 'reason': result.reason.value,
                                 'model_ids': list(result.model_ids), 'verified': result.connection_verified}
        stable = before and result.state == ProbeState.REACHABLE and before == _listener_snapshot(port)
        checked = _ObservationCheck(observed, before if stable else frozenset())
        if settings.observe_llm_port == port:
            self._saved_observation = checked
        return checked

    def _apply(self, proposed: Result) -> Result:
        return apply(proposed.plan_id, paths=self.paths) if proposed.plan_id is not None else proposed

    def connect(self, port: int) -> Observation:
        with self._transaction:
            try:
                with locked_reservations(self.paths.state):
                    checked = self._test_connection(port)
            except ReservationBusy:
                return _unverified(port, 'conflict', 'config_busy')
            observed = checked.observation
            # An empty, valid OpenAI model list is connected but not verified.
            if observed['state'] != ProbeState.REACHABLE:
                return observed
            result = self._apply(plan(SetupChoices(observe_llm_port=port), paths=self.paths))
            if result.status != 'ok':
                check = next(iter(result.checks.values()))
                return _unverified(port, 'conflict', check.reason)
            if self._settings().observe_llm_port != port:
                return _unverified(port, 'conflict', 'plan_stale')
            self._saved_observation = checked
            return observed

    def starter_access(self) -> starter_assets.StarterAssets:
        if not self._starter.supported() or self._settings().legacy:
            raise RuntimeError('Guided CPU starter setup is unavailable in this profile.')
        return self._starter

    def guard_shutdown(self, close_run_gate: Callable[[], None]) -> None:
        self._starter.guard_shutdown(close_run_gate)

    def use_starter_engine(self) -> dict:
        self.starter_access()
        return self.register_engine('starter', starter=True)

    def _llama_review(self, raw, path, identity):
        evidence = repr(('llama-server', raw, str(path), identity)).encode()
        return hmac.new(self._action_key, evidence, sha256).hexdigest()

    def find_llama(self, path: str | None) -> dict:
        raw = _raw(_snapshot(self.paths))
        settings = Settings.parse(self.paths, raw)
        configured = settings.registered_llama_binary
        hints = linux_hints()
        if path is not None:
            value = clean_path(path)
            target = Path(value).expanduser() if value.startswith('~/') else Path(value)
            if not target.is_absolute():
                raise ValueError('Enter an absolute path to llama-server or its folder.')
            hints = (target,) if target.name == 'llama-server' else tuple(
                target / suffix / 'llama-server' for suffix in ('', 'bin', 'build/bin'))
        elif configured:
            hints = (configured, *hints)
        rows = {}
        for hint in hints:
            try:
                binary = hint.resolve(strict=True)
                clean_path(str(binary))
            except (ValueError, OSError, RuntimeError):
                continue
            if binary in rows or binary.name != 'llama-server' or binary == self._starter.engine_path:
                continue
            check, trusted, identity = _trusted_candidate('local', binary)
            row = {'path': str(binary)}
            if trusted and identity:
                row['review_id'] = self._llama_review(raw, trusted, identity)
            else:
                row['issue'] = ('Check ownership and write permissions on the file and its parent folders.'
                                if check.status == 'unsupported' else 'Not an executable file. Check its permissions.')
            rows[binary] = row
            if len(rows) >= 24:
                break
        return {'configured': str(configured) if configured else None, 'candidates': list(rows.values())}

    def use_llama(self, path: str, review_id: str) -> dict:
        def reviewed(raw, binary, identity):
            return hmac.compare_digest(self._llama_review(raw, binary, identity), review_id)

        return self.register_engine('local', local=SetupChoices(llama_binary=path), reviewed=reviewed)

    def register_engine(self, candidate_id: str, *, starter: bool = False,
                        local: SetupChoices | None = None, reviewed=None) -> dict:
        if local is None and candidate_id not in _CANDIDATE_LABELS and not (starter and candidate_id == 'starter'):
            raise ValueError('Choose a listed engine candidate.')
        with self._transaction:
            settings = self._settings()
            attempted = _candidate_paths(settings).get(candidate_id)
            signature = None
            if starter and settings.llama_binary_literal not in (None, str(self._starter.engine_path)):
                raise RuntimeError('A different engine is registered. LMDash did not replace it.')
            if attempted == self._starter.engine_path:
                self._verified_starter_engine = None
                signature = self._starter.engine_signature()
            if local is not None:
                proposed = _plan(local, paths=self.paths, candidate_id='local', reviewed=reviewed)
                if proposed.plan_id is None and any(c.reason == 'plan_stale' for c in proposed.checks.values()):
                    raise RuntimeError('The installation or your settings changed. Search again before continuing.')
            else:
                proposed = plan_engine_candidate(candidate_id, paths=self.paths)
            if proposed.plan_id is not None:
                attempted = Path(proposed.checks['change_llama_binary'].details['after'])
            result = self._apply(proposed)
            if result.status != 'ok':
                self.llama.forget_confirmation(attempted)
                check = next(iter(result.checks.values()))
                if starter and check.reason in ('starter_custom_engine', 'plan_stale'):
                    raise RuntimeError('The engine configuration changed. LMDash did not replace it.')
                if signature is not None and check.reason == 'starter_asset_changed':
                    raise starter_assets.RejectedCachedAsset(starter_assets.ENGINE.id)
                return self._status(engine_issue=check)
            settings = self._settings()
            deployed = settings.registered_llama_binary
            verified = result.checks.get('llama_binary')
            checked = verified.confirmation if verified else None
            if checked is None or deployed != checked.path:
                self.llama.forget_confirmation(attempted)
                return self._status(engine_issue=Check('conflict', 'plan_stale'))
            if signature is not None:
                if self._starter.engine_signature() != signature:
                    self.llama.forget_confirmation(attempted)
                    return self._status(engine_issue=Check('conflict', 'starter_asset_changed'))
                self._verified_starter_engine = signature
            if not self.llama.accept_confirmation(checked.path, checked):
                self.llama.forget_confirmation(attempted)
                return self._status(engine_issue=Check('conflict', 'engine_candidate_changed'))
            self._prepare_manual(settings)
            return self._status()

    def add_starter_model(self) -> dict:
        with self._transaction:
            assets = self.starter_access()
            signature = assets.verify_model()
            model = self.library.add(str(assets.model_path), starter=True)
            if not self._starter_model(model) or signature != assets.model_signature():
                raise RuntimeError('The starter model changed during registration.')
            self._verified_starter_model = signature
            self._prepare_manual(self._settings())
            return self._status()

    def _starter_model(self, model: dict) -> bool:
        path = str(self._starter.model_path)
        return model['available'] and model['path'] == path and model['shards'] == [path]

    def _starter_model_checked(self) -> tuple:
        signature = self._starter.model_signature()
        if self._verified_starter_model != signature:
            signature = self._starter.verify_model()
            self._verified_starter_model = signature
        return signature

    def _starter_view(self, settings: Settings, models: list[dict]) -> dict | None:
        if settings.legacy or not self._starter.supported():
            return None
        try:
            engine = self._starter.engine_signature()
        except (OSError, RuntimeError, ValueError):
            engine = None
        try:
            self._starter.model_signature()
            model_downloaded = True
        except (OSError, RuntimeError, ValueError):
            model_downloaded = False
        model_id = next((model['id'] for model in models if model_downloaded and self._starter_model(model)), None)
        engine_verified = (engine is not None and self._verified_starter_engine == engine
                           and settings.llama_binary_literal == str(self._starter.engine_path)
                           and self.llama.confirmed() is not None)
        launch = ({'model_id': model_id, 'engine': LLAMA_CPP, 'options': {}, 'starter': True}
                  if engine_verified and model_id and self.supervisor.launch_available else None)
        return {'engine': starter_assets.ENGINE.public(), 'model': starter_assets.MODEL.public(),
                'engine_downloaded': engine is not None, 'model_downloaded': model_downloaded,
                'engine_verified': engine_verified, 'model_id': model_id, 'launch': launch,
                'blocked_engine': settings.llama_binary_literal not in (None, str(self._starter.engine_path))}

    def _starter_catalog_model(self, model_id: str, *, allow_removed: bool = False) -> dict | None:
        model = next((item for item in self.library.models() if item['id'] == model_id), None)
        if model is None and allow_removed:
            model = self.library.removed_model(model_id)
        return model if model is not None and self._starter_model(model) else None

    def starter_spec(self, model: dict, *, port: int | None = None, restore: bool = False) -> LaunchSpec:
        # Restore already holds the run reservation. Neither this builder nor
        # its guard may take _transaction: registration takes it before apply.
        assets = self.starter_access()
        checked = self.llama.confirmed()
        engine_signature = self._verified_starter_engine
        if (checked is None or checked.path != assets.engine_path
                or engine_signature != assets.engine_signature() or not self._starter_model(model)):
            raise RuntimeError('Verify the starter engine and add the starter model before launching.')
        model_signature = self._starter_model_checked()
        port = self.llama.default_port if port is None else port
        argv = pinned_cpu_starter_argv(assets.engine_path, model, port=port)

        def revalidate() -> None:
            try:
                settings = self._settings()
                current = self._starter_catalog_model(model['id'], allow_removed=restore)
                if (not settings.legacy and settings.llama_binary_literal == str(assets.engine_path)
                        and self.llama.confirmed() is checked and self._verified_starter_engine == engine_signature
                        and assets.engine_signature() == engine_signature and assets.model_signature() == model_signature
                        and current is not None):
                    return
            except (OSError, RuntimeError, ValueError):
                pass
            raise RuntimeError('The starter registration or files changed. Check them again before launching.')

        revalidate()
        return LaunchSpec(LLAMA_CPP, argv, assets.model_path.stem, port, cwd=assets.engine_path.parent,
                          before_claim=revalidate)

    def require_current_starter_engine(self) -> None:
        if self.llama.binary != self._starter.engine_path:
            return
        try:
            if self._verified_starter_engine == self._starter.engine_signature() and self.llama.confirmed() is not None:
                return
        except (OSError, RuntimeError, ValueError):
            pass
        raise RuntimeError('Check the starter engine again before using it.')

    def authorize_starter_test(self, record: dict) -> str:
        """Re-derive the pinned command without executing an engine, including after restart."""
        assets = self.starter_access()
        configuration = record['configuration']
        model_id = configuration.get('model_id')
        if (not isinstance(model_id, str) or not model_id
                or configuration.get('options') != {} or configuration.get('preset_id') is not None):
            raise RuntimeError('The managed run did not use the fixed CPU starter recipe.')
        if (saved_port := configuration.get('starter_port')) is not None and (
                type(saved_port) is not int or saved_port != record['port']):
            raise RuntimeError('The running starter port does not match its saved configuration.')
        # Runs supplies only the ownership-checked persisted starter record.
        model = self._starter_catalog_model(model_id, allow_removed=True)
        alias = assets.model_path.stem
        if model is None or record.get('identity') != alias or record['name'] != alias:
            raise RuntimeError('The pinned starter model is not registered for this run.')
        verified = assets.engine_signature()
        if verified != self._verified_starter_engine:
            verified = assets.verify_engine()
        model_signature = self._starter_model_checked()
        argv = pinned_cpu_starter_argv(assets.engine_path, model, port=record['port'])
        if (argv != record['argv'] or assets.engine_signature() != verified
                or assets.model_signature() != model_signature):
            raise RuntimeError('The running starter no longer matches the verified CPU recipe.')
        return alias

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
        models = self.library.models()
        if self._manual_command(settings, models) is not None:
            return
        self._manual = None
        binary = settings.binary
        checked = self.llama.confirmed()
        if (self.supervisor.launch_available or not self.llama.basic or binary is None or checked is None or binary != checked.path
                or binary not in (settings.data / starter_assets.MANUAL_BINARY, self._starter.engine_path)):
            return
        guided = binary == self._starter.engine_path
        identity = _engine_identity(binary)
        if identity is None or (not guided and not _matches_asset(binary, _STARTER_ENGINE)):
            return
        if guided and self._starter.engine_signature() != self._verified_starter_engine:
            return
        port = self.llama.default_port
        if self._reserved(port, settings):
            return
        for model in models:
            path = Path(model['path'])
            if (not model['available'] or path.name != starter_assets.MODEL.filename or not str(path).isprintable()
                    or model['shards'] != [str(path)]):
                continue
            try:
                if guided:
                    if not self._starter_model(model):
                        continue
                    self._starter_model_checked()
                elif not _matches_asset(path, _STARTER_MODEL):
                    continue
                argv = pinned_cpu_starter_argv(binary, model, port=port)
            except (OSError, ValueError, RuntimeError):
                continue
            self._manual = _ManualPreview(model['id'], identity, model['file_signatures'], port, shlex.join(argv))
            return

    def _manual_command(self, settings: Settings, models: list[dict]) -> str | None:
        manual = self._manual
        checked = self.llama.confirmed() if manual is not None else None
        if (manual is not None and checked is not None and checked.path == settings.binary
                and any(model['id'] == manual.model_id for model in models)
                and manual.binary == _engine_identity(settings.binary)
                and not self._reserved(manual.port, settings)
                and files_current(manual.signatures)):
            try:
                self.require_current_starter_engine()
            except RuntimeError:
                return None
            return manual.command
        return None

    def _status(self, *, engine_issue: Check | None = None) -> dict:
        models = self.library.models()
        model_available = any(model['available'] for model in models)
        model = {'state': 'available' if model_available else 'not_configured',
                 'reason': 'gguf_available' if model_available else 'gguf_not_configured'}
        try:
            settings = self._settings()
        except UnsafeProfile as exc:
            boot = self._legacy_fallback(exc)
            if boot is None or not boot.legacy:
                raise
            # Keep the existing workspace on boot settings. Do not use that
            # fallback to authorize setup writes, candidate execution or probes.
            return {'version': SCHEMA_VERSION, 'install_kind': self.install_kind, 'legacy': True,
                    'config_read_only': True, 'engine': {'state': 'needs_input',
                    'reason': 'config_not_editable', 'candidates': []}, 'model': model,
                    'supervisor': self.supervisor.describe(), 'observation': None, 'manual_command': None}
        checks = engine_candidates(paths=self.paths)
        candidates = [{'id': key, 'label': label} for key, label in _CANDIDATE_LABELS.items()
                      if key in checks and checks[key].status == 'candidate']
        configured = checks.get('configured')
        if engine_issue is not None:
            state = 'unsupported' if engine_issue.status == 'unsupported' else 'needs_input'
            reason = engine_issue.reason
        elif configured is not None and configured.status != 'candidate':
            state, reason = configured.status, configured.reason
        elif configured is not None:
            checked = self.llama.confirmed()
            if checked is not None and checked.path == settings.registered_llama_binary:
                state, reason = 'available', 'engine_capabilities_verified'
            elif settings.legacy and settings.binary == self.llama.binary:
                state, reason = 'available', 'legacy_engine_configured'
            else:
                state, reason = 'candidate', 'engine_registered_unchecked'
        elif candidates:
            state, reason = 'candidate', 'engine_candidate_found'
        elif (settings.legacy and settings.binary is not None and os.access(settings.binary, os.X_OK)
              and _engine_identity(settings.binary) is not None):
            state, reason = 'available', 'legacy_engine_configured'
        else:
            state, reason = 'not_configured', 'engine_not_configured'
        return {
            'version': SCHEMA_VERSION,
            'install_kind': self.install_kind,
            'legacy': settings.legacy,
            'engine': {'state': state, 'reason': reason, 'candidates': candidates},
            'model': model,
            'supervisor': self.supervisor.describe(),
            'observation': self._observation(settings),
            'manual_command': self._manual_command(settings, models) if reason == 'engine_capabilities_verified' else None,
            'starter': self._starter_view(settings, models),
        }

    def status(self) -> dict:
        return self._status()
