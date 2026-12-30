# -*- coding: utf-8 -*-
"""
Chrome 窗口「绝不弹、绝不抢前台」控制器（纯 Win32，不碰 Playwright）。

设计要点（用户给定的方案 A~E，逐条落实）：

  A. 源头不让它弹      -> 见 core/browser.py 的 navigate() / init script
  B. 沉底 + 不激活最小化 -> sink()：SetWindowPos(HWND_BOTTOM) +
                          GetWindowPlacement → 只改 showCmd → SetWindowPlacement
  C. 可见性白名单      -> may_show(reason)，唯一闸门
  D. 80ms 快速守卫     -> GuardThread（只调 Win32，绝不碰 Playwright）
  E. 用户手动打开       -> 任务栏三条件判定 + 30 分钟手动优先期

⚠ 关键约束（踩过的坑）：
  · 绝不用"隐藏窗口 / 挪到屏幕外"（任务栏图标会点了没反应）—— 只最小化
  · 已最小化就 **0 次 CDP**（否则先还原再最小化会闪）
  · SetWindowPlacement 前必须 GetWindowPlacement（否则会还原成 (0,0) 小窗）
  · 判断"用户点了任务栏"必须三条件同时成立
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time
from typing import Dict, List, Optional, Set

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# ---------------- Win32 常量 ----------------
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
SW_SHOWMINIMIZED = 2
SW_RESTORE = 9

HWND_BOTTOM = 1
HWND_TOP = 0
HWND_TOPMOST = -1

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

GWL_STYLE = -16
WS_VISIBLE = 0x10000000

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02

# ---------------- 白名单闸门（唯一入口）----------------
#
# 只有这 4 种情况允许窗口可见/置前。
# 任何 ShowWindow(SW_RESTORE) / SetForegroundWindow / bring_to_front 都必须先过这里。
VISIBLE_REASONS = frozenset({"captcha", "login", "manual", "hotkey"})

# 审计计数（单测和日志都能核对）
_AUDIT: Dict[str, int] = {
    "allowed": 0,
    "rejected": 0,
    "show_window": 0,
    "set_foreground": 0,
    "sunk": 0,
    "guard_fixed": 0,
}


def audit() -> Dict[str, int]:
    return dict(_AUDIT)


def may_show(reason: str) -> bool:
    """唯一闸门：这个理由允许把窗口显示出来吗？"""
    ok = reason in VISIBLE_REASONS
    if ok:
        _AUDIT["allowed"] += 1
    else:
        _AUDIT["rejected"] += 1
    return ok


# ---------------- 句柄登记表 ----------------
_lock = threading.RLock()
_watched: Set[int] = set()          # 需要被守卫的窗口句柄
_profile_hwnd: Dict[str, int] = {}  # profile 目录 -> hwnd


def register(hwnd: int, profile: str = "") -> None:
    if not hwnd:
        return
    with _lock:
        _watched.add(int(hwnd))
        if profile:
            _profile_hwnd[str(profile)] = int(hwnd)
    # ★ 用户刚点过「打开」-> 这个窗口直接算用户手动打开的（永久免疫）
    try:
        if is_user_pending():
            _STICKY["hwnds"].add(int(hwnd))
            if profile:
                _STICKY["profiles"].add(str(profile).strip().lower())
    except Exception:
        pass


def unregister(hwnd: int) -> None:
    with _lock:
        _watched.discard(int(hwnd))
        for k, v in list(_profile_hwnd.items()):
            if v == int(hwnd):
                _profile_hwnd.pop(k, None)


def watched() -> List[int]:
    with _lock:
        return [h for h in _watched if user32.IsWindow(h)]


def profile_of_hwnd(hwnd: int) -> str:
    """反查：这个窗口对应哪个账号 profile（用于按账号判断保护期）。"""
    try:
        h = int(hwnd)
    except Exception:
        return ""
    with _lock:
        for prof, hw in _profile_hwnd.items():
            if hw == h:
                return prof
    return ""


def hwnd_of(profile: str) -> int:
    with _lock:
        return _profile_hwnd.get(str(profile), 0) or 0


# ---------------- 查找窗口 ----------------
def chrome_windows() -> List[int]:
    """枚举所有可见的 Chrome 顶层窗口。"""
    out: List[int] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(hwnd, _lp):
        try:
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            if cls.value == "Chrome_WidgetWin_1":
                out.append(int(hwnd))
        except Exception:
            pass
        return True

    user32.EnumWindows(_cb, 0)
    return out


def wait_new_window(before: Set[int], timeout: float = 20.0) -> int:
    """等一个新出现的 Chrome 窗口（launch 之后调用，用来拿 hwnd）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        now = set(chrome_windows())
        new = now - before
        if new:
            # 取第一个真实可见的
            for h in sorted(new):
                if user32.IsWindowVisible(h):
                    return h
            return sorted(new)[0]
        time.sleep(0.15)
    return 0


