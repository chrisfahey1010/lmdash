"""Assembly and desktop entry point; never launches a model during startup."""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .settings import Settings, gpu_info

ROOT = Path(__file__).resolve().parents[1]


def assemble(settings: Settings):
    from .adapters import Engine, EngineCatalog, LlamaCpp
    from .library import Library
    from .maya import Maya, STANDALONE_PORT as MAYA_PORT
    from .runs import Runs
    from .services import control, services
    from .strata import Strata
    from .supervisor import Supervisor

    settings.initialize()
    for path in (settings.data, settings.state):
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    lib = Library(settings.data / "library.sqlite3", settings.root)
    if settings.legacy and settings.root is not None and settings.root.is_dir() and not lib.models():
        lib.scan()
    engines: list[Engine] = [LlamaCpp(lib, settings.binary)]
    if settings.strata_binary is not None:
        engines.append(Strata(settings.strata_binary, config_dir=settings.state / "strata-configs"))
    if settings.maya_root is not None:
        engines.append(Maya(settings.maya_root, config_dir=settings.state / "maya-configs"))
    return SimpleNamespace(
        root=settings.root,
        library=lib,
        engines=EngineCatalog(*engines),
        runs=Runs(
            settings.state, default_port=settings.inference_port,
            observed_ports=(8090, MAYA_PORT) if settings.legacy else (),
            legacy_observation=settings.legacy,
            supervisor=Supervisor.detect(),
        ),
        services=services if settings.legacy else lambda: [],
        control=control if settings.legacy else None,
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
    app = create_app(backend=assemble(settings), port=settings.port, static_dir=dist)
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=settings.port,
        proxy_headers=False,
        server_header=False,
        access_log=False,
    )


def open_dashboard(url, browser):
    subprocess.run(
        ["systemctl", "--user", "start", "lmdash.service"], check=True, timeout=35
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
    parser = argparse.ArgumentParser(description=__doc__)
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
