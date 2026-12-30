# -*- coding: utf-8 -*-
"""
Windows 窗口置顶小工具。

为什么需要它：Playwright 打开的浏览器窗口默认不会抢焦点，
而桌面版的软件界面（Chrome --app 窗口）又经常盖在上面，
导致用户看不到新弹出的窗口、还得手动点一下。

这里用 Win32 API 把指定窗口提到最前面。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import List, Optional

IS_WINDOWS = sys.platform.startswith("win")

# 软件自己的界面窗口标题，置顶时不要动它
APP_WINDOW_TITLE = "抖音多账号自动发布台"


def _enum_visible_windows() -> List[int]:
    if not IS_WINDOWS:
        return []
    user32 = ctypes.windll.user32
    handles: List[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        try:
            if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
                handles.append(hwnd)
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(_cb, 0)
    except Exception:
        return []
    return handles


def _window_title(hwnd: int) -> str:
    user32 = ctypes.windll.user32
    try:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value or ""
    except Exception:
        return ""


def _raise(hwnd: int, reason: str = "") -> bool:
    """
    把窗口显示并置前 —— **必须过白名单闸门**。

    ⚠ 这里原来自己调 ShowWindow(SW_RESTORE) + BringWindowToTop +
      SetForegroundWindow，绕过了「绝不弹窗」的白名单，
      导致 AST 审计在闸门外还有调用点。
      现在统一委托给 core.winwin，闸门只有一个入口。
    """
    try:
        from core import winwin as _w

        return bool(_w.show_and_focus(int(hwnd), reason or ""))
    except Exception:
        return False


def focus_window(title_keyword: str = "", exclude_keyword: str = APP_WINDOW_TITLE,
                 reason: str = "") -> bool:
    """
    按标题关键词把窗口提到最前面。

    * title_keyword 为空时：找"不是软件界面"的第一个可见窗口
    * 会跳过标题里含 exclude_keyword 的窗口（也就是软件自己的界面）
    """
    if not IS_WINDOWS:
        return False

    keyword = (title_keyword or "").strip()
    candidates: List[int] = []
    for hwnd in _enum_visible_windows():
        title = _window_title(hwnd)
        if not title:
            continue
        if exclude_keyword and exclude_keyword in title:
            continue
        if keyword:
            if keyword in title or title[:12] in keyword:
                candidates.append(hwnd)
        else:
            candidates.append(hwnd)

    if not candidates:
        return False
    return _raise(candidates[0])


def focus_browser_window(page_title: str = "", reason: str = "") -> bool:
    """优先按页面标题找浏览器窗口；找不到就退而求其次。"""
    if not IS_WINDOWS:
        return False
    if page_title and focus_window(page_title):
        return True
    # 常见的抖音相关标题
    for kw in ("抖音", "百应", "创作者中心", "电商"):
        if focus_window(kw):
            return True
    return False


def allow_foreground() -> None:
    """允许其它进程抢前台（配合 SetForegroundWindow 更可靠）。"""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)   # ASFW_ANY
    except Exception:
        pass
