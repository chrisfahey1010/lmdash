from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from lmdash import api, telemetry
from lmdash.telemetry import ram_info


@pytest.fixture
def status_client():
    backend = SimpleNamespace(
        runs=SimpleNamespace(status=lambda: {"state": "idle"}),
        services=lambda: [],
        gpu=lambda: None, ram=lambda: telemetry.ram_info(),
    )
    app = api.create_app(backend=backend, port=7878)
    with TestClient(app, base_url="http://localhost:7878") as client:
        yield client


def test_status_reports_available_ram_not_free_or_swap(status_client, tmp_path, monkeypatch):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal:       32768 kB\n"
        "MemFree:         1024 kB\n"
        "MemAvailable:   20480 kB\n"
        "SwapTotal:      65536 kB\n"
        "SwapFree:       32768 kB\n",
        encoding="ascii",
    )
    monkeypatch.setattr(telemetry, "ram_info", lambda: ram_info(meminfo))

    response = status_client.get("/api/status")

    assert response.status_code == 200
    assert response.json()["ram"] == {
        "total_bytes": 32 * 1024**2,
        "available_bytes": 20 * 1024**2,
        "used_bytes": 12 * 1024**2,
    }


def test_status_reports_null_if_meminfo_is_unreadable(status_client, tmp_path, monkeypatch):
    missing_meminfo = tmp_path / "meminfo"
    monkeypatch.setattr(telemetry, "ram_info", lambda: ram_info(missing_meminfo))

    response = status_client.get("/api/status")

    assert response.status_code == 200
    assert response.json()["ram"] is None


@pytest.mark.parametrize(
    "contents",
    [
        "MemTotal: 8 kB\nMemFree: 1 kB\n",
        "MemAvailable: 1 kB\n",
        "MemTotal: 8 kB\nMemAvailable: unknown kB\n",
        "MemTotal: 8 MB\nMemAvailable: 1 kB\n",
        "MemTotal: 0 kB\nMemAvailable: 0 kB\n",
        "MemTotal: 8 kB\nMemAvailable: -1 kB\n",
        "MemTotal: 8 kB\nMemAvailable: 9 kB\n",
        "MemTotal: 16 kB\nMemAvailable: 1_0 kB\n",
    ],
)
def test_ram_info_rejects_missing_or_invalid_counters(tmp_path, contents):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(contents, encoding="ascii")
    assert ram_info(meminfo) is None


def test_ram_info_accepts_zero_available_ram(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 8 kB\nMemAvailable: 0 kB\n", encoding="ascii")
    assert ram_info(meminfo) == {
        "total_bytes": 8192,
        "available_bytes": 0,
        "used_bytes": 8192,
    }
