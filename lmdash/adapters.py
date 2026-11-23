"""Engine adapters produce a boundary between model sources and process supervision."""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .engine import build_argv, capabilities

LLAMA_CPP = 'llama.cpp'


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

    def __init__(self, library, binary, *, build=build_argv, probe=capabilities):
        self.library, self.binary = library, binary
        self.build, self.probe = build, probe

    def describe(self):
        return self.probe(self.binary)

    def models(self):
        return self.library.models()

    def spec(self, model, options):
        argv = self.build(self.binary, model, options)
        return LaunchSpec(self.id, argv, argv[argv.index('--alias') + 1], int(options.get('port', 8080)))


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
