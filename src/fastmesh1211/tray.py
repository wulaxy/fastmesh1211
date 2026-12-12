"""Native Win32 system-tray icon via ctypes (no extra dependency).

Runs its own message-loop thread; menu actions are delivered to the
GUI through a queue so tkinter stays single-threaded.

Right-click shows an owner-drawn native menu: background and text
colours are painted explicitly in both normal and selected states,
because classic MF_STRING menus rendered blank text under the
Windows 11 dark theme on the real desktop.
"""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
from ctypes import wintypes
from pathlib import Path

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_TRAY_CALLBACK = 0x8001  # WM_APP + 1
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

MF_OWNERDRAW = 0x00000100
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
WM_MEASUREITEM = 0x002C
WM_DRAWITEM = 0x002B
ODS_SELECTED = 0x0001
# Explicit menu colours (COLORREF 0x00BBGGRR): dark text on white,
# dark text on light blue when selected. Never theme-dependent.
MENU_BG = 0x00FFFFFF
MENU_FG = 0x001A2B0F
MENU_ACTIVE_BG = 0x00FFF6EF
MENU_ACTIVE_FG = 0x00EB6325

ID_OPEN = 1001
ID_TOGGLE = 1002
ID_EXIT = 1003
ID_RESUME = 1004


# Handle types missing from ctypes.wintypes on non-Windows.
for _name in ("HWND", "HICON", "HCURSOR", "HBRUSH", "HINSTANCE"):
    if not hasattr(wintypes, _name):
        setattr(wintypes, _name, ctypes.c_void_p)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class _NOTIFYICONDATAW(ctypes.Structure):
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
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


# WINFUNCTYPE only exists on Windows; fall back so the module stays
# importable on Linux (unit tests, OpenAPI generation).
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_WNDPROC = _FUNCTYPE(
    ctypes.c_longlong, wintypes.HWND, wintypes.UINT,
    wintypes.WPARAM, wintypes.LPARAM)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HCURSOR),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _MEASUREITEMSTRUCT(ctypes.Structure):
    _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT),
                ("itemID", wintypes.UINT), ("itemWidth", wintypes.UINT),
                ("itemHeight", wintypes.UINT), ("itemData", ctypes.c_void_p)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _DRAWITEMSTRUCT(ctypes.Structure):
    _fields_ = [("CtlType", wintypes.UINT), ("CtlID", wintypes.UINT),
                ("itemID", wintypes.UINT), ("itemAction", wintypes.UINT),
                ("itemState", wintypes.UINT), ("hwndItem", wintypes.HWND),
                ("hDC", ctypes.c_void_p), ("rcItem", _RECT),
                ("itemData", ctypes.c_void_p)]


