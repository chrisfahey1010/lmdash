import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_desktop_install_scoped_and_idempotent(tmp_path):
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }
    cmd = [sys.executable, str(ROOT / "packaging/install_user.py"), "--write-only"]
    service = tmp_path / "config/systemd/user/lmdash.service"
    entry = tmp_path / "data/applications/lmdash.desktop"
    subprocess.run(cmd, env=env, check=True, capture_output=True)
    fixed = 1_700_000_000_000_000_000
    for path in (service, entry):
        os.utime(path, ns=(fixed, fixed))
    subprocess.run(cmd, env=env, check=True, capture_output=True)
    assert [p.stat().st_mtime_ns for p in (service, entry)] == [fixed, fixed]
    assert "-m lmdash serve" in service.read_text()
    assert "-m lmdash open" in entry.read_text()
    assert str(ROOT) in service.read_text() and str(ROOT) in entry.read_text()
    entry.write_text("unrelated file")
    assert subprocess.run(cmd, env=env, capture_output=True).returncode != 0
    assert entry.read_text() == "unrelated file"


@pytest.mark.parametrize("foreign", ["unit", "desktop"])
def test_install_refuses_existing_live_checkout_replacement(tmp_path, foreign):
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }
    cmd = [sys.executable, str(ROOT / "packaging/install_user.py"), "--write-only"]
    subprocess.run(cmd, env=env, check=True, capture_output=True)
    unit = tmp_path / "config/systemd/user/lmdash.service"
    desktop = tmp_path / "data/applications/lmdash.desktop"
    target = unit if foreign == "unit" else desktop
    target.write_text(target.read_text().replace(str(ROOT), str(tmp_path / "previous checkout")))
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in (unit, desktop)]

    attempt = subprocess.run(cmd, env=env, capture_output=True, text=True)

    assert attempt.returncode != 0 and "different LMDash checkout" in attempt.stderr
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in (unit, desktop)] == before


@pytest.mark.parametrize('manager', [False, True])
def test_optional_desktop_registration_depends_on_user_manager(tmp_path, manager):
    commands = tmp_path / 'systemctl.log'
    fake = tmp_path / 'bin/systemctl'
    fake.parent.mkdir()
    result = 'printf "255\n"' if manager else 'exit 1'
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "$LMDASH_TEST_SYSTEMCTL_LOG"\n'
                    f'case "$2" in show) {result} ;; daemon-reload) exit {int(not manager)} ;; *) exit 99 ;; esac\n')
    fake.chmod(0o700)
    env = {
        **os.environ, 'HOME': str(tmp_path), 'PATH': str(fake.parent),
        'XDG_CONFIG_HOME': str(tmp_path / 'config'), 'XDG_DATA_HOME': str(tmp_path / 'data'),
        'XDG_STATE_HOME': str(tmp_path / 'state'), 'LMDASH_TEST_SYSTEMCTL_LOG': str(commands),
    }
    proc = subprocess.run([sys.executable, str(ROOT / 'packaging/install_user.py')],
                          env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / 'config/systemd/user/lmdash.service').exists() is manager
    assert (tmp_path / 'data/applications/lmdash.desktop').exists() is manager
    assert commands.read_text().splitlines() == ['--user show --property=Version --value'] + (
        ['--user daemon-reload'] if manager else [])
    if not manager:
        assert 'serve' in proc.stdout


def test_cli_url_respects_local_config(tmp_path):
    cfg = tmp_path / "lmdash/config.toml"
    cfg.parent.mkdir()
    cfg.write_text("port=8597\n")
    proc = subprocess.run(
        [sys.executable, "-m", "lmdash", "url"],
        cwd=ROOT,
        env={**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path),
             "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_STATE_HOME": str(tmp_path / "state")},
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "http://127.0.0.1:8597"
