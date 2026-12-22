"""桌面遮罩用到的 Win32 API（ctypes）。只在 Windows 上导入。"""
from __future__ import annotations

import ctypes
from contextlib import contextmanager
import os
from ctypes import wintypes as W

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
MSG = W.MSG
ULONG_PTR = ctypes.c_size_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, W.WPARAM, W.LPARAM)
WINEVENTPROC = ctypes.WINFUNCTYPE(None, W.HANDLE, W.DWORD, W.HWND, W.LONG, W.LONG, W.DWORD, W.DWORD)

WH_KEYBOARD_LL, WH_MOUSE_LL = 13, 14
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEWHEEL, WM_XBUTTONDOWN, WM_MOUSEHWHEEL = (
    0x0201, 0x0204, 0x0207, 0x020A, 0x020B, 0x020E,
)
WM_QUIT, WM_APP, WM_HOTKEY, WM_TIMER = 0x0012, 0x8000, 0x0312, 0x0113
MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x2, 0x4, 0x4000
EVENT_SYSTEM_FOREGROUND, WINEVENT_OUTOFCONTEXT, WINEVENT_SKIPOWNPROCESS = 0x3, 0x0, 0x2
LLKHF_INJECTED = 0x10
INPUT_KEYBOARD, KEYEVENTF_KEYUP = 1, 0x0002

VK_SHIFT, VK_CONTROL, VK_MENU, VK_ESCAPE, VK_SPACE = 0x10, 0x11, 0x12, 0x1B, 0x20
VK_LSHIFT, VK_RSHIFT, VK_LCONTROL, VK_RCONTROL, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN = (
    0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C,
)
VK_MASK = 0xE8  # 未分配的虚拟键：插一个"别的键"进去，系统就不会把单独的 Ctrl+Shift 当成切换输入法
MAGIC = 0x4C54_5241  # 自己注入的按键带这个 dwExtraInfo，钩子据此忽略

GWL_EXSTYLE = -20
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED, WS_EX_NOACTIVATE = (
    0x8, 0x20, 0x80, 0x80000, 0x08000000,
)
HWND_TOPMOST = W.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", W.DWORD), ("scanCode", W.DWORD), ("flags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD),
                ("time", W.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", W.WORD), ("wScan", W.WORD), ("dwFlags", W.DWORD), ("time", W.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", W.DWORD), ("u", _INPUTUNION)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD)]


def _sig(fn, restype, *argtypes):
    fn.restype, fn.argtypes = restype, list(argtypes)
    return fn


