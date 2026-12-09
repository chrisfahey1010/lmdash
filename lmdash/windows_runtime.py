"""Windows dashboard and its single Job-owned llama.cpp run."""

import argparse
from contextlib import ExitStack, asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import logging
from pathlib import Path
import secrets
import socket
import sys
from threading import Event, Lock
from time import monotonic
import tomllib
from types import SimpleNamespace
from typing import Protocol

from .adapters import LLAMA_CPP, EngineCatalog, LaunchSpec
from .endpoints import LoopbackEndpoint, owned_starter_ready, read_starter_completion
from .engine import (LlamaCapabilities, parse_capabilities, supports_windows_cpu_starter, supports_windows_vulkan,
                     windows_cpu_argv, windows_cpu_starter_argv, windows_vulkan_argv, windows_workspace_options)
from .library import Library
from .runtime_capabilities import Feature, RuntimeCapabilities
from .settings import CONFIG_VERSION, ReservationBusy, Settings, validate_port
from .windows_process import EngineDependencyError, LaunchCleanupError
from .windows_vulkan import GPU_FAILURE, VulkanDevice, hardware_offload, parse_devices


def _unavailable(detail: str) -> Feature:
    return {'available': False, 'reason': 'windows_boot_only', 'detail': detail}


CAPABILITIES: RuntimeCapabilities = {
    'platform': 'windows',
    'model_launch': {'available': True, 'reason': None, 'detail': None},
    'starter': {'available': True, 'reason': None, 'detail': None},
    'observe': _unavailable('Connecting to other servers is not available in this Windows preview.'),
    'integrations': _unavailable('Integrations are not available in this Windows preview.'),
    'scan': _unavailable('Folder scanning is not available in this Windows preview. Add a GGUF by path.'),
    'telemetry': _unavailable('Hardware monitoring is not available in this Windows preview.'),
    'presets': {'available': True, 'reason': None, 'detail': None},
}


@dataclass(frozen=True)
class _GPUCheck:
    signature: tuple
    capabilities: LlamaCapabilities
    selection_scope: str
    devices: tuple[VulkanDevice, ...]
    selected: VulkanDevice | None


