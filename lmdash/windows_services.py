"""Local CLI authorization only. One fixed portable ComfyUI recipe, one separate Job."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
import secrets
from time import monotonic

from . import windows_process as win, windows_profile as fs
from .settings import validate_port


def _digest(*parts):
    return sha256(repr(parts).encode()).hexdigest()


class PortableComfy:
    """The user trusts this installation, including its embedded packages.

    Pin the interpreter and entry scripts, not arbitrary browser-provided code.
    Model files and output directories do not form part of the definition.
    """

    def __init__(self, root, port, expected):
        fs.validate_profile_path(root)
        self.port = validate_port(port, 'ComfyUI')
        python = Path(root) / 'python_embeded' / 'python.exe'
        main = Path(root) / 'ComfyUI' / 'main.py'
        self.files = (python, main, main.with_name('server.py'))
        self.argv = (str(python), '-s', str(main), '--windows-standalone-build', '--listen', '127.0.0.1',
                     '--port', str(port), '--disable-auto-launch', '--disable-all-custom-nodes', '--disable-api-nodes')
        self.cwd = python.parent
        self.expected = expected
        self.invocation = secrets.token_hex(32)
        self.process = None
        self.held = None
        self.deadline = 0
        self.failed = False

    @contextmanager
    def inspect(self, *, hash_files):
        identities, digests = [], []
        with ExitStack() as stack:
            for path in self.files:
                actual, identity = stack.enter_context(fs.hold_local_file_identity(path))
                if str(path) != str(actual):
                    raise ValueError('Use the exact local portable installation path.')
                identities.append(identity)
                if hash_files:
                    with actual.open('rb') as stream:
                        data = stream.read((8 << 20) + 1)
                    if not data or len(data) > 8 << 20:
                        raise ValueError('Unsupported portable ComfyUI entry file size.')
                    digests.append(sha256(data).hexdigest())
            yield tuple(identities), _digest(self.argv, str(self.cwd), digests)

    def review(self, snapshot):
        with self.inspect(hash_files=True) as (identities, digest):
            return {'argv': self.argv, 'working_directory': str(self.cwd), 'digest': digest,
                    'review_id': _digest(snapshot, identities, digest),
                    'trust': 'Authorize this entire local installation including Python packages. Quit stops its Job.'}

    def _token(self, snapshot, action, identities=()):
        return _digest('comfyui', self.invocation, action, snapshot, self.expected, self.argv, str(self.cwd), identities)

    def row(self, snapshot):
        row = dict(id='comfyui', name='ComfyUI', kind='Image', mode='managed', port=self.port, actions=[])
        if self.process is not None:
            row.update(actions=['stop'], action_token=self._token(snapshot, 'stop'))
            if not self.failed and (self.deadline is None or monotonic() < self.deadline):
                if self.process.owns_listener(self.port):
                    self.deadline = None
                    return dict(row, state='running', label='Listener verified', detail='Owned local ComfyUI listener.',
                                url=f'http://127.0.0.1:{self.port}/')
                if self.deadline is not None and self.process.alive():
                    return dict(row, state='loading', label='Starting', detail='Waiting for the owned listener.')
            # Keep the Job and file handles for exact Stop; never accept a late bind.
            self.failed = True
            return dict(row, state='failed', label='Start failed', detail='Stop the owned Job, then check the portable installation.')
        if not win.port_available(self.port):
            return dict(row, state='conflict', label='Port unavailable', detail='Close the other server in its own launcher.')
        try:
            with self.inspect(hash_files=False) as (identities, _):
                token = self._token(snapshot, 'start', identities)
        except (OSError, ValueError):
            return dict(row, state='unknown', label='Check installation', detail='Review the portable definition locally.')
        return dict(row, state='stopped', label='Stopped', detail='Locally authorized portable installation.',
                    actions=['start'], action_token=token)

    def control(self, config, action, token, require_open):
        config.require_current()
        snapshot = config.snapshot
        row = self.row(snapshot)
        if not token or action not in row['actions'] or row['action_token'] != token:
            raise RuntimeError('ComfyUI control changed. Refresh status before confirming.')
        if action == 'stop':
            self.stop()
        else:
            with ExitStack() as stack:
                identities, digest = stack.enter_context(self.inspect(hash_files=True))
                if digest != self.expected or token != self._token(snapshot, 'start', identities):
                    raise RuntimeError('ComfyUI changed. Review and authorize the installation locally again.')
                config.require_current()
                if not win.port_available(self.port):
                    raise RuntimeError('ComfyUI port is no longer free.')
                require_open()
                try:
                    self.process = win.launch(self.argv, self.cwd)
                except win.LaunchCleanupError as exc:
                    self.process = exc.process
                    self.failed = True
                self.held = stack.pop_all()
                self.invocation = secrets.token_hex(32)
                self.deadline = monotonic() + 120
        return self.row(snapshot)

    def stop(self, *, closing=False):
        if self.process is None:
            return
        try:
            self.process.stop()
        except OSError:
            self.failed = True
            if not closing:
                raise RuntimeError('ComfyUI Job cleanup is not confirmed. Retry Stop or Quit.') from None
            self.process.close()  # kill-on-close fallback at dashboard shutdown
        self.held.close()
        self.process = self.held = None
        self.invocation = secrets.token_hex(32)
        self.failed = False