SetWindowsHookExW = _sig(user32.SetWindowsHookExW, W.HHOOK, ctypes.c_int, HOOKPROC, W.HINSTANCE, W.DWORD)
UnhookWindowsHookEx = _sig(user32.UnhookWindowsHookEx, W.BOOL, W.HHOOK)
CallNextHookEx = _sig(user32.CallNextHookEx, LRESULT, W.HHOOK, ctypes.c_int, W.WPARAM, W.LPARAM)
GetMessageW = _sig(user32.GetMessageW, W.BOOL, ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
PostThreadMessageW = _sig(user32.PostThreadMessageW, W.BOOL, W.DWORD, W.UINT, W.WPARAM, W.LPARAM)
SendInput = _sig(user32.SendInput, W.UINT, W.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
RegisterHotKey = _sig(user32.RegisterHotKey, W.BOOL, W.HWND, ctypes.c_int, W.UINT, W.UINT)
UnregisterHotKey = _sig(user32.UnregisterHotKey, W.BOOL, W.HWND, ctypes.c_int)
SetTimer = _sig(user32.SetTimer, ctypes.c_size_t, W.HWND, ctypes.c_size_t, W.UINT, ctypes.c_void_p)
KillTimer = _sig(user32.KillTimer, W.BOOL, W.HWND, ctypes.c_size_t)
TranslateMessage = _sig(user32.TranslateMessage, W.BOOL, ctypes.POINTER(W.MSG))
DispatchMessageW = _sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(W.MSG))
SetWinEventHook = _sig(user32.SetWinEventHook, W.HANDLE, W.DWORD, W.DWORD, W.HMODULE, WINEVENTPROC, W.DWORD,
                       W.DWORD, W.DWORD)
UnhookWinEvent = _sig(user32.UnhookWinEvent, W.BOOL, W.HANDLE)
SetForegroundWindow = _sig(user32.SetForegroundWindow, W.BOOL, W.HWND)
GetForegroundWindow = _sig(user32.GetForegroundWindow, W.HWND)
GetWindowThreadProcessId = _sig(user32.GetWindowThreadProcessId, W.DWORD, W.HWND, ctypes.POINTER(W.DWORD))
GetCursorPos = _sig(user32.GetCursorPos, W.BOOL, ctypes.POINTER(W.POINT))
MonitorFromPoint = _sig(user32.MonitorFromPoint, W.HMONITOR, W.POINT, W.DWORD)
GetMonitorInfoW = _sig(user32.GetMonitorInfoW, W.BOOL, W.HMONITOR, ctypes.POINTER(MONITORINFO))
GetParent = _sig(user32.GetParent, W.HWND, W.HWND)
GetWindowLongPtrW = _sig(user32.GetWindowLongPtrW, ctypes.c_ssize_t, W.HWND, ctypes.c_int)
SetWindowLongPtrW = _sig(user32.SetWindowLongPtrW, ctypes.c_ssize_t, W.HWND, ctypes.c_int, ctypes.c_ssize_t)
SetWindowPos = _sig(user32.SetWindowPos, W.BOOL, W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, W.UINT)
GetModuleHandleW = _sig(kernel32.GetModuleHandleW, W.HMODULE, W.LPCWSTR)
GetCurrentThreadId = _sig(kernel32.GetCurrentThreadId, W.DWORD)
OpenProcess = _sig(kernel32.OpenProcess, W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
CloseHandle = _sig(kernel32.CloseHandle, W.BOOL, W.HANDLE)
QueryFullProcessImageNameW = _sig(kernel32.QueryFullProcessImageNameW, W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR,
                                  ctypes.POINTER(W.DWORD))


def set_dpi_aware() -> None:
    """按物理像素工作：截图、OCR 坐标、遮罩窗口坐标才对得上（高分屏缩放时尤其重要）。"""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        user32.SetProcessDPIAware()


def foreground_exe() -> str:
    """前台窗口所属进程的 exe 名（小写），取不到时返回空串。"""
    hwnd = GetForegroundWindow()
    if not hwnd:
        return ""
    pid = W.DWORD()
    GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = W.DWORD(len(buf))
        if not QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        CloseHandle(h)


def cursor_pos() -> tuple[int, int]:
    pt = W.POINT()
    GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def monitor_rect_at(x: int, y: int) -> tuple[int, int, int, int]:
    """包含 (x, y) 的显示器矩形 (left, top, right, bottom)，物理像素。"""
    mon = MonitorFromPoint(W.POINT(x, y), 2)  # MONITOR_DEFAULTTONEAREST
    info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    GetMonitorInfoW(mon, ctypes.byref(info))
    r = info.rcMonitor
    return r.left, r.top, r.right, r.bottom


def send_mask_key() -> None:
    """注入一次 VK_MASK 按下 + 抬起（带 MAGIC 标记）。"""
    arr = (INPUT * 2)()
    for i, flags in enumerate((0, KEYEVENTF_KEYUP)):
        arr[i].type = INPUT_KEYBOARD
        arr[i].ki = KEYBDINPUT(VK_MASK, 0, flags, 0, MAGIC)
    SendInput(2, arr, ctypes.sizeof(INPUT))


def make_overlay_window(hwnd: int) -> None:
    """鼠标穿透、不抢焦点、不进任务栏、置顶。"""
    style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    style |= WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST
    SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)


def place_topmost(hwnd: int, left: int, top: int, width: int, height: int) -> None:
    SetWindowPos(hwnd, HWND_TOPMOST, left, top, width, height, SWP_NOACTIVATE | SWP_SHOWWINDOW)


GetAsyncKeyState = _sig(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)


def key_down(vk: int) -> bool:
    return bool(GetAsyncKeyState(vk) & 0x8000)


def modifiers_down() -> tuple[bool, bool, bool, bool]:
    """(Ctrl, Shift, Alt, Win) 此刻是否按着。在低级键盘钩子里调用时，反映的是当前这个键之前的状态。"""
    down = lambda vk: bool(GetAsyncKeyState(vk) & 0x8000)  # noqa: E731
    return down(VK_CONTROL), down(VK_SHIFT), down(VK_MENU), down(VK_LWIN) or down(VK_RWIN)


def give_back_focus(own: int, before: int) -> None:
    """Tk 第一次显示窗口时会抢走键盘焦点（服务启动时用户可能正在打字）：还给原来的窗口。"""
    if before and before != own and GetForegroundWindow() == own:
        SetForegroundWindow(before)


def flush_screen() -> None:
    """等窗口的变化真正合成到屏幕上。"""
    try:
        ctypes.WinDLL("dwmapi").DwmFlush()
    except (AttributeError, OSError):
        pass


@contextmanager
def priority_boost():
    """这一两秒里提高进程优先级：电脑忙的时候，后台程序会被排到后面。"""
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = W.HANDLE
    k32.SetPriorityClass.argtypes = [W.HANDLE, W.DWORD]
    me = k32.GetCurrentProcess()
    k32.SetPriorityClass(me, 0x8000)  # ABOVE_NORMAL_PRIORITY_CLASS
    try:
        yield
    finally:
        k32.SetPriorityClass(me, 0x20)  # NORMAL_PRIORITY_CLASS
