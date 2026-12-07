"""Windows source dashboard: a local catalog, not yet an inference runner."""

import argparse
from copy import deepcopy
from pathlib import Path
import socket
import tomllib
from types import SimpleNamespace

from .adapters import EngineCatalog, LlamaCpp
from .library import Library
from .runtime_capabilities import Feature, RuntimeCapabilities
from .settings import CONFIG_VERSION, Settings, validate_port


def _unavailable(detail: str) -> Feature:
    return {'available': False, 'reason': 'windows_boot_only', 'detail': detail}


CAPABILITIES: RuntimeCapabilities = {
    'platform': 'windows',
    'model_launch': _unavailable('Model launch is not available in this Windows preview.'),
    'starter': _unavailable('Starter downloads and inference tests are not available in this Windows preview.'),
    'observe': _unavailable('Connecting to other servers is not available in this Windows preview.'),
    'integrations': _unavailable('Integrations are not available in this Windows preview.'),
    'scan': _unavailable('Folder scanning is not available in this Windows preview. Add a GGUF by path.'),
    'telemetry': _unavailable('Hardware monitoring is not available in this Windows preview.'),
    'presets': {'available': True, 'reason': None, 'detail': None},
}


class WindowsSetup:
    def __init__(self, library: Library):
        self.library = library

    def status(self) -> dict:
        available = any(item['available'] for item in self.library.models())
        return {
            'version': 1, 'install_kind': 'source', 'legacy': False,
            'engine': {'state': 'unsupported', 'reason': 'windows_boot_only', 'candidates': []},
            'model': {'state': 'available' if available else 'not_configured',
                      'reason': 'gguf_available' if available else 'gguf_not_configured'},
            'observation': None,
        }

    def recheck(self) -> dict:
        return self.status()

    def indexed_models_changed(self) -> None:
        # No discovery, execution, or cached setup receipts to invalidate.
        pass


class WindowsRuns:
    @staticmethod
    def status() -> dict:
        return {'state': 'idle', 'managed': False, 'name': None, 'port': None,
                'run_id': None, 'detail': CAPABILITIES['model_launch']['detail']}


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


def _serve(build_app, root: str | Path | None, port: int) -> None:
    import uvicorn
    from uvicorn.config import LOGGING_CONFIG

    from .windows_profile import open_local_gguf, open_profile

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if (exclusive := getattr(socket, 'SO_EXCLUSIVEADDRUSE', None)) is not None:
            listener.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        try:
            listener.bind(('127.0.0.1', port))
        except OSError as exc:
            raise OSError(f'Cannot bind 127.0.0.1:{port}. Quit the other dashboard or choose a different --port.') from exc
        with open_profile(root) as profile:
            settings = _settings(profile, port)
            library = Library(settings.data / 'library.sqlite3', None, basic=True, default_port=settings.inference_port,
                              check_catalog=profile.check_catalog, open_local_file=open_local_gguf)
            backend = SimpleNamespace(
                capabilities=CAPABILITIES, root=None, library=library, setup=WindowsSetup(library),
                runs=WindowsRuns(), engines=EngineCatalog(LlamaCpp(library, None, basic=True,
                                                                  default_port=settings.inference_port)),
            )
            app, _ = build_app(settings, backend=backend)
            logging = deepcopy(LOGGING_CONFIG)
            logging['formatters']['profile'] = {'format': '%(asctime)s %(levelname)s %(message)s'}
            logging['handlers']['profile'] = {
                'class': 'logging.handlers.RotatingFileHandler', 'formatter': 'profile',
                'filename': str(profile.log_dir / 'dashboard.log'), 'encoding': 'utf-8',
                'maxBytes': 256 * 1024, 'backupCount': 1,
            }
            logging['loggers']['uvicorn']['handlers'].append('profile')
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, loop='asyncio',
                                                  log_config=logging,
                                                  proxy_headers=False, server_header=False, access_log=False))
            print(f'LMDash Windows preview: http://127.0.0.1:{port}', flush=True)
            server.run(sockets=[listener])
