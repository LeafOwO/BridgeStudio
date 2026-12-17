"""Windows notification-area icon for a headless/background Studio server.

The icon gives a pure-background instance (for example `Bridge Studio.exe --start`)
a visible entry again: click it to open the panel in the default browser, or
right-click for the menu (open panel / open program folder / stop the service).
Standard library + Win32 via ctypes only; no new dependencies.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_TIMER = 0x0113
WM_NULL = 0x0000
RETRY_TIMER_ID = 1
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
NIN_SELECT = 0x0400
NIN_KEYSELECT = 0x0401

NIM_ADD = 0x0000
NIM_MODIFY = 0x0001
NIM_DELETE = 0x0002
NIF_MESSAGE = 0x0001
NIF_ICON = 0x0002
NIF_TIP = 0x0004
NIF_INFO = 0x0010
NIIF_INFO = 0x0001

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
IDI_APPLICATION = 32512

ID_OPEN_PANEL = 1
ID_OPEN_FOLDER = 2
ID_EXIT = 3

_MENU_OPEN = "打开 Bridge Studio 面板"
_MENU_FOLDER = "打开程序所在目录"
_MENU_EXIT = "退出后台服务"


def supported() -> bool:
    return IS_WINDOWS


def wanted(flag: bool = False, environ: dict | None = None) -> bool:
    env = os.environ if environ is None else environ
    return bool(flag) or str(env.get("AGENT_BRIDGE_TRAY", "")).strip() == "1"


def panel_url(host: str | None, port: int) -> str:
    """Browser URL that reaches a panel bound to host/port from this machine."""
    raw = str(host or "").strip().lower()
    if raw in ("", "0.0.0.0", "::", "localhost", "127.0.0.1"):
        raw = "127.0.0.1"
    elif raw == "::1":
        raw = "[::1]"
    elif ":" in raw and not raw.startswith("["):
        raw = "[" + raw + "]"
    return f"http://{raw}:{int(port)}/"


def _load_windows_api():
    import ctypes
    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uTimeout", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.c_void_p]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.c_void_p]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT]
    user32.SetMenuDefaultItem.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT

    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    shell32.ExtractIconExW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON),
        ctypes.POINTER(wintypes.HICON), wintypes.UINT,
    ]
    shell32.ExtractIconExW.restype = wintypes.UINT

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HANDLE

    return {
        "ctypes": ctypes, "wintypes": wintypes, "user32": user32, "shell32": shell32,
        "kernel32": kernel32, "WNDPROC": WNDPROC, "NOTIFYICONDATAW": NOTIFYICONDATAW,
    }


class TrayIcon:
    """Notification-area icon backed by a small hidden Win32 window and message loop."""

    MENU_OPEN = _MENU_OPEN
    MENU_FOLDER = _MENU_FOLDER
    MENU_EXIT = _MENU_EXIT

    def __init__(self, url: str, *, title: str = "Bridge Studio",
                 tooltip: str | None = None, root_dir: str | Path | None = None,
                 on_exit=None, opener=None):
        self.url = str(url)
        self.title = str(title)
        self.tooltip = (str(tooltip) if tooltip else f"{title} · 后台运行中")[:127]
        self.root_dir = Path(root_dir) if root_dir else None
        self.on_exit = on_exit
        self._opener = opener or self._default_open
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._api = None
        self._wndproc_cb = None
        self._class_name = ""
        self._hwnd = None
        self._hicon = None
        self._owned_icon = False
        self._hinst = None
        self._taskbar_created = 0
        self._icon_added = False
        self._balloon_shown = False
        self._last_open = -10.0
        self._last_menu = -10.0
        self._stopping = False
        self.ok = False
        self.error = ""

    def start(self, timeout: float = 3.0) -> bool:
        if not supported() or self._thread is not None:
            return self.ok
        self._thread = threading.Thread(target=self._run, name="bridge-tray", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self.stop(0.5)
            return False
        return self.ok

    def stop(self, timeout: float = 2.0) -> None:
        self._stopping = True
        hwnd = self._hwnd
        api = self._api
        if hwnd and api is not None:
            try:
                api["user32"].PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)

    @staticmethod
    def _default_open(target: str) -> None:
        try:
            if os.name == "nt":
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                webbrowser.open(target)
        except Exception:
            pass

    def open_panel(self) -> None:
        try:
            self._opener(self.url)
        except Exception:
            pass

    def open_folder(self) -> None:
        if self.root_dir is None:
            return
        try:
            self._opener(str(self.root_dir))
        except Exception:
            pass

    def request_exit(self) -> None:
        if self.on_exit is None:
            return
        try:
            self.on_exit()
        except Exception:
            pass

    def _open_panel_async(self) -> None:
        now = time.monotonic()
        if now - self._last_open < 0.8:
            return
        self._last_open = now
        threading.Thread(target=self.open_panel, name="bridge-tray-open", daemon=True).start()

    def _open_folder_async(self) -> None:
        threading.Thread(target=self.open_folder, name="bridge-tray-folder", daemon=True).start()

    def _exit_async(self) -> None:
        threading.Thread(target=self.request_exit, name="bridge-tray-exit", daemon=True).start()

    def _notify(self, icon_id: int, balloon: bool = False) -> bool:
        api = self._api
        if not api or not self._hwnd:
            return False
        nid_class = api["NOTIFYICONDATAW"]
        shell32 = api["shell32"]
        nid = nid_class()
        nid.cbSize = api["ctypes"].sizeof(nid_class)
        nid.hWnd = self._hwnd
        nid.uID = icon_id
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = self.tooltip
        ok = bool(shell32.Shell_NotifyIconW(NIM_ADD if not self._icon_added else NIM_MODIFY,
                                            api["ctypes"].byref(nid)))
        if not ok:
            self._icon_added = False
            return False
        self._icon_added = True
        if balloon and not self._balloon_shown:
            info = nid_class()
            info.cbSize = api["ctypes"].sizeof(nid_class)
            info.hWnd = self._hwnd
            info.uID = icon_id
            info.uFlags = NIF_INFO
            info.szInfo = (self.tooltip if self.tooltip else self.title)[:255]
            info.szInfoTitle = self.title[:63]
            info.dwInfoFlags = NIIF_INFO
            info.uTimeout = 5000
            try:
                if shell32.Shell_NotifyIconW(NIM_MODIFY, api["ctypes"].byref(info)):
                    self._balloon_shown = True
            except Exception:
                pass
        return True

    def _remove_icon(self) -> None:
        api = self._api
        if not (api and self._hwnd and self._icon_added):
            return
        try:
            nid = api["NOTIFYICONDATAW"]()
            nid.cbSize = api["ctypes"].sizeof(api["NOTIFYICONDATAW"])
            nid.hWnd = self._hwnd
            nid.uID = 1
            api["shell32"].Shell_NotifyIconW(NIM_DELETE, api["ctypes"].byref(nid))
        except Exception:
            pass
        self._icon_added = False

    def _show_menu(self) -> None:
        api = self._api
        if not api or not self._hwnd:
            return
        now = time.monotonic()
        if now - self._last_menu < 0.3:
            return
        self._last_menu = now
        user32 = api["user32"]
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, ID_OPEN_PANEL, self.MENU_OPEN)
            if self.root_dir is not None:
                user32.AppendMenuW(menu, MF_STRING, ID_OPEN_FOLDER, self.MENU_FOLDER)
            if self.on_exit is not None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(menu, MF_STRING, ID_EXIT, self.MENU_EXIT)
            user32.SetMenuDefaultItem(menu, ID_OPEN_PANEL, 0)
            point = api["wintypes"].POINT()
            user32.GetCursorPos(api["ctypes"].byref(point))
            user32.SetForegroundWindow(self._hwnd)
            user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
                                  point.x, point.y, 0, self._hwnd, None)
            user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def _handle_command(self, command: int) -> bool:
        if command == ID_OPEN_PANEL:
            self._open_panel_async()
            return True
        if command == ID_OPEN_FOLDER:
            self._open_folder_async()
            return True
        if command == ID_EXIT:
            self._exit_async()
            return True
        return False

    def _wndproc(self, hwnd, message, wparam, lparam):
        api = self._api
        try:
            if message == WM_TRAY:
                event = int(lparam) & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK, NIN_SELECT, NIN_KEYSELECT):
                    self._open_panel_async()
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu()
                return 0
            if message == WM_COMMAND:
                if self._handle_command(int(wparam) & 0xFFFF):
                    return 0
            elif message == WM_CLOSE:
                self._remove_icon()
                if hwnd:
                    api["user32"].DestroyWindow(hwnd)
                return 0
            elif message == WM_DESTROY:
                api["user32"].PostQuitMessage(0)
                return 0
            elif message == WM_TIMER:
                if wparam == RETRY_TIMER_ID and not self._icon_added:
                    if self._notify(1, balloon=not self._balloon_shown):
                        api["user32"].KillTimer(hwnd, RETRY_TIMER_ID)
                return 0
            elif self._taskbar_created and message == self._taskbar_created:
                self._icon_added = False
                self._notify(1, balloon=False)
                return 0
        except Exception:
            pass
        return api["user32"].DefWindowProcW(hwnd, message, wparam, lparam)

    def _run(self) -> None:
        api = None
        try:
            api = _load_windows_api()
            self._api = api
            ctypes = api["ctypes"]
            wintypes = api["wintypes"]
            user32 = api["user32"]
            shell32 = api["shell32"]
            hinst = api["kernel32"].GetModuleHandleW(None)
            self._hinst = hinst
            self._class_name = f"BridgeStudioTray_{os.getpid()}_{int(time.time() * 1000)}"

            class WNDCLASSW(ctypes.Structure):
                _fields_ = [
                    ("style", wintypes.UINT),
                    ("lpfnWndProc", api["WNDPROC"]),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HANDLE),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR),
                ]

            self._wndproc_cb = api["WNDPROC"](self._wndproc)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_cb
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            if not user32.RegisterClassW(ctypes.byref(wc)):
                return
            hwnd = user32.CreateWindowExW(0, self._class_name, self.title, 0,
                                          0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                return
            self._hwnd = hwnd

            exe = (self.root_dir / "Bridge Studio.exe") if self.root_dir else None
            if exe is not None and exe.is_file():
                small = wintypes.HICON()
                try:
                    extracted = shell32.ExtractIconExW(str(exe), 0, None, ctypes.byref(small), 1)
                except Exception:
                    extracted = 0
                if extracted and small.value:
                    self._hicon = small.value
                    self._owned_icon = True
            if not self._hicon:
                self._hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            self._taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)
            if not self._notify(1, balloon=True):
                self.error = "Shell_NotifyIconW(NIM_ADD) failed"
                user32.SetTimer(hwnd, RETRY_TIMER_ID, 5000, None)
            else:
                self.error = ""
            self.ok = True
            self._ready.set()

            msg = wintypes.MSG()
            while not self._stopping:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.ok = False
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                if api is not None:
                    self._remove_icon()
                    if self._hwnd:
                        api["user32"].DestroyWindow(self._hwnd)
                    if self._owned_icon and self._hicon:
                        try:
                            api["user32"].DestroyIcon(self._hicon)
                        except Exception:
                            pass
                    if self._class_name and self._hinst:
                        api["user32"].UnregisterClassW(self._class_name, self._hinst)
            except Exception:
                pass
            self._hwnd = None
            self._hicon = None
            self._ready.set()