class WindowsSetup:
    id = LLAMA_CPP

    def __init__(self, library: Library, assets, default_port: int, *, probe, hold_model=None,
                 log_event=None, installed=False, runtime_supported=True, gpu=None):
        if hold_model is None:
            from .windows_profile import hold_local_file_identity

            hold_model = hold_local_file_identity
        self.library = library
        self.assets = assets
        self.gpu = gpu
        self.default_port = default_port
        self.probe = probe
        self._hold_model = hold_model
        self._runtime_supported = runtime_supported
        self._log_event = log_event
        self._install_kind = 'bundle' if installed else 'source'
        self._checked: tuple[tuple, LlamaCapabilities] | None = None
        self._verification = Lock()
        self._review_scope = secrets.token_hex(16)
        self._gpu_lock = Lock()
        self._gpu_checked: _GPUCheck | None = None
        self._gpu_failure: tuple[tuple | None, str] | None = None

    @staticmethod
    def _signature(read):
        try:
            return read()
        except (OSError, RuntimeError, ValueError):
            return None

    def _starter_model(self, item: dict) -> bool:
        path = str(self.assets.model_path)
        return item['available'] and item['path'] == path and item['shards'] == [path]

    def _cpu_state(self, signature) -> str:
        if not self._runtime_supported:
            return 'unsupported'
        if signature is None:
            return 'missing'
        checked = self._checked
        return 'verified' if checked is not None and checked[0] == signature else 'unchecked'

    def describe(self) -> dict:
        state = self._cpu_state(self._signature(self.assets.engine_signature))
        checked = self._checked
        return {'available': state == 'verified', 'basic': True, 'default_port': self.default_port,
                'version': checked[1].version if state == 'verified' and checked else None,
                'detail': None if state == 'verified' else 'Set up or verify the pinned Windows CPU engine.'}

    def models(self) -> list[dict]:
        return self.library.models()

    @staticmethod
    def _public_device(check: _GPUCheck, device: VulkanDevice) -> dict:
        key = sha256(repr((check.selection_scope, device)).encode()).hexdigest()
        return {'id': key, 'name': device.name}

    def workspace_status(self, *, cpu_signature=...) -> dict:
        from .windows_starter_assets import ENGINE

        if cpu_signature is ...:
            cpu_signature = self._signature(self.assets.engine_signature)
        result = {'cpu': {'asset': ENGINE.public(), 'state': self._cpu_state(cpu_signature)}}
        if self.gpu is None:
            return result
        signature = self._signature(self.gpu.engine_signature)
        check = self._gpu_checked
        failure = self._gpu_failure
        gpu = {'asset': self.gpu.asset.public(), 'devices': [], 'selected': None}
        if not self._runtime_supported:
            gpu['state'] = 'unsupported'
        elif signature is None:
            gpu['state'] = 'missing'
        elif check is not None and check.signature == signature:
            if check.selected is not None:
                gpu.update(state='verified', selected=self._public_device(check, check.selected))
            elif check.devices:
                gpu['state'] = 'select_device'
            else:
                gpu.update(state='no_device', detail='No usable hardware Vulkan device was found. Check your graphics driver or choose CPU.')
            gpu['devices'] = [self._public_device(check, device) for device in check.devices]
        elif failure is not None and failure[0] == signature:
            gpu.update(state='failed', detail=failure[1])
        else:
            gpu['state'] = 'unchecked'
        return {**result, 'gpu': gpu}

    def gpu_access(self):
        if not self._runtime_supported or self.gpu is None:
            raise RuntimeError('The pinned Vulkan engine is unavailable on this runtime.')
        return self.gpu

    def asset_stores(self) -> tuple:
        return (self.assets,) if self.gpu is None else (self.assets, self.gpu)

    @contextmanager
    def _reserve_gpu(self):
        if not self._gpu_lock.acquire(blocking=False):
            raise ReservationBusy('A Windows Vulkan operation is in progress. Refresh and try again.')
        try:
            yield
        finally:
            self._gpu_lock.release()

    def _gpu_probe(self, flag: str) -> str:
        binary = self.gpu_access().engine_path
        try:
            return self.probe((str(binary), flag), binary.parent, timeout=6)
        except LaunchCleanupError as exc:
            exc.process.close()  # probes are never granted run authority
            raise RuntimeError('The Vulkan compatibility check did not settle. Quit and reopen LMDash.') from exc
        except EngineDependencyError as exc:
            raise RuntimeError(f'Vulkan runtime dependency unavailable. Check your graphics driver. {exc}') from None
        except (OSError, RuntimeError) as exc:
            raise RuntimeError('Could not check the Vulkan graphics driver and device. Check the driver or choose CPU.') from exc

    def verify_gpu(self) -> dict:
        assets = self.gpu_access()
        with self._reserve_gpu():
            self._gpu_checked = self._gpu_failure = None
            with assets.hold_engine() as signature:
                try:
                    checked = parse_capabilities(self._gpu_probe('--version'), self._gpu_probe('--help'))
                    if not supports_windows_vulkan(checked):
                        raise ValueError('The pinned Vulkan engine did not advertise the required offline full-offload flags.')
                    devices = parse_devices(self._gpu_probe('--list-devices'))
                    if assets.engine_signature() != signature:
                        raise ValueError('The Vulkan engine changed during verification.')
                except (RuntimeError, ValueError) as exc:
                    self._gpu_failure = (signature, str(exc))
                else:
                    self._gpu_checked = _GPUCheck(signature, checked, secrets.token_hex(16), devices,
                                                  devices[0] if len(devices) == 1 else None)
        return self.status()

    def select_gpu(self, device_id: str) -> dict:
        assets = self.gpu_access()
        with self._reserve_gpu():
            check = self._gpu_checked
            if check is None or self._signature(assets.engine_signature) != check.signature:
                raise RuntimeError('Verify the current Vulkan engine before choosing a device.')
            selected = next((item for item in check.devices if self._public_device(check, item)['id'] == device_id), None)
            if selected is None:
                raise RuntimeError('The verified Vulkan device list changed. Recheck before choosing a device.')
            self._gpu_checked = _GPUCheck(check.signature, check.capabilities, check.selection_scope, check.devices, selected)
        return self.status()

    def status(self) -> dict:
        from .windows_starter_assets import ENGINE, MODEL

        models = self.library.models()
        available = any(item['available'] for item in models)
        engine = self._signature(self.assets.engine_signature)
        downloaded = self._signature(self.assets.model_signature) is not None
        checked = self._checked
        verified = engine is not None and checked is not None and checked[0] == engine
        model_id = next((item['id'] for item in models if downloaded and self._starter_model(item)), None)
        return {
            'version': 1, 'install_kind': self._install_kind, 'legacy': False,
            'engine': {'state': 'available' if verified else 'not_configured',
                       'reason': 'engine_capabilities_verified' if verified else 'engine_not_configured', 'candidates': [],
                       **({'version': checked[1].version} if verified and checked is not None else {})},
            'model': {'state': 'available' if available else 'not_configured',
                      'reason': 'gguf_available' if available else 'gguf_not_configured'},
            'observation': None,
            'workspace': self.workspace_status(cpu_signature=engine),
            'starter': {'engine': ENGINE.public(), 'model': MODEL.public(), 'engine_downloaded': engine is not None,
                        'model_downloaded': downloaded, 'engine_verified': verified, 'model_id': model_id,
                        'blocked_engine': False, 'launch': {'model_id': model_id, 'engine': LLAMA_CPP,
                            'options': {}, 'starter': True} if verified and model_id is not None else None},
        }

    def spec(self, model: dict, options: dict) -> LaunchSpec:
        """Review reads guarded metadata; explicit Verify or Start executes code."""
        options = windows_workspace_options(options, self.default_port)
        if not model['available'] or model['shards'] != [model['path']]:
            raise ValueError('Choose an available single-file local text GGUF and recheck it if it changed.')
        cpu = self._checked
        gpu = self._gpu_checked if options['gpu_layers'] == 'all' else None
        device = None if gpu is None else gpu.selected
        if options['gpu_layers'] == 'all':
            assets = self.gpu_access()
            if gpu is None or device is None or self._signature(assets.engine_signature) != gpu.signature:
                raise RuntimeError('Set up and verify the pinned Windows Vulkan engine and select a device before launching.')
            signature, checked, selection = gpu.signature, gpu.capabilities, gpu.selection_scope
        else:
            assets = self.assets
            if cpu is None or self._signature(assets.engine_signature) != cpu[0] or not self._runtime_supported:
                raise RuntimeError('Set up or verify the pinned Windows CPU engine before launching.')
            signature, checked = cpu
            selection = None
        binary = assets.engine_path
        with self._hold_model(model['path']) as (path, model_signature):
            if str(path) != model['path']:
                raise RuntimeError('The GGUF path changed. Recheck the model.')
            argv = (windows_cpu_argv(binary, model, options, port=options['port'], checked=checked, diagnostics=True)
                    if device is None
                    else windows_vulkan_argv(binary, model, options, checked=checked, device=device.token))
        source_key = sha256(repr((model['id'], model_signature, signature, device, str(binary))).encode()).hexdigest()
        review_id = sha256(repr((self._review_scope, source_key, selection, argv, str(binary.parent))).encode()).hexdigest()

        def recheck():
            authorization_changed = self._checked is not cpu if gpu is None else self._gpu_checked is not gpu
            if (authorization_changed or self._signature(assets.engine_signature) != signature
                    or not any(item == model for item in self.models())):
                raise RuntimeError('The Windows engine verification or GGUF registration changed. Review the launch again.')

        def before_claim():
            recheck()
            if gpu is not None:
                with self._reserve_gpu():
                    recheck()
                    try:
                        current = parse_devices(self._gpu_probe('--list-devices'))
                    except (RuntimeError, ValueError) as exc:
                        self._gpu_checked = None
                        raise RuntimeError('Could not recheck the Vulkan device. Verify the engine again.') from exc
                    if current != gpu.devices:
                        self._gpu_checked = None
                        raise RuntimeError('The Vulkan devices changed. Verify the engine and review the launch again.')

        @contextmanager
        def hold():
            with assets.hold_engine() as engine_now, self._hold_model(model['path']) as (path_now, model_now):
                if engine_now != signature or model_now != model_signature or path_now != path:
                    raise RuntimeError('The Windows engine or GGUF changed. Review the launch again.')
                yield

        return LaunchSpec(LLAMA_CPP, argv, options['alias'], options['port'], cwd=binary.parent,
                          settings=options, review_id=review_id, hold=hold, before_claim=before_claim, device=device,
                          source_key=source_key)

    def recheck(self) -> dict:
        return self.status()

    def indexed_models_changed(self) -> None:
        # No discovery or cached catalog snapshot to invalidate.
        pass

    @staticmethod
    def integration_port_reserved(_port: int) -> bool:
        return False

    def starter_access(self):
        return self.assets

    def use_starter_engine(self) -> dict:
        if not self._verification.acquire(blocking=False):
            raise ReservationBusy('The starter engine check is already in progress.')
        try:
            self._checked = None
            binary = self.assets.engine_path
            with self.assets.hold_engine() as signature:
                try:
                    version = self.probe((str(binary), '--version'), binary.parent, timeout=6)
                    help_text = self.probe((str(binary), '--help'), binary.parent, timeout=6)
                except LaunchCleanupError as exc:
                    exc.process.close()  # kill-on-close; the probe never gains run authority
                    raise RuntimeError('Could not settle the Windows engine check. Restart the dashboard before retrying.') from exc
                except EngineDependencyError as exc:
                    if self._log_event is not None:
                        self._log_event('engine_dependency_failed')
                    raise RuntimeError(str(exc)) from None
                except (OSError, RuntimeError) as exc:
                    if self._log_event is not None:
                        self._log_event('engine_check_failed')
                    else:
                        logging.getLogger('uvicorn.error').warning('Windows engine compatibility check failed.')
                    raise RuntimeError('The starter engine could not run its Windows compatibility check. See the dashboard log.') from exc
                checked = parse_capabilities(version, help_text)
                if not supports_windows_cpu_starter(checked):
                    raise RuntimeError('The Windows starter engine did not advertise the required offline CPU-only options.')
                if self.assets.engine_signature() != signature:
                    raise RuntimeError('The starter engine changed during verification.')
                self._checked = (signature, checked)
            return self.status()
        finally:
            self._verification.release()

    def add_starter_model(self) -> dict:
        with self.assets.hold_model() as signature:
            model = self.library.add(str(self.assets.model_path))
            if not self._starter_model(model) or self.assets.model_signature() != signature:
                raise RuntimeError('The starter model changed during registration.')
        return self.status()

    def starter_spec(self, model: dict, *, port: int | None, restore: bool) -> LaunchSpec:
        assets = self.assets
        checked = self._checked
        if restore or not self._starter_model(model):
            raise RuntimeError('Windows can only start the pinned model from the CPU starter guide.')
        model_signature = self._signature(assets.model_signature)
        if checked is None or model_signature is None:
            raise RuntimeError('Verify the starter engine and add the starter model before starting.')
        binary, name = assets.engine_path, assets.model_path.stem
        port = self.default_port if port is None else port

        def recheck():
            if (self._checked is checked and self._signature(assets.engine_signature) == checked[0]
                    and self._signature(assets.model_signature) == model_signature
                    and any(item['id'] == model['id'] and self._starter_model(item) for item in self.library.models())):
                return
            raise RuntimeError('The starter registration or files changed. Verify the pinned files again before starting.')

        def before_claim():
            # The controller has rehashed the exact files under guards that
            # stay held until the whole Job is gone. Bind that check to preview.
            recheck()

        recheck()
        return LaunchSpec(LLAMA_CPP, windows_cpu_starter_argv(binary, model, port=port, checked=checked[1]),
                          name, port, cwd=binary.parent, before_claim=before_claim)

    def authorize_starter_test(self, record: dict) -> str:
        # Only the in-memory run, created with the verified recipe and holding
        # the same assets open, can reach this method. No persisted authority.
        if not record['starter'] or record['name'] != self.assets.model_path.stem:
            raise RuntimeError('The current model is not the pinned Windows CPU starter.')
        return record['name']


