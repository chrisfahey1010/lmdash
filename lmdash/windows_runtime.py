"""Windows dashboard and its single pinned, Job-owned CPU starter."""

import argparse
from contextlib import ExitStack, asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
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

from .adapters import LLAMA_CPP, EngineCatalog, LaunchSpec, LlamaCpp
from .endpoints import LoopbackEndpoint, owned_starter_ready, read_starter_completion
from .engine import LlamaCapabilities, parse_capabilities, supports_windows_cpu_starter, windows_cpu_starter_argv
from .library import Library
from .runtime_capabilities import Feature, RuntimeCapabilities
from .settings import CONFIG_VERSION, ReservationBusy, Settings, validate_port
from .windows_process import EngineDependencyError, LaunchCleanupError


def _unavailable(detail: str) -> Feature:
    return {'available': False, 'reason': 'windows_boot_only', 'detail': detail}


CAPABILITIES: RuntimeCapabilities = {
    'platform': 'windows',
    'model_launch': _unavailable('Windows can start the pinned CPU starter from Get started. Workspace launch is not available yet.'),
    'starter': {'available': True, 'reason': None, 'detail': None},
    'observe': _unavailable('Connecting to other servers is not available in this Windows preview.'),
    'integrations': _unavailable('Integrations are not available in this Windows preview.'),
    'scan': _unavailable('Folder scanning is not available in this Windows preview. Add a GGUF by path.'),
    'telemetry': _unavailable('Hardware monitoring is not available in this Windows preview.'),
    'presets': {'available': True, 'reason': None, 'detail': None},
}


class WindowsSetup:
    def __init__(self, library: Library, assets, default_port: int, *, probe, log_event=None, installed=False):
        self.library = library
        self.assets = assets
        self.default_port = default_port
        self.probe = probe
        self._log_event = log_event
        self._install_kind = 'bundle' if installed else 'source'
        self._checked: tuple[tuple, LlamaCapabilities] | None = None
        self._verification = Lock()

    @staticmethod
    def _signature(read):
        try:
            return read()
        except (OSError, RuntimeError, ValueError):
            return None

    def _starter_model(self, item: dict) -> bool:
        path = str(self.assets.model_path)
        return item['available'] and item['path'] == path and item['shards'] == [path]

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
            'starter': {'engine': ENGINE.public(), 'model': MODEL.public(), 'engine_downloaded': engine is not None,
                        'model_downloaded': downloaded, 'engine_verified': verified, 'model_id': model_id,
                        'blocked_engine': False, 'launch': {'model_id': model_id, 'engine': LLAMA_CPP,
                            'options': {}, 'starter': True} if verified and model_id is not None else None},
        }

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


@dataclass
class _OwnedRun:
    run_id: str
    invocation: str
    port: int
    name: str
    process: _Process
    held: ExitStack
    deadline: float
    ready: bool = False

    def view(self, state, detail=None) -> dict:
        return {'state': state, 'managed': True, 'name': self.name, 'port': self.port,
                'run_id': self.run_id, 'starter_invocation': self.invocation, 'starter': True,
                'engine': LLAMA_CPP, 'detail': detail}


