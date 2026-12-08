"""Small Win32 tray adapter. No console, HTTP controls, or second instance IPC."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W

from .windows_process import _bind, _check, _error, _LOAD_LIBRARY_SEARCH_SYSTEM32


WM_CLOSE, WM_ENDSESSION, WM_COMMAND, WM_TIMER = 0x10, 0x16, 0x111, 0x113
_TRAY_MESSAGE = 0x8001  # WM_APP + 1
_OPEN_MENU, _DBLCLICK, _KEYSELECT = (0x007B, 0x0203, 0x0401)
OPEN_ID, QUIT_ID = 1, 2
_NIM_ADD, _NIM_MODIFY, _NIM_DELETE, _NIM_SETVERSION = 0, 1, 2, 4
_ICON_FLAGS = 0x1 | 0x2 | 0x4 | 0x80  # NIF_MESSAGE, ICON, TIP, SHOWTIP


class _NotifyIcon(C.Structure):
    _fields_ = [('size', W.DWORD), ('window', W.HWND), ('id', W.UINT), ('flags', W.UINT),
                ('message', W.UINT), ('icon', W.HICON), ('tip', W.WCHAR * 128),
                ('state', W.DWORD), ('state_mask', W.DWORD), ('info', W.WCHAR * 256),
                ('version', W.UINT), ('info_title', W.WCHAR * 64), ('info_flags', W.DWORD),
                ('guid', W.BYTE * 16), ('balloon_icon', W.HICON)]


def _tray_action(message, wparam, stop, open_page):
    command = (wparam & 0xFFFF) if message == WM_COMMAND else 0
    if message == WM_CLOSE or (message == WM_ENDSESSION and wparam) or command == QUIT_ID:
        stop()
    elif command == OPEN_ID:
        open_page()
    else:
        return False
    return True


class WindowsTray:
    def __init__(self, class_name, url):
        self.class_name, self.url = class_name, url
        self.hwnd = None
        self.added = self.versioned = False
        winfunctype = C.WINFUNCTYPE
        wndproc = winfunctype(C.c_ssize_t, W.HWND, W.UINT, C.c_size_t, C.c_ssize_t)

        class WindowClass(C.Structure):
            _fields_ = [('style', W.UINT), ('proc', wndproc), ('class_extra', C.c_int),
                        ('window_extra', C.c_int), ('instance', W.HINSTANCE), ('icon', W.HICON),
                        ('cursor', W.HANDLE), ('background', W.HBRUSH), ('menu', W.LPCWSTR),
                        ('name', W.LPCWSTR)]

        self._wndproc, self._class = wndproc, WindowClass
        kernel, user, shell, ole = (C.WinDLL(dll, use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
                                    for dll in ('kernel32', 'user32', 'shell32', 'ole32'))
        for dll, name, result, *args in (
            (kernel, 'GetModuleHandleW', W.HMODULE, W.LPCWSTR),
            (kernel, 'CreateMutexW', W.HANDLE, C.c_void_p, W.BOOL, W.LPCWSTR),
            (kernel, 'CloseHandle', W.BOOL, W.HANDLE),
            (user, 'MessageBoxW', C.c_int, W.HWND, W.LPCWSTR, W.LPCWSTR, W.UINT),
            (user, 'RegisterWindowMessageW', W.UINT, W.LPCWSTR),
            (user, 'RegisterClassW', W.ATOM, C.POINTER(WindowClass)),
            (user, 'UnregisterClassW', W.BOOL, W.LPCWSTR, W.HINSTANCE),
            (user, 'CreateWindowExW', W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, *(C.c_int,) * 4,
             W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p),
            (user, 'DefWindowProcW', C.c_ssize_t, W.HWND, W.UINT, C.c_size_t, C.c_ssize_t),
            (user, 'DestroyWindow', W.BOOL, W.HWND),
            (user, 'PostQuitMessage', None, C.c_int),
            (user, 'LoadIconW', W.HICON, W.HINSTANCE, C.c_void_p),
            (user, 'GetMessageW', W.BOOL, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT),
            (user, 'DispatchMessageW', C.c_ssize_t, C.POINTER(W.MSG)),
            (user, 'SetTimer', C.c_size_t, W.HWND, C.c_size_t, W.UINT, C.c_void_p),
            (user, 'KillTimer', W.BOOL, W.HWND, C.c_size_t),
            (user, 'CreatePopupMenu', W.HMENU),
            (user, 'AppendMenuW', W.BOOL, W.HMENU, W.UINT, C.c_size_t, W.LPCWSTR),
            (user, 'DestroyMenu', W.BOOL, W.HMENU),
            (user, 'GetCursorPos', W.BOOL, C.POINTER(W.POINT)),
            (user, 'SetForegroundWindow', W.BOOL, W.HWND),
            (user, 'TrackPopupMenu', W.BOOL, W.HMENU, W.UINT, C.c_int, C.c_int, C.c_int, W.HWND, C.c_void_p),
            (user, 'PostMessageW', W.BOOL, W.HWND, W.UINT, C.c_size_t, C.c_ssize_t),
            (shell, 'Shell_NotifyIconW', W.BOOL, W.DWORD, C.POINTER(_NotifyIcon)),
            (shell, 'ShellExecuteW', W.HINSTANCE, W.HWND, W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_int),
            (ole, 'CoInitializeEx', C.c_int32, C.c_void_p, W.DWORD),
            (ole, 'CoUninitialize', None),
        ):
            setattr(self, name, _bind(dll, name, result, *args))

    @contextmanager
    def unique(self, name):
        # Named-mutex existence, not ownership or a check-then-create race.
        C.set_last_error(0)
        handle = self.CreateMutexW(None, False, name)
        code = C.get_last_error()
        if not handle:
            if code == 5:  # Existing object held by another user may deny access.
                yield False
                return
            raise _error('CreateMutexW', code)
        if code == 183:  # ERROR_ALREADY_EXISTS
            self.CloseHandle(handle)
            yield False
            return
        # Match the installer: no explicit close on an accepted reservation.
        # Even after the tray and server exit, frozen Python/DLL mappings can
        # still prevent replacement. Windows releases the handle at teardown.
        yield True

    def alert(self, text):
        self.MessageBoxW(None, text, 'LMDash', 0x30)  # MB_ICONWARNING | MB_OK

    def browser(self):
        if (self.ShellExecuteW(self.hwnd, 'open', self.url, None, None, 1) or 0) <= 32:
            raise OSError('Windows could not open the default browser')

    def _icon(self, hwnd):
        data = _NotifyIcon(size=C.sizeof(_NotifyIcon), window=hwnd, id=1)
        data.icon, data.message, data.tip = self._image, _TRAY_MESSAGE, 'LMDash'
        return data

    def _add_icon(self, hwnd):
        data = self._icon(hwnd)
        data.flags = _ICON_FLAGS
        self.added = bool(self.Shell_NotifyIconW(_NIM_ADD, C.byref(data)))
        if self.added:
            data.version = 4
            self.versioned = bool(self.Shell_NotifyIconW(_NIM_SETVERSION, C.byref(data)))

    def notify(self, text):
        # A non-modal notification leaves Open/WM_CLOSE and the HTTP server usable.
        if self.added:
            data = self._icon(self.hwnd)
            data.flags = 0x10  # NIF_INFO
            data.info, data.info_title, data.info_flags = text, 'LMDash', 2  # NIIF_WARNING
            self.Shell_NotifyIconW(_NIM_MODIFY, C.byref(data))

    def _menu(self, hwnd):
        menu = _check(self.CreatePopupMenu(), 'CreatePopupMenu')
        try:
            _check(self.AppendMenuW(menu, 0, OPEN_ID, 'Open LMDash'), 'AppendMenuW')
            _check(self.AppendMenuW(menu, 0, QUIT_ID, 'Quit LMDash'), 'AppendMenuW')
            point = W.POINT()
            _check(self.GetCursorPos(C.byref(point)), 'GetCursorPos')
            self.SetForegroundWindow(hwnd)
            command = self.TrackPopupMenu(menu, 0x102, point.x, point.y, 0, hwnd, None)
            self.PostMessageW(hwnd, 0, 0, 0)  # Shell menu dismissal needs WM_NULL.
            return command
        finally:
            self.DestroyMenu(menu)

    def run(self, poll, stop, open_page):
        instance = _check(self.GetModuleHandleW(None), 'GetModuleHandleW')
        self._image = _check(self.LoadIconW(None, 32512), 'LoadIconW')  # stock application icon
        taskbar_created = _check(self.RegisterWindowMessageW('TaskbarCreated'), 'RegisterWindowMessageW')
        handler_failed = False

        @self._wndproc
        def handler(hwnd, message, wparam, lparam):
            nonlocal handler_failed
            try:
                if _tray_action(message, wparam, stop, open_page):
                    return 0
                if message == WM_TIMER:
                    if poll():
                        self.PostQuitMessage(0)
                    elif not self.added:
                        self._add_icon(hwnd)
                    return 0
                if message == taskbar_created:
                    self._add_icon(hwnd)  # Explorer restarted; re-register the icon.
                    return 0
                if message == _TRAY_MESSAGE:
                    event = lparam & 0xFFFF
                    if event == (_OPEN_MENU if self.versioned else 0x0205):  # WM_RBUTTONUP fallback
                        _tray_action(WM_COMMAND, self._menu(hwnd), stop, open_page)
                    elif event in (_DBLCLICK, _KEYSELECT):
                        open_page()
                    return 0
            except Exception:
                handler_failed = True
                stop()
                self.PostQuitMessage(1)
                return 0
            return self.DefWindowProcW(hwnd, message, wparam, lparam)

        # ShellExecute expects an STA on this thread if shell extensions use COM.
        if self.CoInitializeEx(None, 0x2 | 0x4) < 0:
            raise OSError('Could not initialize the Windows shell')
        try:
            window_class = self._class(proc=handler, instance=instance, name=self.class_name)
            _check(self.RegisterClassW(C.byref(window_class)), 'RegisterClassW')
            try:
                # Hidden top-level (not message-only) so Explorer's broadcast arrives.
                self.hwnd = hwnd = _check(self.CreateWindowExW(0, self.class_name, 'LMDash', 0, 0, 0, 0, 0,
                                                              None, None, instance, None), 'CreateWindowExW')
                try:
                    self._add_icon(hwnd)
                    _check(self.SetTimer(hwnd, 1, 100, None), 'SetTimer')
                    msg = W.MSG()
                    while (result := self.GetMessageW(C.byref(msg), None, 0, 0)) > 0:
                        self.DispatchMessageW(C.byref(msg))
                    if result < 0 or handler_failed:
                        raise OSError('The LMDash tray could not process Windows messages')
                finally:
                    self.KillTimer(hwnd, 1)
                    self.Shell_NotifyIconW(_NIM_DELETE, C.byref(self._icon(hwnd)))
                    self.DestroyWindow(hwnd)
                    self.hwnd = None
            finally:
                self.UnregisterClassW(self.class_name, instance)
        finally:
            self.CoUninitialize()
