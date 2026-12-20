"""Windows dashboard and its single Job-owned inference run."""

import argparse
from contextlib import ExitStack, asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import logging
import os
import re
from pathlib import Path
import secrets
import socket
import sys
from threading import Event, Lock
from time import monotonic
import tomllib
from types import SimpleNamespace
from typing import Protocol

from .adapters import LLAMA_CPP, EngineCatalog, LaunchSpec, PreparedPolicy
from .endpoints import LoopbackEndpoint, owned_starter_ready, read_starter_completion
from .engine import (LlamaCapabilities, parse_capabilities, supports_windows_cpu_starter, supports_windows_vulkan,
                     validate_model_options, windows_cpu_argv, windows_cpu_starter_argv, windows_features, windows_placement,
                     windows_vulkan_argv, windows_workspace_options, with_launch_suggestions)
from .library import Library, _parts
from .runtime_capabilities import Feature, RuntimeCapabilities
from .settings import CONFIG_VERSION, PUBLIC_SERVICES, ReservationBusy, Settings, validate_port
from .windows_process import DFLASH_STARTUP, EngineDependencyError, LaunchCleanupError
from .windows_maya import BLOCKER as MAYA_BLOCKER
from .windows_strata import BLOCKER as STRATA_BLOCKER, WindowsStrata
from .windows_vulkan import GPU_FAILURE, Placement, VulkanDevice, hardware_offload, parse_devices


CAPABILITIES: RuntimeCapabilities = {
    'platform': 'windows',
    'model_launch': {'available': True, 'reason': None, 'detail': None},
    'starter': {'available': True, 'reason': None, 'detail': None},
    'observe': {'available': True, 'reason': None, 'detail': None},
    'integrations': {'available': True, 'reason': None, 'detail': None},
    'scan': {'available': True, 'reason': None, 'detail': None},
    'telemetry': {'available': True, 'reason': None, 'detail': None},
    'presets': {'available': True, 'reason': None, 'detail': None},
}


@dataclass(frozen=True)
class _GPUCheck:
    signature: tuple
    capabilities: LlamaCapabilities
    selection_scope: str
    devices: tuple[VulkanDevice, ...]
    selected: VulkanDevice | None
    revision: str = field(default_factory=lambda: secrets.token_hex(16))


# Unlike the selection token, this comparison key survives a fresh Verify.
# It authorizes nothing and never enters a saved or submitted configuration.
_DEVICE_SCOPE = secrets.token_bytes(32)


def _device_key(device: VulkanDevice) -> str:
    return sha256(_DEVICE_SCOPE + repr(device).encode()).hexdigest()