class WindowsRuns:
    """An in-process reservation and one live Job; no disk record is authority."""

    def __init__(self, assets, *, launch, port_available):
        self.assets = assets
        self._launch = launch
        self._port_available = port_available
        self._gate = Lock()
        self._test = Lock()
        self._run: _OwnedRun | None = None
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
            raise ReservationBusy('Another starter operation is in progress. Refresh and try again.')
        try:
            self._require_open()
            yield
        finally:
            self._gate.release()

    def launch(self, argv, name, port, expected_run_id, *, engine, identity, configuration, cwd, before_claim) -> dict:
        if (expected_run_id is not None or not configuration.get('starter') or engine != LLAMA_CPP
                or not before_claim or cwd != self.assets.engine_path.parent or argv[0] != str(self.assets.engine_path)):
            raise RuntimeError('Windows can only start the pinned CPU starter. Stop the current run first.')
        with self._reserve():
            if self._run is not None:
                raise RuntimeError('Stop the current Windows CPU starter before starting again.')
            if not self._port_available(port):
                raise RuntimeError(f'Local port {port} is in use or unavailable. Choose a different starter port.')
            with ExitStack() as hold:
                hold.enter_context(self.assets.hold_pair())
                before_claim()
                # The check is not a held reservation of the model port: only
                # native live ownership can authorize readiness or Test later.
                if not self._port_available(port):
                    raise RuntimeError(f'Local port {port} is no longer free. Choose a different starter port.')
                run_id, invocation = secrets.token_hex(16), secrets.token_hex(16)
                self._require_open()
                try:
                    process = self._launch(tuple(argv), cwd)
                except LaunchCleanupError as exc:
                    # Startup cleanup could not confirm that the Job settled.
                    # Keep its handles and asset locks until exact Stop or Quit.
                    self._run = _OwnedRun(run_id, invocation, port, name, exc.process, hold.pop_all(), 0)
                    raise RuntimeError('Windows startup did not settle. Stop the current starter before retrying.') from exc
                self._run = run = _OwnedRun(run_id, invocation, port, name, process, hold.pop_all(), monotonic() + 120)
            return run.view('loading')

    @staticmethod
    def _peer(run: _OwnedRun, peer: socket.socket) -> None:
        if not run.process.owns_connection(peer) or not run.process.owns_listener(run.port):
            raise RuntimeError('The connection no longer belongs to the starter; no request was sent.')

    def status(self) -> dict:
        try:
            with self._reserve():
                run = self._run
                if run is None:
                    return _inactive()
                if not run.process.alive():
                    detail = getattr(run.process, 'dependency_failure', lambda: None)()
                    return run.view('failed', detail or 'The starter process exited. Stop to clear its Job before retrying.')
                owns_port = run.process.owns_listener(run.port)
                if not run.ready and owns_port and monotonic() < run.deadline:
                    try:
                        run.ready = (owned_starter_ready(LoopbackEndpoint(run.port), connected=lambda peer: self._peer(run, peer))
                                     and run.process.owns_listener(run.port))
                    except RuntimeError:
                        # A refused pre-send ownership check is not readiness.
                        pass
                if run.ready and owns_port:
                    return run.view('ready')
                if run.ready or monotonic() >= run.deadline:
                    return run.view('failed', 'The starter listener could not be verified. Stop and try again.')
                return run.view('loading')
        except ReservationBusy:
            return _inactive('unknown', 'Waiting for the current starter operation.')

    def _require_run(self, run_id: str) -> _OwnedRun:
        run = self._run
        if run is None or run_id != run.run_id:
            raise RuntimeError('The starter run changed. Refresh before trying again.')
        return run

    def _require_ready(self, run_id: str, invocation: str) -> _OwnedRun:
        run = self._require_run(run_id)
        if (not run.ready or invocation != run.invocation or not run.process.alive()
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
            run.process.stop()
            run.process.close()
            run.held.close()
            self._run = None
            return _inactive()

    def require_stopped_for_asset_recovery(self) -> None:
        with self._reserve():
            if self._run is not None:
                raise RuntimeError('Stop the Windows CPU starter before recovering its files.')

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
    from .windows_profile import open_local_gguf
    from .windows_starter_assets import WindowsStarterAssets

    settings = _settings(profile, port)
    library = Library(settings.data / 'library.sqlite3', None, basic=True, default_port=settings.inference_port,
                      check_catalog=profile.check_catalog, open_local_file=open_local_gguf)
    assets = WindowsStarterAssets(settings.data)
    capabilities = CAPABILITIES
    unsupported_frozen = getattr(sys, 'frozen', False) and (not installed or not engine_launch_supported())
    if sys.platform == 'win32' and (unsupported_frozen or not assets.supported()):
        capabilities = {**CAPABILITIES, 'starter': _unavailable(
            'The CPU starter requires a supported, native Windows x64 dashboard.')}
    runs = WindowsRuns(assets, launch=launch, port_available=port_available)
    return settings, SimpleNamespace(
        capabilities=capabilities, root=None, library=library,
        setup=WindowsSetup(library, assets, settings.inference_port, probe=probe,
                           log_event=profile.log_launcher_event if installed else None, installed=installed),
        runs=runs, engines=EngineCatalog(LlamaCpp(library, None, basic=True, default_port=settings.inference_port)),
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
            runs, assets = backend.runs, backend.setup.assets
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
                        await run_in_threadpool(_finish_run, runs, assets)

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
                _finish_run(runs, assets)


def _finish_run(runs, assets) -> None:
    assets.begin_shutdown()
    try:
        runs.close()
    finally:
        assets.close()