def _inactive(state='idle', detail=None) -> dict:
    return {'state': state, 'managed': False, 'name': None, 'port': None, 'run_id': None, 'detail': detail}


class _Process(Protocol):
    def alive(self) -> bool: ...
    def owns_listener(self, port: int) -> bool: ...
    def owns_connection(self, peer: socket.socket) -> bool: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class _WorkspaceSnapshot:
    name: str
    port: int
    configuration: dict
    source_key: str
    device: VulkanDevice | None

    @classmethod
    def from_spec(cls, spec: LaunchSpec, configuration: dict):
        if spec.source_key is None or spec.settings is None:
            raise RuntimeError('The Windows workspace spec is missing its validated source and options.')
        confirmed = {'model_id': configuration['model_id'], 'engine': LLAMA_CPP, 'options': dict(spec.settings)}
        if configuration.get('preset_id') is not None:
            confirmed['preset_id'] = configuration['preset_id']
        return cls(spec.model_name, spec.port, confirmed, spec.source_key, spec.device)

    def public(self) -> dict:
        return {'name': self.name, 'port': self.port, 'engine': LLAMA_CPP,
                'mode': 'vulkan' if self.device else 'cpu',
                **({'device': self.device.name} if self.device else {})}


@dataclass
class _OwnedRun:
    run_id: str
    invocation: str
    port: int
    name: str
    process: _Process
    held: ExitStack
    deadline: float
    starter: bool = True
    device: VulkanDevice | None = None
    ready: bool = False
    snapshot: _WorkspaceSnapshot | None = None
    previous: _WorkspaceSnapshot | None = None
    unsettled: str | None = None

    def view(self, state, detail=None) -> dict:
        return {'state': state, 'managed': True, 'name': self.name, 'port': self.port,
                'run_id': self.run_id, 'starter': self.starter,
                **({'starter_invocation': self.invocation} if self.starter else {'mode': 'vulkan' if self.device else 'cpu'}),
                **({'device': self.device.name, 'full_offload': state == 'ready'} if self.device else {}),
                **({'configuration': deepcopy(self.snapshot.configuration)} if self.snapshot else {}),
                'engine': LLAMA_CPP, 'detail': detail}


