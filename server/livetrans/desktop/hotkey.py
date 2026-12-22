"""全局快捷键：浏览器不在前台时，按住 Ctrl+Shift+Space 触发桌面遮罩。

用 RegisterHotKey 向系统注册热键，而不是低级键盘钩子：Python 写的低级钩子只要有一次响应慢了
（服务忙、GIL 被占），Windows 就会**悄悄把钩子卸掉**，之后按什么都收不到，也没有任何报错。

- 只在前台不是浏览器时注册；切到 Chrome / Edge 就注销，快捷键照旧交给扩展（切换整页翻译）。
  前台切换由 SetWinEventHook 通知（异步投递，不会被系统卸掉），另有每秒一次的兜底检查。
- 热键只报告"按下"；按下后每 30ms 查一次按键状态，Space / Ctrl / Shift 任一松开即为"松开"。
- 遮罩显示期间额外注册 Esc，并装一个鼠标钩子（点击、滚轮即关闭），关掉遮罩就撤掉。
"""
from __future__ import annotations

import threading
from typing import Callable

# 前台是这些程序时把快捷键留给浏览器扩展
BROWSERS = {"chrome.exe", "msedge.exe"}

HK_CHORD, HK_ESC = 1, 2
POLL_MS, SYNC_MS = 30, 1000


def should_grab(enabled: bool, foreground_exe: str) -> bool:
    """此刻要不要占用 Ctrl+Shift+Space。"""
    return enabled and foreground_exe not in BROWSERS


class HotkeyThread(threading.Thread):
    def __init__(self, enabled: Callable[[], bool], on_event: Callable[[str], None]):
        super().__init__(name="livetrans-hotkey", daemon=True)
        self.enabled, self.on_event = enabled, on_event
        self.thread_id = 0
        self.registered = False
        self.register_error = ""
        self._ready = threading.Event()

    def run(self) -> None:
        import ctypes

        from . import winapi as w

        self.w = w
        self.thread_id = w.GetCurrentThreadId()
        # 回调对象必须一直被引用，否则会被回收导致崩溃
        self._win_event_cb = w.WINEVENTPROC(lambda *_: self._sync())
        self._mouse_cb = w.HOOKPROC(self._mouse_proc)
        self._mouse_hook = None
        self._esc = False
        fg_hook = w.SetWinEventHook(w.EVENT_SYSTEM_FOREGROUND, w.EVENT_SYSTEM_FOREGROUND, None,
                                    self._win_event_cb, 0, 0, w.WINEVENT_OUTOFCONTEXT | w.WINEVENT_SKIPOWNPROCESS)
        sync_timer = w.SetTimer(None, 0, SYNC_MS, None)
        poll_timer = 0
        self._sync()
        self._ready.set()
        msg = w.MSG()
        while w.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            m = msg.message
            if m == w.WM_HOTKEY and msg.wParam == HK_CHORD:
                w.send_mask_key()  # 防止松开 Ctrl+Shift 时被当成"切换输入法"
                self.on_event("press")
                if not poll_timer:
                    poll_timer = w.SetTimer(None, 0, POLL_MS, None)
            elif m == w.WM_HOTKEY and msg.wParam == HK_ESC:
                self.on_event("escape")
            elif m == w.WM_TIMER and msg.wParam == poll_timer:
                ctrl, shift, _, _ = w.modifiers_down()
                if not (ctrl and shift and w.key_down(w.VK_SPACE)):
                    w.KillTimer(None, poll_timer)
                    poll_timer = 0
                    self.on_event("release")
            elif m == w.WM_TIMER and msg.wParam == sync_timer:
                self._sync()
            elif m == w.WM_APP + 1:
                self._watch(True)
            elif m == w.WM_APP + 2:
                self._watch(False)
            else:
                w.TranslateMessage(ctypes.byref(msg))
                w.DispatchMessageW(ctypes.byref(msg))
        self._watch(False)
        if self.registered:
            w.UnregisterHotKey(None, HK_CHORD)
        if fg_hook:
            w.UnhookWinEvent(fg_hook)

    def _sync(self) -> None:
        """按前台程序和设置，注册或注销 Ctrl+Shift+Space。"""
        w = self.w
        try:
            want = should_grab(bool(self.enabled()), w.foreground_exe())
        except Exception:  # noqa: BLE001
            return
        if want and not self.registered:
            mods = w.MOD_CONTROL | w.MOD_SHIFT | w.MOD_NOREPEAT
            if w.RegisterHotKey(None, HK_CHORD, mods, w.VK_SPACE):
                self.registered, self.register_error = True, ""
            elif not self.register_error:
                self.register_error = "Ctrl+Shift+Space 已被其他程序占用"
                print(f"[desktop] {self.register_error}")
        elif not want and self.registered:
            w.UnregisterHotKey(None, HK_CHORD)
            self.registered = False

    def _mouse_proc(self, n_code, wparam, lparam):
        w = self.w
        if n_code == 0 and wparam in (w.WM_LBUTTONDOWN, w.WM_RBUTTONDOWN, w.WM_MBUTTONDOWN, w.WM_XBUTTONDOWN,
                                      w.WM_MOUSEWHEEL, w.WM_MOUSEHWHEEL):
            self.on_event("mouse")
        return w.CallNextHookEx(None, n_code, wparam, lparam)

    def _watch(self, on: bool) -> None:
        w = self.w
        if on:
            if not self._esc:
                self._esc = bool(w.RegisterHotKey(None, HK_ESC, w.MOD_NOREPEAT, w.VK_ESCAPE))
            if not self._mouse_hook:
                self._mouse_hook = w.SetWindowsHookExW(w.WH_MOUSE_LL, self._mouse_cb, w.GetModuleHandleW(None), 0)
        else:
            if self._esc:
                w.UnregisterHotKey(None, HK_ESC)
                self._esc = False
            if self._mouse_hook:
                w.UnhookWindowsHookEx(self._mouse_hook)
                self._mouse_hook = None

    def _post(self, msg: int) -> None:
        self._ready.wait(2)
        if self.thread_id:
            self.w.PostThreadMessageW(self.thread_id, msg, 0, 0)

    def watch_mouse(self, on: bool) -> None:
        """遮罩显示期间：Esc 和鼠标点击 / 滚轮用来关闭遮罩。"""
        from . import winapi as w

        self.w = w
        self._post(w.WM_APP + 1 if on else w.WM_APP + 2)

    def stop(self) -> None:
        from . import winapi as w

        self.w = w
        self._post(w.WM_QUIT)
