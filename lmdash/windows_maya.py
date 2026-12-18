"""Read-only qualification of prepared Maya files, not permission to execute."""
from contextlib import ExitStack, contextmanager
from pathlib import Path, PureWindowsPath

from .maya import _NATIVE, _flag_value, parse_profile
from .windows_profile import hold_local_file_identity

BLOCKER = ('Maya Inkling 2 Mini needs a verified Windows runner and matching prepared profiles. '
           'The upstream example is not a plain resident HIP profile. Tintero is a different project.')


@contextmanager
def inspect_maya_install(root: Path, *, dspark=False, hold_file=hold_local_file_identity):
    """Lab check only. No discovery, Linux permission probes, executable or config writes.

    Inspecting named inputs cannot certify Python imports, DLLs, GPU support or
    a Job-safe runner. Keep this out of the engine catalog and launch path.
    """
    with ExitStack() as stack:
        files = {}

        def require(value, label, *, executable=False):
            if not isinstance(value, str) or not value or PureWindowsPath(value).anchor or ':' in value:
                raise ValueError(f'Expected a relative Maya {label} path.')
            parts = value.replace('\\', '/').split('/')
            if any(part in ('', '.', '..') for part in parts):
                raise ValueError(f'Expected a relative Maya {label} path.')
            path = root.joinpath(*parts)
            if executable and path.suffix.lower() != '.exe':
                raise ValueError(f'Expected a Windows executable for Maya {label}.')
            # Preserve case even when pathlib's Windows equality ignores it.
            if str(path) not in files:
                files[str(path)] = stack.enter_context(hold_file(path))[0]
            return files[str(path)]

        require('.venv/Scripts/python.exe', 'interpreter', executable=True)
        require('serve/server.py', 'HTTP frontend')
        weights = None
        profiles = {}
        for mode in ('plain', 'dspark') if dspark else ('plain',):
            path = require('local/' + _NATIVE[mode], 'profile')
            with path.open('rb') as stream:
                cfg, profiles[mode] = parse_profile(stream.read(1024 * 1024 + 1), mode, require)
            current = str(require(_flag_value(cfg['args'], '--model'), 'weights'))
            if weights is not None and weights != current:
                raise ValueError('DSpark requires the exact same Inkling checkpoint.')
            weights = current
            if vision := cfg.get('vision'):
                require(vision.get('exe'), 'vision encoder', executable=True)
                require(vision.get('mmproj'), 'vision projector')
                if str(require(vision.get('model'), 'vision weights')) != weights:
                    raise ValueError('Vision requires the selected Inkling checkpoint.')
        yield profiles