class WindowsRuns:
    """An in-process reservation and one live Job; no disk record is authority."""

    def __init__(self, assets, *, launch, port_available, gpu=None):
        self.assets = assets
        self.gpu = gpu
        self._launch = launch
        self._port_available = port_available
        self._gate = Lock()
        self._test = Lock()
        self._run: _OwnedRun | None = None
        self._failure: dict | None = None
        self._previous: _WorkspaceSnapshot | None = None
        self._last_logs: list[str] = []
        self._closing = Event()

    def begin_shutdown(self) -> None:
        # Do not wait for a Start hashing assets under the reservation lock.
        self._closing.set()

    def _require_open(self) -> None:
        if self._closing.is_set():
            raise RuntimeError('LMDash is shutting down.')

    @contextmanager
    def _reserve(self):
        if not self._gate.acquire(blocking=False):
            raise ReservationBusy('Another Windows run operation is in progress. Refresh and try again.')
        try:
            self._require_open()
            yield
        finally:
            self._gate.release()

    def setup_operation(self, operation):
        # Setup can update verification/device state but must not race the
        # recheck, Stop and spawn sequence of another Windows request.
        with self._reserve():
            return operation()

    def launch(self, argv, name, port, expected_run_id, *, engine, identity, configuration, cwd, before_claim,
               workspace_spec=None) -> dict:
        starter = bool(configuration.get('starter'))
        spec = workspace_spec or LaunchSpec(engine, argv, name, port, cwd=cwd, before_claim=before_claim)
        snapshot = None if starter else _WorkspaceSnapshot.from_spec(spec, configuration)
        with self._reserve():
            if self._run is None:
                if expected_run_id is not None:
                    raise RuntimeError('The Windows run changed. Refresh before trying again.')
                old = None
            else:
                old = self._run
                if starter or old.starter:
                    raise RuntimeError('Stop the current run before switching between the CPU starter and workspace.')
                if expected_run_id is None or old.run_id != expected_run_id:
                    raise RuntimeError('Confirm Switch with the exact current Windows run.')
                if old.unsettled:
                    raise RuntimeError('The previous Windows Job is not settled. Use exact Stop or Quit LMDash.')
            return self._start(spec, snapshot, old=old, previous=old.snapshot if old else None)

    def _start(self, spec: LaunchSpec, snapshot: _WorkspaceSnapshot | None, *,
               old: _OwnedRun | None = None, previous: _WorkspaceSnapshot | None = None) -> dict:
        argv, cwd, name, port = spec.argv, spec.cwd, spec.model_name, spec.port
        device, before_claim = spec.device, spec.before_claim
        starter = snapshot is None
        assets = self.assets if device is None else self.gpu
        if (spec.engine != LLAMA_CPP or not before_claim or not argv or cwd is None
                or assets is None or cwd != assets.engine_path.parent or argv[0] != str(assets.engine_path)
                or (starter and device is not None)
                or not (starter or spec.hold)):
            raise RuntimeError('Only a reviewed Windows llama.cpp run can start.')
        if not self._port_available(port) and not (old and old.port == port and old.process.owns_listener(port)):
            raise RuntimeError(f'Local port {port} is in use or unavailable. Choose a different port.')
        with ExitStack() as hold:
            if starter:
                hold.enter_context(self.assets.hold_pair())
            else:
                assert spec.hold is not None
                hold.enter_context(spec.hold())
            before_claim()
            self._require_open()
            if old:
                try:
                    self._settle(old)
                except (OSError, RuntimeError) as exc:
                    old.unsettled = 'The current Windows Job did not settle. Use exact Stop or Quit LMDash.'
                    raise RuntimeError(old.unsettled) from exc
            run_id, invocation = secrets.token_hex(16), secrets.token_hex(16)
            self._last_logs = []
            # This check is not a held port reservation. No readiness traffic
            # may be sent until the new Job independently owns its listener.
            try:
                if not self._port_available(port):
                    raise RuntimeError(f'Local port {port} is no longer free. Choose a different port.')
                self._require_open()
                process = self._launch(tuple(argv), cwd)
            except LaunchCleanupError as exc:
                detail = 'Windows startup did not settle. Use exact Stop or Quit LMDash.'
                self._run = _OwnedRun(run_id, invocation, port, name, exc.process, hold.pop_all(), 0, starter, device,
                                      snapshot=snapshot, unsettled=detail if not starter else None)
                self._failure = self._previous = None
                raise RuntimeError(detail) from exc
            except (OSError, RuntimeError) as exc:
                if starter:
                    raise
                detail = str(exc) if isinstance(exc, (RuntimeError, EngineDependencyError)) else 'The Windows engine could not be started.'
                if device:
                    detail = f'{detail} {GPU_FAILURE}'
                return self._record_failure({'state': 'failed', 'managed': False, 'run_id': run_id,
                                             'name': name, 'port': port, 'engine': LLAMA_CPP, 'detail': detail}, previous)
            self._run = run = _OwnedRun(run_id, invocation, port, name, process, hold.pop_all(), monotonic() + 120,
                                        starter, device, snapshot=snapshot, previous=previous)
            self._failure = self._previous = None
        return run.view('loading')

    def restore(self, expected_run_id, build) -> dict:
        with self._reserve():
            previous = self._previous
            if self._run is not None or self._failure is None or self._failure['run_id'] != expected_run_id or previous is None:
                raise RuntimeError('No previous workspace launch can be restored for this run.')
            spec = build(deepcopy(previous.configuration), previous.port)
            if (spec.source_key, spec.model_name, spec.port, spec.engine) != (previous.source_key, previous.name, previous.port, LLAMA_CPP):
                raise RuntimeError('The previous model, Windows engine or Vulkan device changed. Restore cannot substitute another launch.')
            return self._start(spec, previous, previous=previous)

    @staticmethod
    def _peer(run: _OwnedRun, peer: socket.socket) -> None:
        if not run.process.owns_connection(peer) or not run.process.owns_listener(run.port):
            raise RuntimeError('The connection no longer belongs to the Windows run; no request was sent.')

    def _failed(self, run: _OwnedRun, detail: str) -> dict:
        if run.starter:
            return run.view('failed', detail)
        try:
            self._settle(run)
            self._last_logs = getattr(run.process, 'log_lines', lambda: [])()
        except (OSError, RuntimeError):
            run.unsettled = f'{detail} Job cleanup is not confirmed. Use Stop or Quit LMDash.'
            return run.view('failed', run.unsettled)
        return self._record_failure({**run.view('failed', detail), 'managed': False}, run.previous)

    def _record_failure(self, result: dict, previous: _WorkspaceSnapshot | None) -> dict:
        self._failure, self._previous = result, previous
        if previous is not None:
            result['previous'] = previous.public()
        return deepcopy(result)

    def _settle(self, run: _OwnedRun) -> None:
        run.process.stop()
        run.process.close()
        run.held.close()
        self._run = None

    def status(self) -> dict:
        try:
            with self._reserve():
                run = self._run
                if run is None:
                    return deepcopy(self._failure) if self._failure is not None else _inactive()
                if run.unsettled:
                    return run.view('failed', run.unsettled)
                if not run.process.alive():
                    detail = getattr(run.process, 'dependency_failure', lambda: None)()
                    exit_code = getattr(run.process, 'exit_code', lambda: None)()
                    detail = detail or (f'The Windows engine exited (code {exit_code}).' if exit_code is not None
                                        else 'The engine exited before the run could continue.')
                    return self._failed(run, f'{detail} {GPU_FAILURE}' if run.device else detail)
                evidence = ('full' if run.device is None else hardware_offload(
                    getattr(run.process, 'startup_lines', lambda: [])(), run.device))
                if evidence == 'invalid':
                    return self._failed(run, GPU_FAILURE)
                owns_port = run.process.owns_listener(run.port)
                if not run.ready and owns_port and monotonic() < run.deadline and evidence == 'full':
                    try:
                        run.ready = (owned_starter_ready(LoopbackEndpoint(run.port), connected=lambda peer: self._peer(run, peer))
                                     and run.process.owns_listener(run.port))
                    except RuntimeError:
                        # A refused pre-send ownership check is not readiness.
                        pass
                if run.ready and owns_port:
                    return run.view('ready')
                if run.ready or monotonic() >= run.deadline:
                    detail = GPU_FAILURE if run.device else 'The Windows listener could not be verified. Check the model and port.'
                    return self._failed(run, detail)
                return run.view('loading')
        except ReservationBusy:
            return _inactive('unknown', 'Waiting for the current Windows run operation.')

    def logs(self) -> list[str]:
        try:
            with self._reserve():
                if run := self._run:
                    return getattr(run.process, 'log_lines', lambda: [])()
                return ([*self._last_logs, self._failure['detail']] if self._failure is not None else [])
        except ReservationBusy:
            return []

    def _require_run(self, run_id: str) -> _OwnedRun:
        run = self._run
        if run is None or run_id != run.run_id:
            raise RuntimeError('The Windows run changed. Refresh before trying again.')
        return run

    def _require_ready(self, run_id: str, invocation: str) -> _OwnedRun:
        run = self._require_run(run_id)
        if (not run.starter or not run.ready or invocation != run.invocation or not run.process.alive()
                or not run.process.owns_listener(run.port)):
            raise RuntimeError('The starter run or listener is no longer verified. Check runtime before testing.')
        return run

    def test_starter(self, run_id: str, invocation: str, authorize) -> str:
        if not self._test.acquire(blocking=False):
            raise ReservationBusy('A starter test is already in progress.')
        try:
            with self._reserve():
                run = self._require_ready(run_id, invocation)
                alias = authorize(run.view('ready'))

            def connected(peer):
                with self._reserve():
                    self._peer(self._require_ready(run_id, invocation), peer)

            text = read_starter_completion(LoopbackEndpoint(run.port), alias, connected=connected)
            with self._reserve():
                self._require_ready(run_id, invocation)
            return text
        finally:
            self._test.release()

    def stop(self, expected_run_id: str) -> dict:
        with self._reserve():
            run = self._require_run(expected_run_id)
            try:
                self._settle(run)
            except (OSError, RuntimeError) as exc:
                run.unsettled = 'Windows Job cleanup is not confirmed. Retry exact Stop or Quit LMDash.'
                raise RuntimeError(run.unsettled) from exc
            self._failure = self._previous = None
            self._last_logs = []
            return _inactive()

    def require_stopped_for_asset_recovery(self) -> None:
        with self._reserve():
            if self._run is not None:
                raise RuntimeError('Stop the Windows run before recovering starter files.')

    def close(self) -> None:
        self.begin_shutdown()
        with self._gate:
            if (run := self._run) is not None:
                try:
                    run.process.stop()
                finally:
                    # Even a wait failure must close the Job on app shutdown.
                    run.process.close()
                    run.held.close()
                    self._run = None


