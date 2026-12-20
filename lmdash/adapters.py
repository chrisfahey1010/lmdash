"""Engine adapters produce a boundary between model sources and process supervision."""
import hashlib
import json
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Callable, ContextManager, Protocol

from .engine import EngineConfirmation, build_argv, capabilities, validate_model_files, with_launch_suggestions

if TYPE_CHECKING:
    from .windows_vulkan import VulkanDevice

LLAMA_CPP = 'llama.cpp'
_CHECK_REQUIRED = 'Check engine compatibility in Help → Setup before previewing or launching.'


def _llama_incompatibility(architecture, engine):
    # A different binary (including a fork) remains eligible for testing.
    if (architecture == 'inkling2' and
            engine.get('version') == 'version: 0.1.2-dev (build 10523, commit d59d455fd)'):
        return 'The installed llama.cpp build (d59d455fd) does not recognize the inkling2 architecture.'
    return None


def _checkpoint(model, guarded):
    weights = model.get('weights') or model.get('shards') or ([model['path']] if model.get('path') else [])

    def paths(values):
        result = []
        for value in values:
            path = Path(value)
            if not path.is_absolute() or path.suffix.casefold() != '.gguf':
                raise ValueError('Not a local GGUF path')
            # Windows library paths are already canonicalized under held NTFS
            # handles. Never follow a replacement junction while projecting rows.
            result.append(str(path if guarded else path.resolve()))
        return tuple(result)

    try:
        return (paths(weights), paths(model.get('companions', []))) if weights else None
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def model_entries(models, engines, *, guarded=False):
    """Project physical checkpoint builds into a model-first catalog; keep source IDs."""
    entries = {}
    for model in models:
        engine = model.get('engine', LLAMA_CPP)
        source = model['id']
        checkpoint = _checkpoint(model, guarded)
        key = 'weights:' + hashlib.sha256(json.dumps(checkpoint).encode()).hexdigest() if checkpoint else source
        row = entries.setdefault(key, {'id': key, 'name': model.get('name', source), 'targets': {}})
        row['targets'].setdefault(engine, []).append(source)
        if checkpoint and not checkpoint[1] and len(checkpoint[0]) == 1 and (not guarded or engine == LLAMA_CPP):
            # Keep the logical suffix for snapshots symlinked to hash-only blobs.
            path = checkpoint[0][0]
            if Path(path).suffix.casefold() != '.gguf':
                path = (model.get('weights') or [model.get('path')])[0]
            if path and model.get('available') and (guarded or Path(path).is_file()):
                row.setdefault('gguf_path', path)
        if reason := _llama_incompatibility(model.get('architecture'), engines.get(LLAMA_CPP, {})):
            row.setdefault('incompatible', {})[LLAMA_CPP] = reason
    return list(entries.values())


@dataclass(frozen=True)
class LaunchSpec:
    engine: str
    argv: list[str]
    model_name: str
    port: int
    settings: dict | None = None
    cwd: Path | None = None
    before_claim: Callable[[], None] | None = None
    review_id: str | None = None
    hold: Callable[[], ContextManager[None]] | None = None
    device: 'VulkanDevice | None' = None
    source_key: str | None = None
    # Object identity, never an ID or command supplied by a browser.
    policy: 'PreparedPolicy | None' = None


class PreparedPolicy(Protocol):
    id: str

    def launch(self, spec: LaunchSpec): ...
    def ready(self, spec: LaunchSpec, connected: Callable) -> bool: ...


class Engine(Protocol):
    id: str

    def describe(self) -> dict: ...
    def models(self) -> list[dict]: ...
    def spec(self, model: dict, options: dict) -> LaunchSpec: ...


class LlamaCpp:
    id = LLAMA_CPP

    def __init__(self, library, binary, *, basic: bool = False, default_port: int = 8080,
                 build=None, probe=capabilities, current_registration: Callable[[], Path | None] | None = None):
        self.library, self.binary = library, binary
        self.basic, self.default_port = basic, default_port
        self.build = build if build is not None else partial(build_argv, basic=basic, default_port=default_port)
        self.probe = probe
        self._current_registration = current_registration
        self._confirmation: EngineConfirmation | None = None

    def accept_confirmation(self, binary: Path, confirmation: EngineConfirmation) -> bool:
        if not confirmation.matches(binary):
            return False
        self.binary, self._confirmation = binary, confirmation
        return True

    def forget_confirmation(self, binary: Path | None) -> None:
        if self._confirmation is not None and self._confirmation.path == binary:
            self._confirmation = None

    def confirmed(self) -> EngineConfirmation | None:
        checked = self._confirmation
        if checked is None:
            return None
        if self._current_registration is not None:
            try:
                if self._current_registration() != checked.path:
                    return None
            except (OSError, RuntimeError, ValueError):
                return None
        return checked if checked.matches(self.binary) and self._confirmation is checked else None

    def describe(self):
        if self.binary is None:
            info = {'available': False, 'version': None, 'detail': 'No llama.cpp executable configured.'}
        elif self._current_registration is None:
            info = self.probe(self.binary)
        elif checked := self.confirmed():
            info = checked.capabilities.describe(verified=True)
        else:
            info = {'available': False, 'version': None, 'detail': _CHECK_REQUIRED}
        return {**info, 'basic': True, 'default_port': self.default_port} if self.basic else info

    def models(self):
        models = self.library.models()
        if self.basic and any(m.get('drafters') for m in models):
            return list(with_launch_suggestions(models, self.describe()))
        return models

    def spec(self, model, options):
        binary = self.binary
        if binary is None:
            raise ValueError('No llama.cpp executable configured.')
        checked = self.confirmed() if self._current_registration is not None else None
        if self._current_registration is not None and checked is None:
            raise ValueError(_CHECK_REQUIRED)
        if (model.get('architecture') == 'inkling2' and
                (reason := _llama_incompatibility('inkling2', checked.capabilities.describe() if checked else self.describe()))):
            raise ValueError(reason)
        if checked is None:
            argv = self.build(binary, model, options)
        else:
            argv = self.build(checked.path, model, options, checked=checked)
            if self.confirmed() is not checked:
                raise ValueError(_CHECK_REQUIRED)

        def recheck():
            if checked is not None and self.confirmed() is not checked:
                raise ValueError(_CHECK_REQUIRED)
            validate_model_files(model, {'projector': '', **options})

        return LaunchSpec(self.id, argv, argv[argv.index('--alias') + 1], int(options.get('port', self.default_port)),
                          before_claim=recheck if options.get('dflash') else None)


class EngineCatalog:
    def __init__(self, *engines: Engine):
        self.engines = {engine.id: engine for engine in engines}

    def library(self):
        models, descriptions = [], {}
        for engine in self.engines.values():
            info = engine.describe()
            descriptions[engine.id] = info
            # Missing llama-server does not hide already indexed GGUFs.
            if engine.id == LLAMA_CPP or info['available']:
                try:
                    models.extend(engine.models())
                except (ValueError, RuntimeError, OSError) as exc:
                    descriptions[engine.id] = {**info, 'available': False, 'detail': str(exc)}
        return models, descriptions

    def engine_for(self, model_id):
        # Existing GGUF IDs predate engines. New sources namespace their IDs.
        return self.engines.get(model_id.split(':', 1)[0] if ':' in model_id else LLAMA_CPP)
