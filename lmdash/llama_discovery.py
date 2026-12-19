"""Bounded, opt-in llama-server hints. Platform adapters decide what can run."""

from itertools import islice
import os
from pathlib import Path
import unicodedata


def clean_path(value: str) -> str:
    value = value.strip()
    if len(value) > 1 and value[0] in ('"', "'") and value[-1] == value[0]:
        value = value[1:-1]
    if not value or any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs') for c in value):
        raise ValueError('Enter a local folder or the full path to llama-server.')
    return value


def _installations(parent: Path):
    # Never walk a tree, follow a folder link or glob an unbounded directory.
    try:
        with os.scandir(parent) as entries:
            for entry in islice(entries, 256):
                if entry.name.lower().startswith(('llama', 'ggml.llama')) and entry.is_dir(follow_symlinks=False):
                    yield Path(entry.path)
    except OSError:
        return


def linux_hints():
    home = Path.home()
    for folder in (home / '.local/bin', home / 'bin', Path('/usr/local/bin'), Path('/usr/bin')):
        yield folder / 'llama-server'
    for root in (home / 'llama.cpp', home / 'src/llama.cpp', home / 'dev/llama.cpp',
                 home / 'Applications/llama.cpp', Path('/opt/llama.cpp'),
                 *islice(_installations(home / 'Applications'), 16), *islice(_installations(Path('/opt')), 16)):
        for suffix in ('build/bin', '', 'bin'):
            yield root / suffix / 'llama-server'
    for folder in os.get_exec_path()[:64]:
        if Path(folder).is_absolute():
            yield Path(folder) / 'llama-server'


def windows_hints(hold_directory):
    home = Path.home()
    yield home / 'llama.cpp/build/bin/Release'
    yield home / 'llama.cpp/build/bin'
    yield home / 'llama.cpp'
    for value in os.get_exec_path()[:64]:
        if Path(value).is_absolute():
            yield Path(value)
    local = Path(os.environ.get('LOCALAPPDATA') or home / 'AppData/Local')
    for root in (local / 'Programs', local / 'Microsoft/WinGet/Packages',
                 Path(os.environ.get('ProgramFiles') or 'C:/Program Files'), home / 'Downloads', home / 'Applications'):
        try:
            with hold_directory(root) as parent:
                yield from islice(_installations(parent), 12)
        except (OSError, ValueError):
            continue