class WindowsSetup:
    id = LLAMA_CPP

    def __init__(self, library: Library, assets, default_port: int, *, probe, hold_model=None,
                 log_event=None, installed=False, runtime_supported=True, gpu=None, config=None):
        if hold_model is None:
            from .windows_profile import hold_local_file_identity

            hold_model = hold_local_file_identity
        # No qualified native distribution yet. Never discover one from PATH,
        # a saved Linux path or a request. Production assembly leaves this empty.
        self.strata: WindowsStrata | None = None
        self.config = config
        self.connections = None
        self.library = library
        self.assets = assets
        self.gpu = gpu
        self.default_port = default_port
        self.probe = probe
        self._hold_model = hold_model
        self._runtime_supported = runtime_supported
        self._log_event = log_event
        self._install_kind = 'bundle' if installed else 'source'
        self._checked: tuple[tuple, LlamaCapabilities, str] | None = None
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
        models = self.library.models()
        gpu = self._gpu_checked
        if (self._runtime_supported and gpu and gpu.selected and self.gpu is not None
                and any(m.get('drafters') for m in models)
                and gpu.signature == self._signature(self.gpu.engine_signature)):
            caps = dict(gpu.capabilities.describe(), basic=True)
            return list(with_launch_suggestions(models, caps, windows=True))
        return models

    @staticmethod
    def _public_device(check: _GPUCheck, device: VulkanDevice) -> dict:
        key = sha256(repr((check.selection_scope, device)).encode()).hexdigest()
        return {'id': key, 'key': _device_key(device), 'name': device.name, 'total_mib': device.total_mib}

    def workspace_status(self, *, cpu_signature=...) -> dict:
        from .windows_starter_assets import ENGINE

        if cpu_signature is ...:
            cpu_signature = self._signature(self.assets.engine_signature)
        result = {'cpu': {'asset': ENGINE.public(), 'state': self._cpu_state(cpu_signature)}}
        cpu = self._checked
        if cpu and result['cpu']['state'] == 'verified' and cpu[0] == cpu_signature:
            result['cpu'].update(features=windows_features(cpu[1]), revision=cpu[2])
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
            gpu.update(features=windows_features(check.capabilities), revision=check.revision)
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
        workspace = self.workspace_status(cpu_signature=engine)
        model_id = next((item['id'] for item in models if downloaded and self._starter_model(item)), None)
        return {
            'version': 1, 'install_kind': self._install_kind, 'legacy': False,
            'engine': {'state': 'available' if verified else 'not_configured',
                       'reason': 'engine_capabilities_verified' if verified else 'engine_not_configured', 'candidates': [],
                       **({'version': checked[1].version} if verified and checked is not None else {})},
            'model': {'state': 'available' if available else 'not_configured',
                      'reason': 'gguf_available' if available else 'gguf_not_configured'},
            'observation': self.observation(), 'diagnostics': self._diagnostics(workspace, models),
            'workspace': workspace,
            'starter': {'engine': ENGINE.public(), 'model': MODEL.public(), 'engine_downloaded': engine is not None,
                        'model_downloaded': downloaded, 'engine_verified': verified, 'model_id': model_id,
                        'blocked_engine': False, 'launch': {'model_id': model_id, 'engine': LLAMA_CPP,
                            'options': {}, 'starter': True} if verified and model_id is not None else None},
        }

    @contextmanager
    def _hold_sources(self, model: dict, options: dict):
        # Never send an arbitrary client path to the file guard. Check catalog
        # membership first, and keep every file held through Job settlement.
        validate_model_options(model, options)
        paths = list(model['shards'])
        if set(model['file_signatures']) != set(paths):
            raise ValueError('The inspected file set changed. Recheck the GGUF.')
        if projector := options['projector']:
            if Path(projector).parent != Path(model['path']).parent:
                raise ValueError('Refresh projectors and select a sibling of the model.')
            paths.append(projector)
        if drafter := options.get('dflash'):
            paths.append(drafter)
        with ExitStack() as stack:
            identities = []
            for path in paths:
                actual, signature = stack.enter_context(self._hold_model(path))
                if str(actual) != path:
                    raise RuntimeError('A GGUF path changed. Recheck the model and refresh projectors.')
                identities.append((path, signature))
            yield tuple(identities)

    def spec(self, model: dict, options: dict, *, restore: bool = False) -> LaunchSpec:
        """Review reads guarded metadata; explicit Verify or Start executes code."""
        options = windows_workspace_options(options, self.default_port, model=model)
        parts = _parts(Path(model['path']))[1]
        if (not model['available'] or str(parts[0]) != model['path']
                or model['shards'] != list(map(str, parts))):
            raise ValueError('Choose a complete local GGUF and recheck all its parts.')
        cpu = self._checked
        placement = windows_placement(options['gpu_layers'])
        gpu = self._gpu_checked if placement != 'cpu' else None
        device = None if gpu is None else gpu.selected
        if placement != 'cpu':
            assets = self.gpu_access()
            if gpu is None or device is None or self._signature(assets.engine_signature) != gpu.signature:
                raise RuntimeError('Set up and verify the pinned Windows Vulkan engine and select a device before launching.')
            signature, checked, selection = gpu.signature, gpu.capabilities, gpu.revision
        else:
            assets = self.assets
            if cpu is None or self._signature(assets.engine_signature) != cpu[0] or not self._runtime_supported:
                raise RuntimeError('Set up or verify the pinned Windows CPU engine before launching.')
            signature, checked, selection = cpu
        binary = assets.engine_path
        with self._hold_sources(model, options) as sources:
            argv = (windows_cpu_argv(binary, model, options, port=options['port'], checked=checked, diagnostics=True)
                    if device is None
                    else windows_vulkan_argv(binary, model, options, checked=checked, device=device.token))
        source_key = sha256(repr((model['id'], sources, signature, device, str(binary))).encode()).hexdigest()
        # Bind inactive settings too (e.g. draft_max when MTP is off).
        settings = tuple(sorted(options.items()))
        review = (self._review_scope, source_key, selection, settings, argv, str(binary.parent))
        review_id = sha256(repr(review).encode()).hexdigest()

        def recheck():
            authorization_changed = self._checked is not cpu if gpu is None else self._gpu_checked is not gpu
            if (authorization_changed or self._signature(assets.engine_signature) != signature
                    or not (model in self.models() or restore and self.library.removed_model(model['id']) == model)):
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
            with assets.hold_engine() as engine_now, self._hold_sources(model, options) as current:
                if engine_now != signature or current != sources:
                    raise RuntimeError('The Windows engine or GGUF changed. Review the launch again.')
                yield

        return LaunchSpec(LLAMA_CPP, argv, options['alias'], options['port'], cwd=binary.parent,
                          settings=options, review_id=review_id, hold=hold, before_claim=before_claim, device=device,
                          source_key=source_key)

    def find_llama(self, path: str | None) -> dict:
        from . import windows_profile as ntfs
        from .llama_discovery import clean_path, windows_hints
        from .windows_starter_assets import ENGINE_BIN

        hints = windows_hints(ntfs.hold_local_directory)
        if path is not None:
            value = clean_path(path)
            # Validate the literal input before pathlib can collapse aliases.
            if value.lower().replace('\\', '/').endswith('/' + ENGINE_BIN):
                value = value[:-len(ENGINE_BIN) - 1]
            with ntfs.hold_local_directory(value) as folder:
                hints = (folder, folder / 'bin', folder / 'build/bin/Release', folder / 'build/bin')
        rows = {}
        for folder in hints:
            if folder in rows:
                continue
            try:
                with ntfs.hold_local_file(folder / ENGINE_BIN) as binary:
                    row = {'path': str(binary), 'directory': str(folder), 'backends': ['cpu']}
                    # Hints only. Review and import independently check every required digest.
                    if not self.assets.matches_local_server(binary):
                        row['issue'] = 'Different llama.cpp build. Use Connect a running server instead.'
                    elif self.gpu is not None:
                        try:
                            with ntfs.hold_local_file(folder / 'ggml-vulkan.dll') as dll:
                                if dll.is_file():
                                    row['backends'].append('vulkan')
                        except (OSError, ValueError):
                            pass
                    rows[folder] = row
            except (OSError, ValueError):
                continue
            if len(rows) >= 24:
                break
        return {'configured': None, 'candidates': list(rows.values())}

    def local_engine(self, backend, path, review_id):
        assets = self.gpu_access() if backend == 'vulkan' else self.starter_access()
        return assets.local_engine(path, review_id)

    def prepared_engines(self):
        return (self.strata,) if self.strata is not None else ()

    def verify_strata(self):
        if self.strata is None:
            raise RuntimeError(STRATA_BLOCKER)
        self.strata.verify()
        return self.status()

    def doctor(self):
        return self._diagnostics(self.workspace_status(), self.library.models())

    def _diagnostics(self, workspace, models):
        cpu = workspace['cpu']['state']
        gpu = workspace.get('gpu', {}).get('state', 'unsupported')
        count = sum(m['available'] for m in models)
        root = self.library.root
        settings = self.config.settings if self.config else None
        connections = {service: settings.integration_port(service) for service in PUBLIC_SERVICES
                       if settings and settings.integration_port(service)}
        if settings and settings.observe_llm_port:
            connections['llm'] = settings.observe_llm_port
        if not self._runtime_supported:
            hint = 'Use a native Windows x64 dashboard for managed launches. Existing servers can still be checked.'
        elif not count:
            hint = 'Choose Scan folder or Add GGUF.' if root else 'Choose Add GGUF or Set model folder in the Model library.'
        elif gpu in ('no_device', 'failed'):
            hint = 'Check the Vulkan driver and Verify again, or choose CPU explicitly.'
        elif gpu == 'select_device':
            hint = 'Select the Vulkan device for this session in the Launch workspace.'
        elif 'verified' in (cpu, gpu):
            hint = 'Review the exact launch arguments in the Launch workspace.'
        elif 'unchecked' in (cpu, gpu):
            hint = 'Verify the selected engine in the Launch workspace for this session.'
        else:
            hint = 'Download or import the matching b13504 engine and Verify it in the Launch workspace.'
        blocked = {'maya': MAYA_BLOCKER}
        if self.strata is None:
            blocked['strata'] = STRATA_BLOCKER
        return {'cpu': cpu, 'vulkan': gpu, 'dashboard_port': settings.port if settings else None,
                'inference_port': self.default_port, 'folder_configured': root is not None,
                'model_root': str(root) if root else None, 'connections': connections,
                'blocked_engines': blocked,
                'available_models': count, 'next': hint}

    def scan(self):
        self.config.require_current()
        return self.library.scan()

    def folder(self, path, review_id):
        from .windows_profile import hold_local_directory

        self.config.require_current()
        try:
            with hold_local_directory(path) as root:
                with os.scandir(root):  # listing permission only
                    pass
                info = root.stat()
                key = (str(self.config.settings.config_path), self.config.snapshot, str(root), info.st_dev, info.st_ino)
                review = sha256(repr(key).encode()).hexdigest()
                if review_id is not None:
                    if review_id != review:
                        raise RuntimeError('Folder or settings changed. Review the folder again.')
                    self.library.root = self.config.update(model_root=str(root)).root
                return {'root': str(root), 'review_id': review}
        except OSError as exc:
            raise ValueError('Choose an accessible local NTFS folder using its exact path.') from exc

    def recheck(self) -> dict:
        return self.status()

    def indexed_models_changed(self) -> None:
        # No discovery or cached catalog snapshot to invalidate.
        pass

    def integration_port_reserved(self, port: int) -> bool:
        if self.config is None:
            return False
        self.config.require_current()
        settings = self.config.settings
        return port in (settings.observe_llm_port, *settings.integration_ports())

    def observation(self):
        return self.connections.observation() if self.connections else None

    def service_control(self, service, action, token):
        runs = self.connections.runs if self.connections else None
        if service != 'comfyui' or not runs or not runs.comfy:
            return None
        return runs.setup_operation(lambda: runs.comfy.control(self.config, action, token, runs._require_open))

    def integration(self, service, port, *, save):
        return self.connections.check(service, port, save)

    def test_connection(self, port):
        return self.connections.check('llm', port, False)

    def connect(self, port):
        return self.connections.check('llm', port, True)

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
                self._checked = (signature, checked, secrets.token_hex(16))
            return self.status()
        finally:
            self._verification.release()

    def add_starter_model(self) -> dict:
        with self.assets.hold_model() as signature:
            model = self.library.add(str(self.assets.model_path), starter=True)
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
    placement: Placement | None = None

    @classmethod
    def from_spec(cls, spec: LaunchSpec, configuration: dict):
        if spec.source_key is None or spec.settings is None:
            raise RuntimeError('The Windows workspace spec is missing its validated source and options.')
        # Native effective settings aren't overrides. Preserve inheritance and
        # the reviewed revision; the resolved port lives on the snapshot.
        options = spec.settings if spec.engine == LLAMA_CPP else configuration['options']
        confirmed = {'model_id': configuration['model_id'], 'engine': spec.engine, 'options': deepcopy(options)}
        if 'preset_id' in configuration:
            confirmed['preset_id'] = configuration['preset_id']
        return cls(spec.model_name, spec.port, confirmed, spec.source_key, spec.device)

    def public(self) -> dict:
        engine = self.configuration['engine']
        return {'name': self.name, 'port': self.port, 'engine': engine,
                **({'mode': 'vulkan' if self.device else 'cpu'} if engine == LLAMA_CPP else {}),
                **({'device': self.device.name, 'device_key': _device_key(self.device), 'gpu_layers': self.configuration['options']['gpu_layers']} if self.device else {}),
                **self.counts()}

    def counts(self):
        p = self.placement
        return {'placed_layers': p.placed, 'total_layers': p.total, 'full_offload': p.placed == p.total} if p else {}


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
    actual_context: int | None = None
    prepared: LaunchSpec | None = None

    def view(self, state, detail=None) -> dict:
        return {'state': state, 'managed': True, 'name': self.name, 'port': self.port,
                'run_id': self.run_id, 'starter': self.starter,
                **({'starter_invocation': self.invocation} if self.starter else {} if self.prepared else {'mode': 'vulkan' if self.device else 'cpu'}),
                **({'device': self.device.name, 'device_key': _device_key(self.device), 'full_offload': False} if self.device else {}),
                **(self.snapshot.counts() if self.snapshot else {}),
                **({'actual_context': self.actual_context} if self.actual_context else {}),
                **({'configuration': deepcopy(self.snapshot.configuration)} if self.snapshot else {}),
                'engine': self.prepared.engine if self.prepared else LLAMA_CPP, 'detail': detail}


