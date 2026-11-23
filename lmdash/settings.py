"""Machine-local configuration and low-cost, read-only AMD VRAM telemetry."""

import os
import shutil
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def xdg(var: str, fallback: str) -> Path:
    path = Path(os.environ.get(var) or Path.home() / fallback)
    return (path if path.is_absolute() else Path.home() / fallback) / "lmdash"


@dataclass(frozen=True)
class Settings:
    root: Path
    binary: Path
    data: Path
    state: Path
    port: int
    strata_binary: Path
    maya_root: Path

    @classmethod
    def load(cls):
        path = xdg("XDG_CONFIG_HOME", ".config") / "config.toml"
        cfg = tomllib.loads(path.read_text()) if path.is_file() else {}
        default_binary = Path.home() / "llama.cpp/build/bin/llama-server"
        if not default_binary.is_file():
            default_binary = Path(shutil.which("llama-server") or default_binary)
        default_strata = Path.home() / ".local/bin/strata"
        if not default_strata.is_file():
            default_strata = Path(shutil.which("strata") or default_strata)
        port = cfg.get("port", 7878)
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError(
                "Dashboard port must be an integer between 1024 and 65535."
            )
        return cls(
            Path(cfg.get("model_root", "~/LLM")).expanduser().resolve(),
            Path(cfg.get("llama_binary", default_binary)).expanduser().resolve(),
            xdg("XDG_DATA_HOME", ".local/share"),
            xdg("XDG_STATE_HOME", ".local/state"),
            port,
            Path(cfg.get("strata_binary", default_strata)).expanduser().absolute(),
            Path(cfg.get("maya_root", "~/Applications/maya-inkling-mini")).expanduser().resolve(),
        )


@lru_cache(maxsize=16)
def gpu_name(dev: Path, ids: Path) -> str:
    try:
        if (dev / "product_name").is_file():
            return (dev / "product_name").read_text().strip()
        if int((dev / "vendor").read_text(), 16) == 0x1002:
            code, revision = (
                int((dev / k).read_text(), 16) for k in ("device", "revision")
            )
            for line in ids.read_text().splitlines():
                parts = line.split(",", 2)
                if len(parts) == 3 and (
                    parts[0].strip().upper(),
                    parts[1].strip().upper(),
                ) == (f"{code:04X}", f"{revision:02X}"):
                    return parts[2].strip()
    except (OSError, ValueError):
        pass
    return dev.parent.name


def gpu_info(root=Path("/sys/class/drm"), ids=Path("/usr/share/libdrm/amdgpu.ids")):
    cards = []
    for dev in root.glob("card[0-9]*/device"):
        try:
            total = int((dev / "mem_info_vram_total").read_text())
            used = int((dev / "mem_info_vram_used").read_text())
            if 0 <= used <= total and total:
                label = gpu_name(dev, ids)
                cards.append({"name": label, "used_bytes": used, "total_bytes": total})
        except (ValueError, OSError):
            continue
    return max(cards, key=lambda gpu: gpu["total_bytes"], default=None)