def main(build_app):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('serve',), nargs='?', default='serve')
    parser.add_argument('--profile', help='Use a separate absolute local NTFS profile directory.')
    parser.add_argument('--port', type=int, default=7878, help='Dashboard port on 127.0.0.1 (default 7878).')
    args = parser.parse_args()
    try:
        _serve(build_app, args.profile, validate_port(args.port, 'Dashboard'))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'LMDash: {exc}\n')


def _settings(profile, port: int) -> Settings:
    paths = profile.paths
    snapshot = profile.read_config()
    if snapshot is None:
        raw = f'version = {CONFIG_VERSION}\n'.encode()
        profile.publish_config(raw)
    else:
        raw = snapshot.raw
    cfg = tomllib.loads(raw.decode('utf-8'))
    version = cfg.get('version')
    if type(version) is not int or version != CONFIG_VERSION:
        raise ValueError('Unsupported Windows profile config version.')
    if cfg.keys() - {'version', 'inference_port'}:
        raise ValueError('The Windows preview config supports only version and inference_port. Use a separate Windows profile.')
    return Settings(config_path=paths.config_path, version=version, root=None,
                    binary=None, data=paths.data, state=paths.state, port=port,
                    inference_port=validate_port(cfg.get('inference_port', 8080), 'Inference'),
                    strata_binary=None, maya_root=None)


