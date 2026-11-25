"""Install the dashboard shortcut and on-demand user service (no sudo)."""

import argparse
import os
import subprocess
import sys
from tempfile import NamedTemporaryFile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # Support direct invocation from a source checkout.
from lmdash.settings import DESKTOP_MARK, Settings, desktop_entries, matches_install, require_outside_checkout
from lmdash.supervisor import user_manager_available


def quoted(path):
    # These paths are embedded in both freedesktop and systemd command lines.
    # Reject uncommon parser metacharacters rather than guessing their escaping.
    if any(c in str(path) for c in '\n\r\t%$"\\`'):
        raise SystemExit(f"Unsupported character in installation directory: {path}")
    return f'"{path}"'


def install(write_only=False):
    python = ROOT / ".venv/bin/python"
    if not python.is_file():
        raise SystemExit("Missing .venv; run ./install.sh first.")
    entries = desktop_entries()
    unit, entry = entries
    # systemd WorkingDirectory, desktop Path and Icon are fields, not command lines.
    command = quoted(python)
    files = {
        unit: f"""{DESKTOP_MARK}
[Unit]
Description=LMDash local model dashboard
[Service]
Type=exec
WorkingDirectory={ROOT}
ExecStart={command} -m lmdash serve
UMask=0077
Restart=on-failure
RestartSec=3s
""",
        entry: f"""{DESKTOP_MARK}
[Desktop Entry]
Type=Application
Name=LMDash
Comment=Launch local models and manage speech services
Exec={command} -m lmdash open
Path={ROOT}
Icon={ROOT}/packaging/lmdash.svg
Terminal=false
Categories=Development;
Keywords=LLM;AI;GPU;Speech;GGUF;
StartupNotify=false
""",
    }
    try:
        require_outside_checkout(*files)
        settings = Settings.load()
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    changes = {}
    for path, text in files.items():
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SystemExit(f"Refusing to overwrite unrelated file: {path}")
        if not path.exists():
            changes[path] = (text, None)
            continue
        existing = path.read_text(encoding="utf-8")
        if not existing.startswith(DESKTOP_MARK + "\n"):
            raise SystemExit(f"Refusing to overwrite unrelated file: {path}")
        # The old installer already emitted these identity fields. A marker
        # alone isn't authorization to replace another checkout or a custom unit.
        if not matches_install(existing, entries[path]):
            raise SystemExit(f"Refusing to replace a different LMDash checkout or ambiguous entry: {path}")
        if existing != text:
            changes[path] = (text, existing)
    if not write_only and not user_manager_available():
        print('Desktop integration skipped: no working systemd user manager. Run .venv/bin/python -m lmdash serve.')
        return
    settings.initialize()
    for path, (text, previous) in changes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as staged:
            pending = Path(staged.name)
            try:
                staged.write(text)
                staged.flush()
                if previous is None:
                    os.link(pending, path)
                else:
                    if path.is_symlink() or path.read_text(encoding="utf-8") != previous:
                        raise SystemExit(f"Desktop entry changed during installation: {path}")
                    os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)
        print(path)
    if not write_only:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=10)
        print('Desktop integration registered. Open LMDash from the application menu.')


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--write-only", action="store_true")
    install(p.parse_args().write_only)