class WindowsRuns:
    """An in-process reservation and one live Job; no disk record is authority."""

    def __init__(self, assets, *, launch, port_available, gpu=None, prepared: tuple[PreparedPolicy, ...] = ()):
        self.prepared = prepared
        self.assets = assets
        self.gpu = gpu
        self._launch = launch
        self._port_available = port_available
        self._gate = Lock()
        self._test = Lock()
        self.port_reserved = lambda port: False
        self.comfy = None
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

    def claims(self, port):
        return self._run is not None and self._run.port == port

    def owns_pid(self, pid):
        return any(owner and getattr(owner.process, 'pid', None) == pid for owner in (self._run, self.comfy))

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
        policy = spec.policy
        if not before_claim or not argv or cwd is None or not (starter or spec.hold):
            raise RuntimeError('The Windows launch is missing a reviewed execution policy.')
        if spec.engine == LLAMA_CPP:
            if (policy is not None or assets is None or cwd != assets.engine_path.parent
                    or argv[0] != str(assets.engine_path) or (starter and device is not None)):
                raise RuntimeError('Only a reviewed Windows llama.cpp run can start.')
        elif (starter or device is not None or not spec.review_id or policy is None
              or policy.id != spec.engine or not any(policy is p for p in self.prepared)):
            raise RuntimeError('No trusted Windows launch policy for this prepared engine.')
        prepared = spec if policy else None

        def check_port():
            if self.port_reserved(port):
                raise RuntimeError('Port is reserved for an existing connection.')
            if not self._port_available(port) and not (old and old.port == port and old.process.owns_listener(port)):
                raise RuntimeError(f'Local port {port} is in use or unavailable. Choose a different port.')

        check_port()
        with ExitStack() as hold:
            if starter:
                hold.enter_context(self.assets.hold_pair())
            else:
                assert spec.hold is not None
                hold.enter_context(spec.hold())
            before_claim()
            self._require_open()
            if old:
                check_port()  # Hashing the files and rechecking Vulkan can take seconds.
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
                process = policy.launch(spec) if policy else self._launch(tuple(argv), cwd)
            except LaunchCleanupError as exc:
                detail = 'Windows startup did not settle. Use exact Stop or Quit LMDash.'
                self._run = _OwnedRun(run_id, invocation, port, name, exc.process, hold.pop_all(), 0, starter, device,
                                      snapshot=snapshot, prepared=prepared, unsettled=detail if not starter else None)
                self._failure = self._previous = None
                raise RuntimeError(detail) from exc
            except (OSError, RuntimeError) as exc:
                if starter:
                    raise
                detail = str(exc) if isinstance(exc, (RuntimeError, EngineDependencyError)) else 'The Windows engine could not be started.'
                if device:
                    detail = f'{detail} {GPU_FAILURE}'
                return self._record_failure({'state': 'failed', 'managed': False, 'run_id': run_id,
                                             'name': name, 'port': port, 'engine': spec.engine, 'detail': detail}, previous)
            self._run = run = _OwnedRun(run_id, invocation, port, name, process, hold.pop_all(), monotonic() + 120,
                                        starter, device, snapshot=snapshot, previous=previous, prepared=prepared)
            self._failure = self._previous = None
        return run.view('loading')

    def restore(self, expected_run_id, build) -> dict:
        with self._reserve():
            previous = self._previous
            if self._run is not None or self._failure is None or self._failure['run_id'] != expected_run_id or previous is None:
                raise RuntimeError('No previous workspace launch can be restored for this run.')
            spec = build(deepcopy(previous.configuration), previous.port)
            if (spec.source_key, spec.model_name, spec.port, spec.engine) != (previous.source_key, previous.name, previous.port, previous.configuration['engine']):
                raise RuntimeError('The previous model, Windows engine or Vulkan device changed. Restore cannot substitute another launch.')
            return self._start(spec, replace(previous, placement=None), previous=previous)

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
                startup = getattr(run.process, 'startup_lines', lambda: [])()
                options = run.snapshot.configuration['options'] if run.snapshot and not run.prepared else {}
                mtp, dflash = options.get('mtp'), options.get('dflash')
                if dflash and ('DFlash startup error' in startup or 'MTP startup error' in startup):
                    return self._failed(run, 'The engine rejected DFlash. Check the target and drafter or turn DFlash off.')
                if (mtp or dflash or run.device) and 'Incomplete startup evidence' in startup:
                    return self._failed(run, 'Incomplete startup evidence. Recheck the Windows engine and retry.')
                if mtp and 'MTP startup error' in startup:
                    return self._failed(run, 'The engine rejected MTP. Turn MTP off or verify a compatible build and GGUF.')
                if not run.process.alive():
                    detail = getattr(run.process, 'dependency_failure', lambda: None)()
                    exit_code = getattr(run.process, 'exit_code', lambda: None)()
                    detail = detail or (f'The Windows engine exited (code {exit_code}).' if exit_code is not None
                                        else 'The engine exited before the run could continue.')
                    return self._failed(run, f'{detail} {GPU_FAILURE}' if run.device else detail)
                placement = None
                if run.device and run.snapshot:
                    requested = options['gpu_layers']
                    placement = hardware_offload(startup, run.device, requested, dflash=bool(dflash))
                    if placement.state == 'invalid':
                        detail = (f'Requested {requested} layers; reported {placement.placed}/{placement.total}. '
                                  if placement.placed is not None else '')
                        if dflash:
                            detail += 'The target and all DFlash drafter layers must use the selected device. '
                        return self._failed(run, detail + GPU_FAILURE)
                owns_port = run.process.owns_listener(run.port)
                proven = not run.device or placement is not None and placement.state == 'verified'
                if (mtp or dflash) and 'Model loaded' not in startup:
                    if monotonic() >= run.deadline:
                        mode = 'DFlash' if dflash else 'MTP'
                        return self._failed(run, f'Missing {mode} startup evidence. Recheck the Windows engine and retry.')
                    return run.view('loading')
                if dflash and tuple(line for line in startup if line in DFLASH_STARTUP) != DFLASH_STARTUP:
                    return self._failed(run, 'DFlash initialization could not be verified. Check the target and drafter.')
                if not run.ready and owns_port and monotonic() < run.deadline and proven:
                    try:
                        def connected(peer):
                            self._peer(run, peer)
                        if run.prepared:
                            assert run.prepared.policy is not None
                            ready = run.prepared.policy.ready(run.prepared, connected)
                        else:
                            ready = owned_starter_ready(LoopbackEndpoint(run.port), connected=connected)
                        run.ready = ready and run.process.owns_listener(run.port)
                    except RuntimeError:
                        # A refused pre-send ownership check is not readiness.
                        pass
                if run.ready and owns_port and proven:
                    contexts = {int(line.split(': ')[1]) for line in startup if line.startswith('Slot context: ')}
                    run.actual_context = contexts.pop() if len(contexts) == 1 else None
                    if placement and run.snapshot and run.snapshot.placement is None:
                        run.snapshot = replace(run.snapshot, placement=placement)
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
        with self._gate, ExitStack() as cleanup:
            if self.comfy:
                cleanup.callback(self.comfy.stop, closing=True)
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
    parser.add_argument('command', choices=('serve', 'doctor', 'setup'), nargs='?', default='serve')
    parser.add_argument('--profile', help='Use a separate absolute local NTFS profile directory.')
    parser.add_argument('--port', type=int, default=7878, help='Dashboard port on 127.0.0.1 (default 7878).')
    parser.add_argument('--model-root')
    parser.add_argument('--engine-folder')
    parser.add_argument('--comfyui-root')
    parser.add_argument('--service-port', type=int)
    parser.add_argument('--backend', choices=('cpu', 'vulkan'), default='cpu')
    parser.add_argument('--apply', metavar='REVIEW_ID')
    args = parser.parse_args()
    if args.command == 'setup':
        if sum(map(bool, (args.model_root, args.engine_folder, args.comfyui_root))) != 1:
            parser.error('Choose one model folder, engine folder or portable ComfyUI installation.')
        if bool(args.comfyui_root) != (args.service_port is not None):
            parser.error('--comfyui-root requires --service-port.')
    elif args.model_root or args.engine_folder or args.apply or args.comfyui_root or args.service_port is not None:
        parser.error('Use setup to review or apply a change.')
    try:
        port = validate_port(args.port, 'Dashboard')
        if args.command == 'serve':
            return _serve(build_app, args.profile, port)
        from .windows_profile import open_profile
        with open_profile(args.profile) as profile:
            _, backend = assemble_windows(profile, port)
            try:
                if args.command == 'doctor':
                    result = backend.setup.doctor()
                elif args.comfyui_root:
                    result = backend.setup.config.comfyui(args.comfyui_root, args.service_port, args.apply)
                elif args.model_root:
                    result = backend.setup.folder(args.model_root, args.apply)
                else:
                    result = backend.setup.local_engine(args.backend, args.engine_folder, args.apply)
                print(json.dumps(result))
            finally:
                _finish_run(backend.runs, *backend.setup.asset_stores())
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'LMDash: {exc}\n')


