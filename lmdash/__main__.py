"""Assembly and desktop entry point; never launches a model during startup."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .settings import LEGACY_OBSERVED_PORTS, ProfilePaths, Settings, gpu_info, matches_install, unit_identity
from .supervisor import DASHBOARD_UNIT, dashboard_fragment, user_manager_available

ROOT = Path(__file__).resolve().parents[1]


def assemble(settings: Settings):
    from .adapters import Engine, EngineCatalog, LlamaCpp
    from .library import Library
    from .maya import Maya
    from .runs import Runs, run_port_claimed
    from .setup import _raw, _snapshot
    from .setup_dashboard import SetupDashboard
    from .strata import Strata
    from .supervisor import Supervisor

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
        install_kind='bundle' if (ROOT / 'release.json').is_file() else 'source',
        run_port_claimed=lambda port: run_port_claimed(settings.state, port),
    )
    runs = Runs(settings.state, default_port=settings.inference_port,
                observed_ports=LEGACY_OBSERVED_PORTS if settings.legacy else (),
                legacy_observation=settings.legacy, supervisor=supervisor,
                reservation_check=setup.integration_port_reserved, legacy_probe_allowed=setup.legacy_probe_allowed)
    return SimpleNamespace(
        root=settings.root,
        library=lib,
        engines=EngineCatalog(*engines),
        runs=runs,
        setup=setup,
        services=setup.service_rows,
        control=setup.service_control,
        gpu=gpu_info,
    )


def serve(settings: Settings):
    import uvicorn

    from .api import create_app

    dist = ROOT / "web/dist"
    if not (dist / "index.html").is_file():
        raise SystemExit(
            "Missing web build. Run npm --prefix web ci && npm --prefix web run build."
        )
    backend = assemble(settings)
    app = create_app(backend=backend, port=settings.port, static_dir=dist, setup=backend.setup)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=settings.port,
        proxy_headers=False,
        server_header=False,
        access_log=False,
    )


def open_dashboard(url, browser):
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
    if sys.argv[1:2] and sys.argv[1] in {'setup', 'doctor'}:
        from .setup import cli

        raise SystemExit(cli(sys.argv[1:]))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.epilog = 'Use lmdash setup --help or lmdash doctor --help for onboarding.'
    parser.add_argument(
        "command", choices=("serve", "open", "url"), nargs="?", default="serve"
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Verify that the installed dashboard opens, without opening a tab.",
    )
    args = parser.parse_args()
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
