"""Assembly and desktop entry point; never launches a model during startup."""

import argparse
from contextlib import ExitStack, contextmanager
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .locks import private_lock_file
from .settings import (LEGACY_OBSERVED_PORTS, ProfilePaths, Settings, gpu_info, matches_install,
                       profile_directory, unit_identity)

ROOT = Path(__file__).resolve().parents[1]


def assemble(settings: Settings, *, deb=False):
    from .adapters import Engine, EngineCatalog, LlamaCpp
    from .library import Library
    from .maya import Maya
    from .runs import Runs, run_port_claimed
    from .setup import _raw, _snapshot
    from .setup_dashboard import SetupDashboard
    from .strata import Strata
    from .supervisor import Supervisor
    from .telemetry import ram_info

    settings.initialize()
    for path in (settings.data, settings.state):
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    llama_policy = {"basic": not settings.legacy, "default_port": settings.inference_port}
    lib = Library(settings.data / "library.sqlite3", settings.root, **llama_policy)
    if settings.legacy and settings.root is not None and settings.root.is_dir() and not lib.has_records():
        lib.scan()
    paths = ProfilePaths(settings.config_path, settings.data, settings.state)

    def current_registration():
        current = Settings.parse(paths, _raw(_snapshot(paths)))
        return None if current.legacy else current.registered_llama_binary

    llama = LlamaCpp(lib, settings.binary, **llama_policy,
                     current_registration=None if settings.legacy else current_registration)
    engines: list[Engine] = [llama]
    if settings.strata_binary is not None:
        engines.append(Strata(settings.strata_binary, config_dir=settings.state / "strata-configs"))
    if settings.maya_root is not None:
        engines.append(Maya(settings.maya_root, config_dir=settings.state / "maya-configs"))
    supervisor = Supervisor.detect()
    setup = SetupDashboard(
        paths=paths,
        port=settings.port, library=lib, llama=llama, supervisor=supervisor, boot_settings=settings,
        install_kind='deb' if deb else ('bundle' if (ROOT / 'release.json').is_file() else 'source'),
        run_port_claimed=lambda port: run_port_claimed(settings.state, port),
    )
    runs = Runs(settings.state, default_port=settings.inference_port,
                observed_ports=LEGACY_OBSERVED_PORTS if settings.legacy else (),
                legacy_observation=settings.legacy, supervisor=supervisor,
                reservation_check=setup.integration_port_reserved, legacy_probe_allowed=setup.legacy_probe_allowed,
                shutdown_guard=setup.guard_shutdown)
    return SimpleNamespace(
        root=settings.root,
        library=lib,
        engines=EngineCatalog(*engines),
        runs=runs,
        setup=setup,
        services=setup.service_rows,
        control=setup.service_control,
        gpu=gpu_info, ram=ram_info,
    )


@contextmanager
def dashboard_profile_lock(paths: ProfilePaths):
    import fcntl

    # Lock each resource independently: a different XDG_STATE_HOME does not
    # make using the same config or SQLite catalog concurrently safe. Anchor
    # to canonical, validated directories (including safe legacy symlinks).
    directories = sorted({path.resolve() for path in (paths.config_path.parent, paths.data, paths.state)})
    with ExitStack() as owned:
        for path in directories:
            fd = owned.enter_context(profile_directory(path, create=True))
            lock = owned.enter_context(private_lock_file(Path(f'/proc/self/fd/{fd}/dashboard.lock')))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('Another dashboard is already using this profile. Quit it before reopening, or use separate XDG profile paths and a different port.') from exc
        yield


def dashboard_app(settings: Settings, *, deb: bool = False, packaged_ui=None, backend=None):
    from .api import create_app

    dist = ROOT / "web/dist"
    assets = None
    if deb:
        if packaged_ui is None:
            from .package_desktop import load_ui

            packaged_ui = load_ui()
        assets = packaged_ui.assets
    elif not (dist / "index.html").is_file():
        raise RuntimeError('Missing web build. Run npm --prefix web ci && npm --prefix web run build.')
    if backend is None:
        backend = assemble(settings, deb=deb)
    app = create_app(backend=backend, port=settings.port, static_dir=None if deb else dist,
                     web_assets=assets, setup=backend.setup, deb=deb)
    return app, backend


