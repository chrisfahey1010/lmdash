from pathlib import Path


def test_xdg_paths_and_config(tmp_path, monkeypatch):
    from lmdash.settings import Settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    cfg = tmp_path / "cfg/lmdash/config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        'model_root="~/My Models"\nport=7922\nllama_binary="/opt/bin/llama-server"\nmaya_root="~/Custom Maya"\n'
    )
    s = Settings.load()
    assert s.root == Path.home() / "My Models" and s.port == 7922
    assert s.data == tmp_path / "data/lmdash" and s.state == tmp_path / "state/lmdash"
    assert s.binary == Path("/opt/bin/llama-server")
    assert s.maya_root == Path.home() / "Custom Maya"


def test_gpu_uses_live_counters(tmp_path):
    from lmdash.settings import gpu_info

    assert gpu_info(tmp_path) is None
    dev = tmp_path / "card1/device"
    dev.mkdir(parents=True)
    (dev / "mem_info_vram_total").write_text("12345")
    (dev / "mem_info_vram_used").write_text("2345")
    assert gpu_info(tmp_path)["used_bytes"] == 2345
    for name, val in [("vendor", "0x1002"), ("device", "0x744c"), ("revision", "0xc8")]:
        (dev / name).write_text(val)
    ids = tmp_path / "amdgpu.ids"
    ids.write_text("744C, CC, Other Radeon\n744C, C8, Lab Radeon\n")
    assert gpu_info(tmp_path, ids)["name"] == "Lab Radeon"
