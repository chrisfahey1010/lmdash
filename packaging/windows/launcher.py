"""Entry point for the windowed, one-directory Windows package."""
from pathlib import Path
import socket
import sys
from threading import Event, Thread


HOST = '127.0.0.1'
PORT = 7878
URL = f'http://{HOST}:{PORT}/'
GATE_MUTEX = r'Global\LMDash.Windows.PackageGate.v1'
RUNNING_MUTEX = r'Global\LMDash.Windows.Running.v1'
TRAY_CLASS = 'LMDash.Windows.Tray.v1'
_EXCLUSIVE = 1
_LOG = r'%LOCALAPPDATA%\LMDash\Profile\logs\dashboard.log'
_BROWSER_ERROR = f'Could not open your browser. Open {URL} manually. Log: {_LOG}'
_DASHBOARD_ERROR = f'The installed dashboard could not run. Check {_LOG}, or reinstall LMDash.'
_TRAY_ERROR = 'The LMDash tray could not open. Restart Windows Explorer and reopen LMDash.'


class LauncherError(RuntimeError):
    """Fixed, user-facing launcher error (never wrap arbitrary exception text)."""


def reserve_listener():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        listener.setsockopt(socket.SOL_SOCKET, getattr(socket, 'SO_EXCLUSIVEADDRUSE'), _EXCLUSIVE)
        listener.bind((HOST, PORT))
        return listener
    except OSError:
        listener.close()
        raise LauncherError('Cannot use 127.0.0.1:7878. Close the app using that port and reopen LMDash.') from None
    except BaseException:
        listener.close()
        raise


def bundle_ui() -> Path:
    bundle = Path(getattr(sys, '_MEIPASS', ''))
    dist = bundle / 'web/dist'
    if not bundle.is_absolute() or not (dist / 'index.html').is_file():
        raise LauncherError('The installed dashboard files are missing. Please reinstall LMDash.')
    return dist


def run_session(desktop, listener, serve, log):
    ready, stopping, done = Event(), Event(), Event()
    opened, failed = False, False

    def open_page():
        if ready.is_set() and not (stopping.is_set() or done.is_set()):
            try:
                desktop.browser()
            except OSError:
                log('browser_failed')
                desktop.notify(_BROWSER_ERROR)

    def poll():
        nonlocal opened
        if done.is_set():
            return True
        if not opened and ready.is_set():
            opened = True
            log('dashboard_ready')
            open_page()
        return False

    def worker():
        nonlocal failed
        try:
            serve(listener, ready, stopping)
            failed = not stopping.is_set()
        except (Exception, SystemExit):
            failed = True
        finally:
            try:
                log('dashboard_failed' if failed else 'dashboard_stopped')
            finally:
                done.set()

    thread = Thread(target=worker, daemon=False, name='lmdash-dashboard')
    thread.start()
    try:
        desktop.run(poll, stopping.set, open_page)
    except OSError:
        log('tray_failed')
        raise LauncherError(_TRAY_ERROR) from None
    finally:
        stopping.set()
        thread.join()
    if failed:
        raise LauncherError(_DASHBOARD_ERROR)


def launch(desktop, reserve, locate_ui, open_profile, serve):
    with desktop.unique(GATE_MUTEX) as gate:
        if not gate:
            raise LauncherError('LMDash is already running, or its installer is open. '
                                'Use the existing LMDash tray icon, or finish setup before opening it again.')
        with desktop.unique(RUNNING_MUTEX) as running:
            if not running:
                raise LauncherError('LMDash is already running. Use the existing LMDash tray icon.')
            with reserve() as listener:
                ui = locate_ui()
                with open_profile() as profile:
                    run_session(desktop, listener,
                                lambda sock, ready, stopping: serve(profile, ui, sock, ready, stopping),
                                profile.log_launcher_event)


def serve_socket(app, listener, ready, stopping, close_admission):
    import asyncio
    import uvicorn

    class TrayServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if (self.started and all(server.is_serving() for server in self.servers)
                    and not stopping.is_set()):
                ready.set()

        async def on_tick(self, counter):
            if stopping.is_set():
                self.should_exit = True
            return await super().on_tick(counter)

        async def shutdown(self, sockets=None):
            # No new Start/downloads while Uvicorn drains in-flight requests.
            close_admission()
            await super().shutdown(sockets=sockets)

    server = TrayServer(uvicorn.Config(app, workers=1, loop='asyncio', http='h11', ws='none',
                                      lifespan='on', proxy_headers=False, server_header=False,
                                      access_log=False, log_config={
                                          'version': 1, 'disable_existing_loggers': False,
                                          'handlers': {'discard': {'class': 'logging.NullHandler'}},
                                          'loggers': {'uvicorn': {'handlers': ['discard'], 'propagate': False}},
                                      }))
    # Force a Selector loop on Windows, avoiding Proactor/IOCP registration of
    # pre-bound/shared sockets. One worker: Uvicorn takes this exact socket,
    # not socket.share()/fromshare(), and performs listen() itself.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(server.serve(sockets=[listener]))


def serve_installed(profile, ui, listener, ready, stopping, *, server=serve_socket):
    # Collect and load the native Pydantic wheel from the bundle, even after
    # clearing PyInstaller's inherited SetDllDirectoryW override.
    import pydantic_core._pydantic_core  # noqa: F401

    from lmdash.api import create_app
    from lmdash.windows_runtime import _finish_run, assemble_windows

    settings, backend = assemble_windows(profile, PORT, installed=True)
    runs, stores = backend.runs, backend.setup.asset_stores()

    def close_admission():
        runs.begin_shutdown()
        for assets in stores:
            assets.begin_shutdown()

    try:
        app = create_app(backend=backend, port=settings.port, static_dir=ui, setup=backend.setup)
        server(app, listener, ready, stopping, close_admission)
    finally:
        _finish_run(runs, *stores)


def show_tray_startup_error(message):
    # This error path must not depend on a successfully initialized tray.
    import ctypes as C
    from ctypes import wintypes as W

    box = C.WinDLL('user32.dll', winmode=0x00000800).MessageBoxW  # LOAD_LIBRARY_SEARCH_SYSTEM32
    box.argtypes, box.restype = (W.HWND, W.LPCWSTR, W.LPCWSTR, W.UINT), C.c_int
    box(None, message, 'LMDash', 0x30)  # MB_ICONWARNING | MB_OK


def main():
    try:
        from lmdash.windows_process import prepare_frozen_launcher
        from lmdash.windows_profile import open_profile
        from lmdash.windows_tray import WindowsTray

        desktop = WindowsTray(TRAY_CLASS, URL)
    except Exception:
        show_tray_startup_error(_TRAY_ERROR)
        return 1

    def locate_ui():
        ui = bundle_ui()
        prepare_frozen_launcher()
        return ui

    try:
        launch(desktop, reserve_listener, locate_ui, open_profile, serve_installed)
    except LauncherError as exc:
        desktop.alert(str(exc))
        return 1
    except Exception:
        desktop.alert('The installed LMDash dashboard could not start. Check the profile permissions in '
                      r'%LOCALAPPDATA%\LMDash\Profile, or reinstall the app and try again.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