def serve(settings: Settings, *, deb: bool = False):
    import uvicorn

    try:
        with dashboard_profile_lock(ProfilePaths(settings.config_path, settings.data, settings.state)):
            app, _ = dashboard_app(settings, deb=deb)
            uvicorn.run(app, host='127.0.0.1', port=settings.port, proxy_headers=False,
                        server_header=False, access_log=False)
    except (OSError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc


def open_dashboard(url, browser):
    from .supervisor import DASHBOARD_UNIT, dashboard_fragment, user_manager_available

    if not user_manager_available():
        raise SystemExit('No working systemd user manager. Run .venv/bin/python -m lmdash serve.')
    try:
        fragment = dashboard_fragment(ROOT)
        if fragment is None:
            raise RuntimeError(f'{DASHBOARD_UNIT} is not registered for this checkout.')
        if fragment.is_symlink() or not fragment.is_file() or not matches_install(
            fragment.read_text(encoding='utf-8'), unit_identity(ROOT)
        ):
            raise RuntimeError(f'Refusing to start {DASHBOARD_UNIT}: effective fragment is not owned by this checkout.')
    except (OSError, RuntimeError, UnicodeError) as exc:
        raise SystemExit(f'{exc} Run .venv/bin/python -m lmdash serve.') from exc
    subprocess.run(
        ["systemctl", "--user", "start", DASHBOARD_UNIT], check=True, timeout=35
    )
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            with opener.open(url + "/api/health", timeout=1) as resp:
                if json.loads(resp.read(512)) == {"app": "lmdash", "status": "ok"}:
                    break
        except (ValueError, URLError, TimeoutError):
            pass
        time.sleep(0.2)
    else:
        raise SystemExit(
            "LMDash did not become ready. Check journalctl --user -u lmdash.service."
        )
    if browser:
        subprocess.run(["xdg-open", url], check=True)
    else:
        print(url)


def main():
    if sys.platform == 'win32':
        from .windows_runtime import main as windows_main

        return windows_main(dashboard_app)
    if sys.argv[1:2] and sys.argv[1] in {'setup', 'doctor'}:
        from .setup import cli

        raise SystemExit(cli(sys.argv[1:]))
    deb = ROOT == Path('/usr/lib/lmdash') and Path(sys.argv[0]) == ROOT / 'bootstrap.py'
    parser = argparse.ArgumentParser(description=__doc__)
    parser.epilog = 'Use lmdash setup --help or lmdash doctor --help for onboarding.'
    parser.add_argument(
        "command", choices=("serve", "open", "url", "quit", "serve-systemd") if deb else ("serve", "open", "url"),
        nargs="?", default="serve"
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Verify that the installed dashboard opens, without opening a tab.",
    )
    if deb:
        parser.add_argument('--desktop', action='store_true', help='Show desktop Open or Quit errors in a dialog.')
    args = parser.parse_args()
    if deb:
        from . import package_desktop

        try:
            if args.command == 'quit':
                package_desktop.quit_dashboard()
            elif args.command == 'serve-systemd':
                package_desktop.serve_systemd()
            else:
                settings = Settings.load()
                if args.command == 'open':
                    package_desktop.open_dashboard(
                        settings, browser=not args.no_browser and os.environ.get('LMDASH_NO_BROWSER') != '1')
                elif args.command == 'serve':
                    serve(settings, deb=True)
                else:
                    print(f'http://127.0.0.1:{settings.port}')
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            package_desktop.desktop_error(str(exc), dialog=args.desktop)
            raise SystemExit(1) from exc
        return
    settings = Settings.load()
    url = f"http://127.0.0.1:{settings.port}"
    if args.command == "serve":
        serve(settings)
    elif args.command == "open":
        open_dashboard(
            url, not args.no_browser and os.environ.get("LMDASH_NO_BROWSER") != "1"
        )
    else:
        print(url)


if __name__ == "__main__":
    main()