class TrayIcon:
    """Tray icon with right-click menu: 打开主窗口 / 启动·停止服务 /
    退出, plus 让 Agent 继续 while the user-takeover lock is active
    (the resume fallback when the bubble is hidden in settings).

    ``events`` receives "open" / "toggle" / "exit" / "resume".
    ``is_running`` / ``is_locked`` are called when the menu opens.
    """

    def __init__(self, icon: Path | None, tooltip: str, is_running,
                 is_locked=None):
        self.events: queue.Queue[str] = queue.Queue()
        self._icon_path = icon
        self._tooltip = tooltip
        self._is_running = is_running
        self._is_locked = is_locked or (lambda: False)
        self._thread: threading.Thread | None = None
        self._hwnd = None
        self._hicon = None
        self._ready = threading.Event()
        self._wndproc = None  # keep callback referenced

    # ------------------------------------------------------------ lifecycle
    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        self._thread = threading.Thread(
            target=self._run, name="fastmesh-tray", daemon=True)
        self._thread.start()
        return self._ready.wait(timeout=5)

    def stop(self) -> None:
        if self._hwnd:
            ctypes.windll.user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self._thread:
            self._thread.join(timeout=3)

    def notify(self, title: str, text: str) -> None:
        if not self._hwnd:
            return
        data = self._data(NIF_INFO)
        data.szInfoTitle = title[:63]
        data.szInfo = text[:255]
        data.dwInfoFlags = NIIF_INFO
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    # -------------------------------------------------------------- internals
    def _data(self, flags: int) -> _NOTIFYICONDATAW:
        data = _NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = flags
        data.uCallbackMessage = WM_TRAY_CALLBACK
        data.hIcon = self._hicon
        data.szTip = self._tooltip[:127]
        return data

    def _add_icon(self) -> None:
        data = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data))

    def _load_icon(self):
        user32 = ctypes.windll.user32
        if self._icon_path and Path(self._icon_path).is_file():
            handle = user32.LoadImageW(
                None, str(self._icon_path), IMAGE_ICON, 0, 0,
                LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if handle:
                return handle
        return user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))

    def _menu_items(self) -> list[tuple[int, str]]:
        try:
            running = bool(self._is_running())
        except Exception:
            running = False
        items = [(ID_OPEN, "打开主窗口"),
                 (ID_TOGGLE, "停止服务" if running else "启动服务")]
        try:
            locked = bool(self._is_locked())
        except Exception:
            locked = False
        if locked:
            items.append((ID_RESUME, "让 Agent 继续"))
        items.append((ID_EXIT, "退出"))
        return items

    def _show_menu(self) -> None:
        user32 = ctypes.windll.user32
        self._labels = dict(self._menu_items())
        menu = user32.CreatePopupMenu()
        for cmd, _label in self._menu_items():
            user32.AppendMenuW(menu, MF_OWNERDRAW, cmd, None)
            if cmd == ID_TOGGLE:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self._hwnd)
        cmd = user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
            point.x, point.y, 0, self._hwnd, None)
        user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        action = {ID_OPEN: "open", ID_TOGGLE: "toggle",
                  ID_EXIT: "exit", ID_RESUME: "resume"}.get(cmd)
        if action:
            self.events.put(action)

    def _draw_menu_item(self, lparam) -> None:
        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        item = ctypes.cast(lparam, ctypes.POINTER(_DRAWITEMSTRUCT)).contents
        label = getattr(self, "_labels", {}).get(item.itemID, "")
        selected = bool(item.itemState & ODS_SELECTED)
        brush = gdi32.CreateSolidBrush(
            MENU_ACTIVE_BG if selected else MENU_BG)
        user32.FillRect(item.hDC, ctypes.byref(item.rcItem), brush)
        gdi32.DeleteObject(brush)
        gdi32.SetBkMode(item.hDC, 1)  # TRANSPARENT
        gdi32.SetTextColor(
            item.hDC, MENU_ACTIVE_FG if selected else MENU_FG)
        rect = _RECT(item.rcItem.left + 16, item.rcItem.top,
                     item.rcItem.right - 8, item.rcItem.bottom)
        # DT_LEFT | DT_VCENTER | DT_SINGLELINE
        user32.DrawTextW(item.hDC, label, -1, ctypes.byref(rect), 0x0024)

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_MEASUREITEM:
                item = ctypes.cast(
                    lparam, ctypes.POINTER(_MEASUREITEMSTRUCT)).contents
                item.itemWidth = 180
                item.itemHeight = 32
                return 1
            if msg == WM_DRAWITEM:
                self._draw_menu_item(lparam)
                return 1
            if msg == WM_TRAY_CALLBACK:
                if lparam in (WM_LBUTTONDBLCLK, WM_LBUTTONUP):
                    self.events.put("open")
                elif lparam == WM_RBUTTONUP:
                    self._show_menu()
                return 0
            if msg == taskbar_created:
                self._add_icon()
                return 0
            if msg == WM_CLOSE:
                data = self._data(0)
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data))
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc = _WNDPROC(wndproc)
        hinstance = kernel32.GetModuleHandleW(None)
        class_name = "FastMesh1211TrayWindow"
        wc = _WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinstance
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))
        self._hwnd = user32.CreateWindowExW(
            0, class_name, "FastMesh1211", 0, 0, 0, 0, 0,
            None, None, hinstance, None)
        if not self._hwnd:
            self._ready.set()
            return
        self._hicon = self._load_icon()
        self._add_icon()
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
