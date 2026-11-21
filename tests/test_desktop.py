import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_install_scoped_and_idempotent(tmp_path):
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }
    cmd = [sys.executable, str(ROOT / "packaging/install_user.py"), "--write-only"]
    for _ in range(2):
        result = subprocess.run(cmd, env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    service = tmp_path / "config/systemd/user/lmdash.service"
    entry = tmp_path / "data/applications/lmdash.desktop"
    assert "-m lmdash serve" in service.read_text()
    assert "-m lmdash open" in entry.read_text()
    assert str(ROOT) in service.read_text() and str(ROOT) in entry.read_text()
    entry.write_text("unrelated file")
    assert subprocess.run(cmd, env=env, capture_output=True).returncode != 0
    assert entry.read_text() == "unrelated file"


def test_cli_url_respects_local_config(tmp_path):
    cfg = tmp_path / "lmdash/config.toml"
    cfg.parent.mkdir()
    cfg.write_text("port=8597\n")
    proc = subprocess.run(
        [sys.executable, "-m", "lmdash", "url"],
        cwd=ROOT,
        env={**os.environ, "XDG_CONFIG_HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "http://127.0.0.1:8597"
