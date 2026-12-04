"""Enter the package's private import paths under isolated system Python."""

import os
import sys


# Retain session plumbing, not caller-selected loaders, tools or shell startup.
# Use an allowlist so new Python, Conda, GTK, systemd, etc. paths do not leak
# into browser/dialog invocations or other subprocesses started by the app.
SESSION_KEYS = frozenset({
    'HOME', 'USER', 'LOGNAME', 'LANG', 'LANGUAGE', 'TERM', 'COLORTERM', 'TZ',
    'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS',
    'DESKTOP_SESSION', 'GDMSESSION', 'SESSION_MANAGER',
    'LMDASH_NO_BROWSER',
    # The legacy integration validates the loopback endpoint and PID file.
    'PARAKEET_PORT', 'PARAKEET_HOST', 'PARAKEET_PID_FILE',
})


def clean_environment():
    return {**{key: value for key, value in os.environ.items()
               if key in SESSION_KEYS or key.startswith(('LC_', 'XDG_'))},
            'PATH': '/usr/bin:/bin'}


def run():
    env = clean_environment()
    os.environ.clear()
    os.environ.update(env)
    root = os.path.dirname(os.path.realpath(__file__))
    sys.path[:0] = [root, os.path.join(root, 'vendor')]
    from lmdash.__main__ import main

    raise SystemExit(main())


if __name__ == '__main__':
    run()