def window_title(hwnd: int) -> str:
    try:
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 2)
        user32.GetWindowTextW(hwnd, buf, n + 2)
        return buf.value
    except Exception:
        return ""


def is_iconic(hwnd: int) -> bool:
    try:
        return bool(user32.IsIconic(hwnd))
    except Exception:
        return False


def foreground() -> int:
    try:
        return int(user32.GetForegroundWindow())
    except Exception:
        return 0


# ---------------- B. 沉底 + 不激活最小化 ----------------
class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wt.UINT),
        ("flags", wt.UINT),
        ("showCmd", wt.UINT),
        ("ptMinPosition", wt.POINT),
        ("ptMaxPosition", wt.POINT),
        ("rcNormalPosition", wt.RECT),
    ]


# ★★ 总开关：用户要求"没有我主动点最小化，就绝不缩回去"。
#   十几次反馈后，这里**彻底禁用**沉底/最小化 —— sink() 直接返回 False。
SINK_ENABLED = False


def sink(hwnd: int, retries: int = 2) -> bool:
    """
    把窗口沉到最底层并**不激活地最小化**。

    用户方案 B 的原文：
      SetWindowPos(hwnd, HWND_BOTTOM, 0,0,0,0, NOMOVE|NOSIZE|NOACTIVATE)
      wp = GetWindowPlacement(hwnd); wp.showCmd = SW_SHOWMINNOACTIVE
      SetWindowPlacement(hwnd, wp)

    ⚠ 已最小化时**直接返回**（用户坑 #3：对已最小化的窗口再发状态会闪）。
    ⚠ 绝不能 SetWindowPlacement 一个零初始化的结构（坑 #4）。
    """
    if not SINK_ENABLED:
        return False                       # ★ 全局禁用：任何窗口都不会被沉底
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    try:
        if is_iconic(hwnd):
            return True                    # 已经最小化，啥都别做
    except Exception:
        pass

    ok = False
    for _ in range(max(1, retries)):
        try:
            # ① 沉底（不激活、不动位置）
            user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            # ② 先读当前 placement，只改 showCmd
            wp = WINDOWPLACEMENT()
            wp.length = ctypes.sizeof(WINDOWPLACEMENT)
            if not user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
                continue
            wp.length = ctypes.sizeof(WINDOWPLACEMENT)
            wp.showCmd = SW_SHOWMINNOACTIVE
            user32.SetWindowPlacement(hwnd, ctypes.byref(wp))
            time.sleep(0.05)
            # ③ 复核
            if is_iconic(hwnd) and foreground() != hwnd:
                ok = True
                _AUDIT["sunk"] += 1
                break
        except Exception:
            continue
    return ok


# ---------------- 屏幕 / 居中 ----------------
def work_area() -> wt.RECT:
    """主屏工作区（去掉任务栏）。"""
    r = wt.RECT()
    try:
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
        if r.right > r.left and r.bottom > r.top:
            return r
    except Exception:
        pass
    r.left, r.top = 0, 0
    r.right = user32.GetSystemMetrics(0)
    r.bottom = user32.GetSystemMetrics(1)
    return r