def assemble_windows(profile, port: int, *, installed: bool = False):
    from .windows_process import engine_launch_supported, launch, port_available, probe
    from .windows_profile import hold_local_file_identity, open_local_gguf
    from .windows_starter_assets import WindowsStarterAssets
    from .windows_workspace_assets import WindowsVulkanAssets

    settings = _settings(profile, port)
    library = Library(settings.data / 'library.sqlite3', None, basic=True, default_port=settings.inference_port,
                      check_catalog=profile.check_catalog, open_local_file=open_local_gguf)
    assets = WindowsStarterAssets(settings.data)
    gpu = WindowsVulkanAssets(settings.data)
    capabilities = CAPABILITIES
    unsupported_frozen = getattr(sys, 'frozen', False) and (not installed or not engine_launch_supported())
    supported = sys.platform != 'win32' or not (unsupported_frozen or not assets.supported())
    if not supported:
        issue = _unavailable('Managed llama.cpp requires a supported, native Windows x64 dashboard.')
        capabilities = {**CAPABILITIES, 'starter': issue, 'model_launch': issue}
    runs = WindowsRuns(assets, launch=launch, port_available=port_available, gpu=gpu)
    setup = WindowsSetup(library, assets, settings.inference_port, probe=probe, hold_model=hold_local_file_identity,
                         log_event=profile.log_launcher_event if installed else None, installed=installed,
                         runtime_supported=supported, gpu=gpu)
    return settings, SimpleNamespace(
        capabilities=capabilities, root=None, library=library,
        setup=setup, runs=runs, engines=EngineCatalog(setup),
    )


