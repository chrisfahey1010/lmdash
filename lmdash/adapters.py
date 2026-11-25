"""Engine adapters produce a boundary between model sources and process supervision."""
import hashlib
import json
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol

from .engine import build_argv, capabilities

LLAMA_CPP = 'llama.cpp'


def _llama_incompatibility(architecture, engine):
    # A different binary (including a fork) remains eligible for testing.
    if (architecture == 'inkling2' and
            engine.get('version') == 'version: 0.1.2-dev (build 10523, commit d59d455fd)'):
        return 'The installed llama.cpp build (d59d455fd) does not recognize the inkling2 architecture.'
    return None


def _checkpoint(model):
    weights = model.get('weights') or model.get('shards') or ([model['path']] if model.get('path') else [])

    def paths(values):
        result = []
        for value in values:
            path = Path(value)
            if not path.is_absolute() or path.suffix.casefold() != '.gguf':
                raise ValueError('Not a local GGUF path')
            result.append(str(path.resolve()))
        return tuple(result)

    try:
        return (paths(weights), paths(model.get('companions', []))) if weights else None
    except (OSError, ValueError, TypeError, RuntimeError):
        return None


def model_entries(models, engines):
    """Project physical checkpoint builds into a model-first catalog; keep source IDs."""
    entries = {}
    for model in models:
        engine = model.get('engine', LLAMA_CPP)
        source = model['id']
        checkpoint = _checkpoint(model)
        key = 'weights:' + hashlib.sha256(json.dumps(checkpoint).encode()).hexdigest() if checkpoint else source
        row = entries.setdefault(key, {'id': key, 'name': model.get('name', source), 'targets': {}})
        row['targets'].setdefault(engine, []).append(source)
        if checkpoint and not checkpoint[1] and len(checkpoint[0]) == 1:
            # Keep the logical suffix for snapshots symlinked to hash-only blobs.
            path = checkpoint[0][0]
            if Path(path).suffix.casefold() != '.gguf':
                path = (model.get('weights') or [model.get('path')])[0]
            if path and model.get('available') and Path(path).is_file():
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


class Engine(Protocol):
    id: str

    def describe(self) -> dict: ...
    def models(self) -> list[dict]: ...
    def spec(self, model: dict, options: dict) -> LaunchSpec: ...


class LlamaCpp:
    id = LLAMA_CPP

    def __init__(self, library, binary, *, basic: bool = False, default_port: int = 8080,
                 build=None, probe=capabilities):
        self.library, self.binary = library, binary
        self.basic, self.default_port = basic, default_port
        self.build = build if build is not None else partial(build_argv, basic=basic, default_port=default_port)
        self.probe = probe

    def describe(self):
        if self.binary is None:
            info = {'available': False, 'version': None, 'detail': 'No llama.cpp executable configured.'}
        else:
            info = self.probe(self.binary)
        return {**info, 'basic': True, 'default_port': self.default_port} if self.basic else info

    def models(self):
        return self.library.models()

    def spec(self, model, options):
        if self.binary is None:
            raise ValueError('No llama.cpp executable configured.')
        if model.get('architecture') == 'inkling2' and (reason := _llama_incompatibility('inkling2', self.describe())):
            raise ValueError(reason)
        argv = self.build(self.binary, model, options)
        return LaunchSpec(self.id, argv, argv[argv.index('--alias') + 1], int(options.get('port', self.default_port)))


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