_LOCAL_COMFY = ('comfyui_portable', 'comfyui_digest')


class WindowsConfig:
    """One active profile. Writers serialize with launches via setup_operation."""

    def __init__(self, profile, port: int):
        self.profile = profile
        self.port = port
        if profile.read_config() is None:
            profile.publish_config(f'version = {CONFIG_VERSION}\n'.encode())
        self.snapshot = profile.read_config()
        if self.snapshot is None:
            raise RuntimeError('Could not read back the Windows profile.')
        self.settings = self.parse(self.snapshot.raw)

    def parse(self, raw: bytes) -> Settings:
        from .windows_profile import validate_profile_path

        paths = self.profile.paths
        cfg = tomllib.loads(raw.decode('utf-8'))
        version = cfg.get('version')
        if type(version) is not int or version != CONFIG_VERSION:
            raise ValueError('Unsupported Windows profile config version.')
        if cfg.keys() - {*_LOCAL_COMFY, 'version', 'inference_port', 'model_root', 'observe_llm_port', *(f'{s}_port' for s in PUBLIC_SERVICES)}:
            raise ValueError('Unsupported Windows setting. Use a separate Windows profile.')
        root = cfg.get('model_root')
        if root is not None:
            if not isinstance(root, str):
                raise ValueError('Expected a local model folder path.')
            validate_profile_path(root)
        observe = validate_port(cfg['observe_llm_port']) if 'observe_llm_port' in cfg else None
        if observe == self.port:
            raise ValueError('Observation port conflicts with the dashboard.')
        ports = {f'{s}_port': validate_port(cfg[f'{s}_port'], s) for s in PUBLIC_SERVICES if f'{s}_port' in cfg}
        if (len(set(ports.values())) != len(ports) or
                set(ports.values()).intersection((observe, self.port, cfg.get('inference_port', 8080)))):
            raise ValueError('Choose separate ports for integrations, dashboard and model servers.')
        if cfg.keys() & set(_LOCAL_COMFY):
            if (not isinstance(cfg.get('comfyui_portable'), str) or 'comfyui_port' not in ports
                    or not isinstance(cfg.get('comfyui_digest'), str)
                    or not re.fullmatch('[a-f0-9]{64}', cfg['comfyui_digest'])):
                raise ValueError('Incomplete portable ComfyUI definition. Review it with local setup.')
            validate_profile_path(cfg['comfyui_portable'])
        return Settings(**ports, observe_llm_port=observe, config_path=paths.config_path, version=version, root=Path(root) if root else None,
                        binary=None, data=paths.data, state=paths.state, port=self.port,
                        inference_port=validate_port(cfg.get('inference_port', 8080), 'Inference'),
                        strata_binary=None, maya_root=None)

    def managed_service(self):
        from .windows_services import PortableComfy

        cfg = tomllib.loads(self.snapshot.raw.decode('utf-8'))
        if 'comfyui_portable' in cfg:
            return PortableComfy(cfg['comfyui_portable'], cfg['comfyui_port'], cfg['comfyui_digest'])
        return None

    def comfyui(self, root, port, review_id):
        from .windows_services import PortableComfy

        self.require_current()
        if self.settings.comfyui_port and not self.managed_service():
            raise ValueError('Disconnect observed ComfyUI first. It cannot be adopted.')
        if port in self.settings.integration_conflicts('comfyui'):
            raise ValueError('Choose an unreserved ComfyUI port.')
        service = PortableComfy(root, port, None)
        review = service.review(self.snapshot)
        if review_id is not None:
            if review_id != review['review_id']:
                raise RuntimeError('Portable installation changed. Review again.')
            self.update(comfyui_portable=root, comfyui_digest=review['digest'], comfyui_port=port)
        return review

    def require_current(self):
        if self.profile.read_config() != self.snapshot:
            raise RuntimeError('Windows configuration changed. Restart LMDash before continuing.')

    def update(self, **changes):
        from .settings import merge_scalars

        self.require_current()
        raw = merge_scalars(self.settings, self.snapshot.raw, changes, local_keys=_LOCAL_COMFY)
        settings = self.parse(raw)
        if raw != self.snapshot.raw:
            self.profile.publish_config(raw, expected=self.snapshot)
            saved = self.profile.read_config()
            if saved is None or saved.raw != raw:
                raise RuntimeError('Windows settings readback failed. Restart and recheck the profile.')
            self.snapshot, self.settings = saved, settings
        return self.settings