def center_on_screen(hwnd: int, w: int = 0, h: int = 0) -> None:
    """把窗口挪到屏幕内居中（不改变大小）。"""
    try:
        rc = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rc))
        cw = (rc.right - rc.left) if w <= 0 else w
        ch = (rc.bottom - rc.top) if h <= 0 else h
        wa = work_area()
        # 万一窗口是 (0,0) 的小窗（坑 #4 的后果），给个合理尺寸
        if cw < 300 or ch < 200:
            cw, ch = 1280, 860
        x = wa.left + max(0, (wa.right - wa.left - cw) // 2)
        y = wa.top + max(0, (wa.bottom - wa.top - ch) // 2)
        user32.SetWindowPos(hwnd, HWND_TOP, x, y, cw, ch,
                            SWP_NOACTIVATE if False else 0)
    except Exception:
        pass


# ---------------- C. 显示动作（全部过闸门）----------------
def show_window(hwnd: int, reason: str) -> bool:
    """
    把窗口显示出来。**唯一允许显示的地方**，reason 必须过白名单。
    返回 True = 真的显示了。
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if not may_show(reason):
        # 没通过闸门 —— 一个显示动作都不做，改为沉底
        sink(hwnd)
        return False
    _AUDIT["show_window"] += 1
    try:
        center_on_screen(hwnd)
        user32.ShowWindow(hwnd, SW_RESTORE)
        time.sleep(0.05)
        return True
    except Exception:
        return False


def bring_front(hwnd: int, reason: str) -> bool:
    """置前（也过闸门）。"""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if not may_show(reason):
        sink(hwnd)
        return False
    _AUDIT["set_foreground"] += 1
    try:
        # 有些情况下 SetForegroundWindow 会被系统忽略，补一刀
        user32.AllowSetForegroundWindow(-1)          # ASFW_ANY
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def show_and_focus(hwnd: int, reason: str) -> bool:
    ok = show_window(hwnd, reason)
    if ok:
        bring_front(hwnd, reason)
    return ok


# ---------------- E. 用户手动打开 ----------------
_manual_until: Dict[int, float] = {}
MANUAL_GRACE = 5 * 60        # 用户要求：点开后至少 5 分钟不收回.0          # 30 分钟手动优先期


# ★ 按「账号 profile」登记的保护期 —— 不需要 hwnd，窗口一建出来就受保护。
#   用户反复反馈「点开后不到一秒就最小化」，根因就是等 hwnd 等太久。
_manual_profile_until: dict = {}
# 全局：刚有用户点开窗口后的 N 秒内，**任何窗口都不沉底**
#   （防止 profile 反查还没建立时被误伤 —— 这 1 秒正是用户抱怨的不到一秒）
_GLOBAL_OPEN_UNTIL: dict = {"t": 0.0}
# ★ 用户手动点开的窗口 —— **永久免疫**，卫兵一个动作都不做
#   （用户反复强调：没有我主动最小化，就不要缩回去）
_STICKY = {"profiles": set(), "hwnds": set()}
# 用户点了「打开」之后的一段时间内，新出现的窗口直接算"用户手动打开"
_USER_OPEN_PENDING = {"t": 0.0}
USER_OPEN_WINDOW = 120.0    # 2 分钟内新出现的窗口都算用户的
GLOBAL_OPEN_GRACE = 20.0


def mark_user_open(seconds: float = 0.0) -> None:
    """
    用户点了「打开窗口」——接下来的窗口都算"用户手动打开的"，永久免疫。

    ★ 为什么需要：profile 的 key 是 **profile 目录路径**，
      而 jobs 里拿到的是 **account_id**，两边对不上，
      所以按账号登记的保护期从来没生效过 —— 窗口 20 秒后照样被沉底。
      这里改成"时间窗"：点开后的 2 分钟内 register 的窗口全部粘性。
    """
    _USER_OPEN_PENDING["t"] = time.time() + (float(seconds) or USER_OPEN_WINDOW)


def is_user_pending() -> bool:
    try:
        return time.time() < float(_USER_OPEN_PENDING.get("t", 0.0))
    except Exception:
        return False


def mark_sticky(profile: str = "", hwnd: int = 0) -> None:
    """
    把某个账号 / 某个窗口标记成「用户手动打开的」——**永久免疫**。

    卫兵 (_tick) 看到它就直接跳过：不沉底、不最小化、不做任何动作。
    只有用户自己关掉窗口才会消失。
    """
    try:
        key = str(profile or "").strip().lower()
        if key:
            _STICKY["profiles"].add(key)
        if hwnd:
            _STICKY["hwnds"].add(int(hwnd))
    except Exception:
        pass


def is_sticky(hwnd: int, profile: str = "") -> bool:
    try:
        if int(hwnd) in _STICKY["hwnds"]:
            return True
        key = str(profile or "").strip().lower()
        if key and key in _STICKY["profiles"]:
            return True
        if not key:
            # 反查不到账号时：只要有人手动开过窗口，就保守地不沉底
            if _STICKY["profiles"]:
                return True
    except Exception:
        pass
    return False


def mark_profile_grac(profile: str, seconds: float = MANUAL_GRACE) -> None:
    """给某个账号（profile）登记保护期，窗口出现即受保护。"""
    key = str(profile or "").strip().lower()
    if not key:
        return
    _manual_profile_until[key] = time.time() + float(seconds)
    _GLOBAL_OPEN_UNTIL["t"] = time.time() + GLOBAL_OPEN_GRACE


def profile_in_grace(profile: str) -> bool:
    key = str(profile or "").strip().lower()
    if not key:
        return False
    return time.time() < _manual_profile_until.get(key, 0.0)


def in_manual_grace(hwnd: int) -> bool:
    return time.time() < _manual_until.get(int(hwnd), 0.0)


def mark_manual(hwnd: int, seconds: float = MANUAL_GRACE) -> None:
    _manual_until[int(hwnd)] = time.time() + seconds


def _last_input_ms() -> float:
    """距上一次键鼠输入多少毫秒。"""
    try:
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

        li = LASTINPUTINFO()
        li.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not user32.GetLastInputInfo(ctypes.byref(li)):
            return 9e9
        now = kernel32.GetTickCount()
        return float((now - li.dwTime) & 0xFFFFFFFF)
    except Exception:
        return 9e9


def _taskbar_rect() -> Optional[wt.RECT]:
    try:
        h = user32.FindWindowW("Shell_TrayWnd", None)
        if not h:
            return None
        r = wt.RECT()
        if user32.GetWindowRect(h, ctypes.byref(r)):
            return r
    except Exception:
        pass
    return None


def cursor_in_taskbar() -> bool:
    try:
        pt = wt.POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return False
        r = _taskbar_rect()
        if r is None:
            return False
        return (r.left <= pt.x <= r.right) and (r.top <= pt.y <= r.bottom)
    except Exception:
        return False


def user_brought_forward(hwnd: int, within_ms: int = 3000) -> bool:
    """
    更宽松的"用户想让它显示"判定：

      · 窗口在**前台**（说明用户刚把它切过来：任务栏缩略图 / Alt+Tab / 点窗口本体）
      · 最近 within_ms 毫秒内有键鼠输入

    用户反馈：点最小化窗口后只开一会又被收走 ——
    因为老判定要求"光标在任务栏矩形内"，用缩略图或 Alt+Tab 恢复时那个条件不成立。
    """
    try:
        if foreground() != hwnd:
            return False
        return _last_input_ms() <= max(500, int(within_ms))
    except Exception:
        return False


def user_clicked_taskbar(hwnd: int) -> bool:
    """
    判断"用户真的点了任务栏" —— 用户方案 E 的三条件，必须**同时**成立：
      ① 最近 2 秒有键鼠输入
      ② 光标在任务栏矩形内
      ③ 窗口在前台
    """
    try:
        if foreground() != hwnd:
            return False
        if _last_input_ms() > 2000:
            return False
        if not cursor_in_taskbar():
            return False
        return True
    except Exception:
        return False


# ---------------- 启动前的前台窗口（E）----------------
_prev_fg: int = 0


def remember_foreground() -> int:
    global _prev_fg
    try:
        h = foreground()
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(h, cls, 128)
        # 只记住"不是 Chrome"的那个前台窗口（避免把上一个 Chrome 记成要还的）
        if h and cls.value != "Chrome_WidgetWin_1":
            _prev_fg = int(h)
    except Exception:
        pass
    return _prev_fg


def restore_previous_foreground() -> bool:
    if not _prev_fg or not user32.IsWindow(_prev_fg):
        return False
    try:
        user32.AllowSetForegroundWindow(-1)
        user32.SetForegroundWindow(_prev_fg)
        return True
    except Exception:
        return False


# ---------------- D. 80ms 快速守卫 ----------------
class GuardThread(threading.Thread):
    """
    每 80ms 检查一次：窗口是否被 Chrome 自己还原了？

      · 是（非用户点击）-> 立刻沉底 + 不激活最小化
      · 是用户点任务栏 -> 0.2 秒内挪进屏幕 + 置前 + 进手动优先期

    ⚠ 这个线程**绝不调用 Playwright/CDP**（跨线程会报 greenlet 错误）。
    """

    def __init__(self, interval: float = 0.08):
        super().__init__(daemon=True, name="chrome-window-guard")
        self.interval = interval
        self._stop = threading.Event()
        self.fixed = 0
        self.restored_for_user = 0

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                pass
            self._stop.wait(self.interval)

    def _tick(self) -> None:
        for hwnd in watched():
            try:
                if not user32.IsWindow(hwnd):
                    continue
                # ★★ 用户手动打开的窗口：**一个动作都不做**
                try:
                    if is_sticky(hwnd, profile_of_hwnd(hwnd)):
                        continue
                except Exception:
                    pass
                # ★ 用户要求（2026-10-25）：**窗口在前台就永不收回**。
                #   以前只认"3 秒内有键鼠输入"，用户看视频超过 3 秒不动，
                #   就会被判定成"不是用户操作" -> 立刻最小化（用户说"几乎瞬间收回"）。
                #   前台窗口按定义就是用户在用的，直接跳过 + 续期 5 分钟。
                try:
                    if foreground() == hwnd:
                        mark_manual(hwnd, MANUAL_GRACE)
                        continue
                except Exception:
                    pass
                # 用户手动优先期内不管它
                if in_manual_grace(hwnd):
                    continue
                if is_iconic(hwnd):
                    continue                      # 已经最小化，正常
                # 窗口被还原了 —— 是不是用户干的？
                if user_clicked_taskbar(hwnd) or user_brought_forward(hwnd):
                    center_on_screen(hwnd)
                    show_window(hwnd, "manual")
                    bring_front(hwnd, "manual")
                    mark_manual(hwnd, MANUAL_GRACE)
                    self.restored_for_user += 1
                    continue
                # ★ 这个窗口所属的账号是不是刚被用户点开过？
                #   （按 profile 登记的保护期 —— 不依赖 hwnd 是否查到）
                try:
                    _prof = profile_of_hwnd(hwnd)
                    if _prof and profile_in_grace(_prof):
                        mark_manual(hwnd, 60)
                        continue
                except Exception:
                    pass
                # ★ 全局宽带：刚有人点开窗口的 20 秒内，一个都不收
                try:
                    if time.time() < float(_GLOBAL_OPEN_UNTIL.get("t", 0.0)):
                        continue
                except Exception:
                    pass
                # 不是用户 -> 收回去
                if sink(hwnd):
                    self.fixed += 1
                    _AUDIT["guard_fixed"] += 1
            except Exception:
                continue


# ---------------- 全局快捷键 Ctrl+Alt+D ----------------
class HotkeyThread(threading.Thread):
    """注册 Ctrl+Alt+D，按下时把**全部**被守卫的窗口叫出来。"""

    HOTKEY_ID = 0xB10

    def __init__(self, mods: int = MOD_CONTROL | MOD_ALT, vk: int = ord("D")):
        super().__init__(daemon=True, name="chrome-hotkey")
        self.mods = mods
        self.vk = vk
        self._stop = threading.Event()
        self.ok = False
        self.presses = 0

    def stop(self) -> None:
        self._stop.set()
        try:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)
        except Exception:
            pass

    def run(self) -> None:
        try:
            self.ok = bool(user32.RegisterHotKey(
                None, self.HOTKEY_ID, self.mods | MOD_NOREPEAT, self.vk))
        except Exception:
            self.ok = False
        if not self.ok:
            return
        msg = wt.MSG()
        while not self._stop.is_set():
            try:
                if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                        self.presses += 1
                        self._bring_all()
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
                else:
                    time.sleep(0.05)
            except Exception:
                time.sleep(0.1)
        try:
            user32.UnregisterHotKey(None, self.HOTKEY_ID)
        except Exception:
            pass

    def _bring_all(self) -> None:
        """把全部被守卫的窗口叫到屏幕内。"""
        hs = watched()
        for i, h in enumerate(hs):
            try:
                show_window(h, "hotkey")
                if i == 0:
                    bring_front(h, "hotkey")      # 只把第一个置前，别的排后面
                mark_manual(h)
            except Exception:
                continue


# ---------------- 便捷：按 profile 收窗口 ----------------
def sink_profile(profile: str) -> bool:
    h = hwnd_of(profile)
    return sink(h) if h else False
