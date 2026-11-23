"""Read system memory telemetry from Linux procfs."""

from pathlib import Path


def ram_info(path: Path = Path("/proc/meminfo")) -> dict[str, int] | None:
    """Return physical RAM counters in bytes, or None if unavailable."""
    values = {}
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            key, _, raw = line.partition(":")
            if key not in {"MemTotal", "MemAvailable"}:
                continue
            value, unit = raw.split()
            if unit != "kB" or not value.isdecimal():
                return None
            values[key] = int(value) * 1024
    except (OSError, ValueError):
        return None

    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable")
    if total <= 0 or available is None or available > total:
        return None
    return {
        "total_bytes": total,
        "available_bytes": available,
        "used_bytes": total - available,
    }