def assemble_windows(profile, port: int, *, installed: bool = False):
    from .windows_process import engine_launch_supported, launch, port_available, probe
    from .windows_profile import hold_local_file_identity, open_local_gguf
    from .windows_starter_assets import WindowsStarterAssets
    from .windows_workspace_assets import WindowsVulkanAssets
    from .windows_telemetry import gpu_info, ram_info
    from .windows_observation import Connections

    config = WindowsConfig(profile, port)
    settings = config.settings
    library = Library(settings.data / 'library.sqlite3', settings.root, basic=True, default_port=settings.inference_port,
                      check_catalog=profile.check_catalog, open_local_file=open_local_gguf)
    assets = WindowsStarterAssets(settings.data)
    gpu = WindowsVulkanAssets(settings.data)
    capabilities = CAPABILITIES
    unsupported_frozen = getattr(sys, 'frozen', False) and (not installed or not engine_launch_supported())
    supported = sys.platform != 'win32' or not (unsupported_frozen or not assets.supported())
    if not supported:
        issue: Feature = {'available': False, 'reason': 'native_runtime_required',
                          'detail': 'Managed llama.cpp requires a supported, native Windows x64 dashboard.'}
        capabilities = {**CAPABILITIES, 'starter': issue, 'model_launch': issue}
    setup = WindowsSetup(library, assets, settings.inference_port, probe=probe, hold_model=hold_local_file_identity,
                         log_event=profile.log_launcher_event if installed else None, installed=installed,
                         runtime_supported=supported, gpu=gpu, config=config)
    prepared = setup.prepared_engines()
    runs = WindowsRuns(assets, launch=launch, port_available=port_available, gpu=gpu, prepared=prepared)
    runs.comfy = config.managed_service() if supported else None
    setup.connections = Connections(config, runs)
    runs.port_reserved = setup.integration_port_reserved
    return settings, SimpleNamespace(
        services=setup.connections.services, capabilities=capabilities, root=settings.root, library=library, ram=ram_info, gpu=gpu_info,
        setup=setup, runs=runs, engines=EngineCatalog(setup, *prepared),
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