def _serve(build_app, root: str | Path | None, port: int) -> None:
    from starlette.concurrency import run_in_threadpool
    import uvicorn
    from uvicorn.config import LOGGING_CONFIG

    from .windows_profile import open_profile

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if (exclusive := getattr(socket, 'SO_EXCLUSIVEADDRUSE', None)) is not None:
            listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        try:
            listener.bind(('127.0.0.1', port))
        except OSError as exc:
            raise OSError(f'Cannot bind 127.0.0.1:{port}. Quit the other dashboard or choose a different --port.') from exc
        with open_profile(root) as profile:
            settings, backend = assemble_windows(profile, port)
            runs, stores = backend.runs, backend.setup.asset_stores()
            app, _ = build_app(settings, backend=backend)
            original_lifespan = app.router.lifespan_context

            @asynccontextmanager
            async def lifespan(server_app):
                async with original_lifespan(server_app):
                    try:
                        yield
                    finally:
                        # Complete Job shutdown before Uvicorn replays a console
                        # signal; SIGBREAK's restored default can exit the process.
                        await run_in_threadpool(_finish_run, runs, *stores)

            app.router.lifespan_context = lifespan
            log_config = deepcopy(LOGGING_CONFIG)
            log_config['formatters']['profile'] = {'format': '%(asctime)s %(levelname)s %(message)s'}
            log_config['handlers']['profile'] = {
                'class': 'logging.handlers.RotatingFileHandler', 'formatter': 'profile',
                'filename': str(profile.log_dir / 'dashboard.log'), 'encoding': 'utf-8',
                'maxBytes': 256 * 1024, 'backupCount': 1,
            }
            log_config['loggers']['uvicorn']['handlers'].append('profile')
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, loop='asyncio',
                                                  log_config=log_config,
                                                  proxy_headers=False, server_header=False, access_log=False))
            print(f'LMDash Windows preview: http://127.0.0.1:{port}', flush=True)
            try:
                server.run(sockets=[listener])
            finally:
                _finish_run(runs, *stores)


def _finish_run(runs, *stores) -> None:
    runs.begin_shutdown()
    with ExitStack() as cleanup:
        for assets in stores:
            cleanup.callback(assets.close)
            assets.begin_shutdown()
        runs.close()
