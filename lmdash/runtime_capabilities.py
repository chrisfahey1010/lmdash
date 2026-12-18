"""Runtime capabilities shared by the setup and dashboard status APIs."""

from typing import Literal, TypedDict

FeatureName = Literal['model_launch', 'starter', 'observe', 'integrations', 'scan', 'telemetry', 'presets']
StarterAssetId = Literal['llama-cpu', 'qwen-cpu']


class Feature(TypedDict):
    available: bool
    reason: Literal['native_runtime_required', 'linux_only', 'observe_only'] | None
    detail: str | None


class RuntimeCapabilities(TypedDict):
    platform: Literal['windows']
    model_launch: Feature
    starter: Feature
    observe: Feature
    integrations: Feature
    scan: Feature
    telemetry: Feature
    presets: Feature
