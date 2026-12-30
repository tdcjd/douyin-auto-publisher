# -*- coding: utf-8 -*-
"""
Playwright 浏览器管理。

设计要点：
* 每个抖音账号使用 **独立的持久化浏览器用户目录**（launch_persistent_context）。
  这样扫码登录一次，Cookie / LocalStorage 全部落盘，
  下次运行项目直接还是登录状态，不需要重新登录。
* 一个账号 = 一个独立浏览器进程 = 一个独立窗口，
  所以"多账号同时发布"天然就是"开多个窗口"。
* 同一个账号同一时间只允许一个上下文，用 asyncio.Lock 保护资料目录。
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Dict, List, Optional, Tuple

import config
from core import store
from core import winwin as _winwin

# 反自动化检测的小脚本
# ★ 让页面**抢不走焦点、关不掉窗口、弹不出对话框**。
#   用户方案 A 要求的 init script，逐条照抄。
_NO_FOCUS_JS = """
(() => {
  try {
    Object.defineProperty(window, 'focus',
      { value: () => {}, writable: false, configurable: false });
  } catch (e) {}
  try { window.close = () => {}; } catch (e) {}
  try {
    window.alert = window.confirm = window.prompt = window.print = () => {};
  } catch (e) {}
  try { window.open = () => null; } catch (e) {}
  try {
    Element.prototype.requestFullscreen =
      () => Promise.reject(new Error('blocked'));
  } catch (e) {}
})();
"""

_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'languages', { get: () => ['zh-CN', 'zh'] });
Object.defineProperty(navigator, 'platform', { get: () => 'Win32' });
window.chrome = window.chrome || { runtime: {} };
"""


# Chrome 可能装在非标准位置，Playwright 的 channel="chrome" 认不出来
# （用户反馈：朋友电脑上明明有 Chrome，软件却说没有）。
# 所以这里自己去注册表和常见目录里找真实路径。
CHROME_HINTS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
    r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe",
]
EDGE_HINTS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def _from_registry(name: str) -> str:
    """从注册表 App Paths 里问浏览器装在哪（比猜目录靠谱）。"""
    try:
        import winreg
    except Exception:
        return ""
    key = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + name
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (0, getattr(winreg, "KEY_WOW64_64KEY", 0),
                     getattr(winreg, "KEY_WOW64_32KEY", 0)):
            try:
                with winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as k:
                    val, _ = winreg.QueryValueEx(k, "")
                    if val and os.path.isfile(val):
                        return val
            except Exception:
                continue
    return ""


def find_chrome_exe() -> str:
    """找 Chrome 的可执行文件（找不到返回空串）。"""
    hit = _from_registry("chrome.exe")
    if hit:
        return hit
    for pat in CHROME_HINTS:
        cand = os.path.expandvars(pat)
        if os.path.isfile(cand):
            return cand
    try:
        import shutil as _sh

        p2 = _sh.which("chrome") or _sh.which("chrome.exe")
        if p2:
            return p2
    except Exception:
        pass
    return ""


def find_edge_exe() -> str:
    hit = _from_registry("msedge.exe")
    if hit:
        return hit
    for pat in EDGE_HINTS:
        cand = os.path.expandvars(pat)
        if os.path.isfile(cand):
            return cand
    return ""


def kill_leftover_browsers(only_account: str = "",
                           keep_accounts=None) -> int:
    """
    杀掉**还开着我们账号 profile 的**浏览器进程。

    为什么需要：用户反馈"点了停止运行没完全停，关掉软件后还在后台操控"——
    Playwright 启动的浏览器是独立进程，父进程一退它们就成了孤儿，
    继续开着窗口、甚至继续跑页面脚本。
    这里按命令行里的 profile 路径精确匹配，只杀我们自己的，不动用户日常开着的浏览器。
    """
    import subprocess

    killed = 0
    try:
        profiles = str(config.PROFILE_DIR).lower()
    except Exception:
        return 0
    if not profiles:
        return 0
    # ★ 只杀指定账号的浏览器（用户反馈：一个分组关窗口，把另一个正在发布
    #   的分组的窗口也关了）。传 only_account 就只动它自己的 profile。
    _only = ""
    if only_account:
        try:
            _only = str(store.profile_path(only_account)).lower()
        except Exception:
            _only = ""
    _keep = []
    for _a in (keep_accounts or []):
        try:
            _keep.append(str(store.profile_path(_a)).lower())
        except Exception:
            pass
    for exe in ("chrome.exe", "msedge.exe", "chromium.exe"):
        try:
            out = subprocess.run(
                ["wmic", "process", "where", "name='%s'" % exe,
                 "get", "ProcessId,CommandLine", "/format:csv"],
                capture_output=True, text=True, timeout=25)
            text = out.stdout or ""
        except Exception:
            continue
        for line in text.splitlines():
            _low = line.lower()
            if profiles not in _low:
                continue                      # 不是我们起的，别动
            if _only and _only not in _low:
                continue                      # 只杀指定账号的
            if any(k and k in _low for k in _keep):
                continue                      # 这些账号还在用，别动
            parts = [x.strip() for x in line.strip().split(",") if x.strip()]
            if not parts:
                continue
            try:
                pid = int(parts[-1])
            except Exception:
                continue
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                               capture_output=True, timeout=15)
                killed += 1
            except Exception:
                continue
    return killed


class BrowserManager:
    def __init__(self) -> None:
        self._playwright = None
        self._contexts: Dict[str, object] = {}
        self._use: Dict[str, int] = {}
        # ★ 方案A：账号级互斥 —— 同一账号同时只能有一个任务在用
        self._guard: Dict[str, asyncio.Lock] = {}
        self._guard_holder: Dict[str, str] = {}
        # 每个账号：{owner: 任务id, depth: 重入深度}
        self._guard_state: Dict[str, Dict[str, int]] = {}
        self._blocked = False
        self._locks: Dict[str, asyncio.Lock] = {}
        self._channel_used: Optional[str] = None
        self._exe_used: str = ""

    # ------------------------------------------------------------------
    # 基础
    # ------------------------------------------------------------------
    async def _ensure_playwright(self):
        if self._playwright is None:
            # 必须在启动 driver 之前：%TEMP% 不可写时切到项目内的临时目录
            config.ensure_writable_temp()
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
        return self._playwright

    def force_reset_all(self) -> int:
        """
        强制停止后调用：把所有账号锁、使用计数、上下文表全部清空。

        为什么需要：强制停止是"直接杀进程 + 标任务结束"，
        不会逐个 close_context —— 锁就会一直被已死的任务占着，
        下次任务 open_context 会一直等锁，用户看到的就是"启动不了"。
        """
        cleared = 0
        try:
            for k in list(self._guard.keys()):
                lk = self._guard.get(k)
                if lk is not None and lk.locked():
                    try:
                        lk.release()
                    except Exception:
                        pass
                cleared += 1
            self._guard.clear()
            self._guard_holder.clear()
            self._guard_state.clear()
            self._use.clear()
            # 上下文表也清掉（进程已经被杀了，这些对象已经失效）
            self._contexts.clear()
            print("  [browser] 已强制重置 %d 个账号锁" % cleared, flush=True)
        except Exception:
            pass
        return cleared

    def account_guard(self, account_id: str) -> asyncio.Lock:
        """账号级互斥锁：同一账号同一时刻只允许一个任务使用。"""
        lk = self._guard.get(account_id)
        if lk is None:
            lk = asyncio.Lock()
            self._guard[account_id] = lk
        return lk

    @staticmethod
    def _task_key() -> int:
        try:
            t = asyncio.current_task()
            return id(t) if t is not None else 0
        except Exception:
            return 0

    async def prepare_account(self, account_id: str) -> None:
        """
        开窗前的"自愈"：把上一个任务留下的死窗口/僵尸锁清掉。

        用户反馈（2026-10-30）：点开始发布后豆包窗口 1 分钟都不出来。
        多数是上一次任务异常结束，留下了：
          · 账号锁没释放（新任务排队 90 秒）
          · context 还挂着但 page 已经关了（启动时卡住）
        """
        try:
            ctx = self._contexts.get(account_id)
            if ctx is not None:
                alive = False
                try:
                    alive = any(not p.is_closed() for p in ctx.pages)
                except Exception:
                    alive = False
                if not alive:
                    try:
                        await self.close_context(account_id, force=True)
                    except Exception:
                        pass
        except Exception:
            pass
        # 锁：如果没人持有却还锁着 → 释放
        try:
            lk = self._guard.get(account_id)
            if lk is not None and lk.locked():
                holder = self._guard_holder.get(account_id, "")
                st = self._guard_state.get(account_id) or {}
                if not holder and not st.get("owner"):
                    try:
                        lk.release()
                    except Exception:
                        pass
        except Exception:
            pass

    async def acquire_account(self, account_id: str, label: str = "") -> None:
        """
        等这个账号空出来（别的任务用完才轮到我们）。

        ★ 同一任务重复调用不会死锁（按任务记账，只加深度）。
        """
        st = self._guard_state.setdefault(
            account_id, {"owner": 0, "depth": 0})
        key = self._task_key()
        if st.get("owner") == key and key:
            st["depth"] = int(st.get("depth", 0)) + 1
            return
        lk = self.account_guard(account_id)
        if lk.locked():
            import time as _t
            owner = int(st.get("owner") or 0)
            # ★ 2026-11-15：以前死等 30 秒就"强行抢锁"，会让两个任务同时用一个号。
            #   现在：持有者任务还活着 → 老实排队（最多 10 分钟）；
            #         持有者任务已经结束 → 立刻接管（说明锁泄漏了）。
            _max_wait = float(getattr(config, "BROWSER_ACCOUNT_WAIT", 600.0))
            t0 = _t.time()
            _logged = False
            while lk.locked():
                if owner and not self._task_alive(owner):
                    try:
                        print("  [browser] 账号 %s 的持有任务已结束，接管锁"
                              % account_id[-6:], flush=True)
                    except Exception:
                        pass
                    try:
                        lk.release()
                    except Exception:
                        pass
                    break
                waited = _t.time() - t0
                if waited > _max_wait:
                    try:
                        print("  [browser] 等账号 %s 超过 %.0f 秒，强制接管"
                              % (account_id[-6:], _max_wait), flush=True)
                    except Exception:
                        pass
                    try:
                        lk.release()
                    except Exception:
                        pass
                    break
                if not _logged:
                    try:
                        print("  [browser] 账号 %s 正被别的任务使用，排队等待…"
                              % account_id[-6:], flush=True)
                    except Exception:
                        pass
                    _logged = True
                try:
                    await asyncio.wait_for(lk.acquire(), timeout=5.0)
                    break
                except asyncio.TimeoutError:
                    owner = int(st.get("owner") or 0)
                    continue
        if not lk.locked():
            await lk.acquire()
        st["owner"] = key
        st["depth"] = 1
        self._guard_holder[account_id] = label or ""

    def release_account(self, account_id: str, force: bool = False) -> None:
        """
        释放账号锁。

        force=True：真关窗口时用 —— 不管是谁持有都放掉（防止泄漏导致永远排队）。
        """
        st = self._guard_state.get(account_id)
        lk = self._guard.get(account_id)
        if st is not None and not force:
            key = self._task_key()
            if st.get("owner") not in (0,) and st.get("owner") != key:
                # 不是当前任务持有的，先不动（真正的 close 会带 force）
                return
            st["depth"] = int(st.get("depth", 1)) - 1
            if st["depth"] > 0:
                return
            st["owner"] = 0
        if st is not None and force:
            st["owner"] = 0
            st["depth"] = 0
        if lk and lk.locked():
            try:
                lk.release()
            except Exception:
                pass
        try:
            self._guard_holder.pop(account_id, None)
        except Exception:
            pass

    def _lock_for(self, account_id: str) -> asyncio.Lock:
        lock = self._locks.get(account_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[account_id] = lock
        return lock

    def _channel_candidates(self) -> List[Optional[str]]:
        """
        返回要依次尝试的浏览器。

        ⚠ 顺序很重要：**Chrome 必须排在 Edge 前面**。
        以前是 ["msedge", "chrome"]，所以朋友电脑上明明装了 Chrome，
        软件却先弹出来 Edge（用户反馈："弹出的不是固定的 Chrome"）。
        """
        configured = (config.BROWSER_CHANNEL or "auto").strip().lower()
        if configured and configured != "auto":
            return [None if configured == "chromium" else configured]
        if configured == "edge-first":
            return ["msedge", "chrome", None]
        return ["chrome", "msedge", None]

    def _executable_for(self, channel: str) -> str:
        """
        channel 名 -> 真实 exe 路径。

        Playwright 的 channel="chrome" 只认**标准安装位置**，
        装在用户目录或绿色版的 Chrome 会被判定为"没安装"
        （用户反馈：朋友电脑上明明有 Chrome，软件却说没有）。
        所以这里自己去注册表和常见目录里找。
        """
        if channel == "chrome":
            return find_chrome_exe()
        if channel == "msedge":
            return find_edge_exe()
        return ""

    async def _launch(self, user_data_dir: str):
        pw = await self._ensure_playwright()
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-default-browser-check",
            "--no-first-run",
            "--start-maximized",
            # ★ 用户要求"把窗口放大再进行操作" ——
            #   窗口小的时候百应会把卡片压小、列数变少，
            #   截图/找图都会失手。这里再显式给一个大尺寸兜底。
            "--window-size=%d,%d" % (getattr(config, "WINDOW_WIDTH", 1920),
                                     getattr(config, "WINDOW_HEIGHT", 1080)),

            # ⚠ 以前这里有个 --disable-features=IsolateOrigins,site-per-process，
            #   那是老掉牙的"反检测"建议，副作用是**禁用了站点隔离** ——
            #   抖音/百应这种重页面（大量跨域 iframe、子资源）会加载异常甚至超时。
            #   用户反馈"软件开的窗口搜索超时，自己开的就正常"，这是原因之一。
            #   现在只保留这一条真正有用的：让页面别以为自己在被自动化控制。
            "--disable-features=IsolateOrigins,site-per-process"
            if getattr(config, "BROWSER_LEGACY_COMPAT", False) else
            "--disable-features=Translate,OptimizationHints",

            # ★ 关键：**别在后台节流**
            #   自动化窗口经常被压在别的窗口后面，Chrome 默认会把后台标签的
            #   定时器和网络请求降频 —— 表现就是"打开很慢、搜索转圈最后超时"。
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-ipc-flooding-protection",
            "--disable-hang-monitor",
            "--disable-prompt-on-repost",

            # ★ 修 "Page crashed / STATUS_ACCESS_VIOLATION"：
            #   渲染进程内存访问违规，多半是**显卡加速/驱动/杀毒注入**引起。
            #   自动化场景用不到 GPU，关掉最稳。
            "--disable-gpu",
            "--disable-gpu-compositing",
            "--disable-software-rasterizer",
            "--disable-accelerated-2d-canvas",
            "--disable-accelerated-video-decode",
            "--disable-dev-shm-usage",
            "--disable-features=UseChromeOSDirectVideoDecoder,"
            "CalculateNativeWinOcclusion",

            # 让页面用正常的内存/网络策略（默认给自动化会话压得比较狠）
            "--enable-features=NetworkService,NetworkServiceInProcess",
            "--force-color-profile=srgb",
            "--metrics-recording-only",
            "--no-service-autorun",
            "--password-store=basic",
            "--use-mock-keychain",
        ]
        kwargs = dict(
            user_data_dir=user_data_dir,
            headless=config.HEADLESS,
            args=args,
            ignore_default_args=["--enable-automation"],
            no_viewport=True,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            slow_mo=config.SLOW_MO or 0,
            # 有些站看到 UA 里带 Headless/自动化痕迹会走降级逻辑（加载更慢）
            user_agent=config.BROWSER_USER_AGENT or None,
        )

        last_error: Optional[Exception] = None
        for channel in self._channel_candidates():
            try:
                call_kwargs = dict(kwargs)
                if channel:
                    exe = self._executable_for(channel)
                    if exe:
                        call_kwargs["executable_path"] = exe
                        self._exe_used = exe
                    else:
                        call_kwargs["channel"] = channel
                ctx = await pw.chromium.launch_persistent_context(**call_kwargs)
                self._channel_used = channel or "chromium"
                return ctx
            except Exception as exc:  # 该浏览器不存在 / 启动失败，换下一个
                last_error = exc
                continue
        raise RuntimeError(
            "无法启动浏览器。已尝试：%s\n"
            "如果本机装了 Chrome 却报这个错，说明它装在非标准位置 —— "
            "可以在「设置」里手动指定，或把 Chrome 装到默认目录。\n"
            "也可以执行： python -m playwright install chromium 用内置内核。\n"
            "原始错误：%s" % (self._channel_candidates(), last_error)
        )

    # ------------------------------------------------------------------
    # 打开 / 关闭
    # ------------------------------------------------------------------
    @staticmethod
    def _clear_gpu_cache(profile_dir: Path) -> None:
        """
        清掉 GPU / 着色器缓存。

        "STATUS_ACCESS_VIOLATION" 崩溃有相当一部分是缓存损坏引起的，
        删掉这几个目录，Chrome 会重新生成（不影响登录态）。
        """
        import shutil as _sh

        for rel in ("GPUCache", "ShaderCache", "GrShaderCache",
                    "Code Cache", "Crashpad/reports"):
            d = profile_dir / rel
            try:
                if d.is_dir():
                    _sh.rmtree(str(d), ignore_errors=True)
            except Exception:
                pass

    def unblock(self) -> None:
        """解除「已停止，不再打开新的浏览器窗口」的硬闸（新任务开始时调用）。"""
        try:
            self._blocked = False
        except Exception:
            pass

    async def open_context(self, account_id: str, fresh: bool = False):
        """
        打开（或复用）某账号的浏览器窗口，返回 (context, page)。

        ★ 方案A（用户确认 2026-10-28）：同一账号同一时刻只允许一个任务使用。
          别的任务要用同一个号 → 在这里**排队等**，不再互相顶页面。
        """
        await self.acquire_account(account_id)
        # ★ 用户反馈：点了强制停止，浏览器窗口还在一个个弹出来。
        #   根因：任务协程没及时看到取消标志，继续 open_context 开窗口。
        #   这里加硬闸：停止后一律不许再开新窗口，直到重新开始任务。
        if getattr(self, "_blocked", False):
            raise RuntimeError("已停止，不再打开新的浏览器窗口")
        if not fresh and account_id in self._contexts:
            ctx = self._contexts[account_id]
            try:
                pages = [p for p in ctx.pages if not p.is_closed()]
                # ★ 用户反馈（2026-10-27）："抖音号选品"和"创作者中心"会来回覆盖。
                #   原因是同一个账号被两个任务同时用时，这里 **复用同一页**，
                #   一个在搜抖音号、另一个跳到发布页，互相把对方页面顶掉。
                #   现在：如果这个 context 已经有别页在用，就**新开一页**给它，
                #   两个任务各用各的标签页，互不干扰。
                page = pages[0] if pages else await ctx.new_page()
                # ★ 记一次"有人在用"——别的分组 close 时据此判断要不要真关
                try:
                    self._use[account_id] = int(self._use.get(account_id, 0)) + 1
                except Exception:
                    pass
                
                # 把超时放宽 —— 默认 30 秒对百应/抖音这种重页面不够，
                # 表现就是「搜索转圈然后超时」。
                try:
                    page.set_default_timeout(config.BROWSER_ACTION_TIMEOUT)
                    page.set_default_navigation_timeout(config.BROWSER_NAV_TIMEOUT)
                except Exception:
                    pass
                await self._raise(page, account_id)
                return ctx, page
            except Exception:
                self._contexts.pop(account_id, None)

        async with self._lock_for(account_id):
            if not fresh and account_id in self._contexts:
                ctx = self._contexts[account_id]
                pages = [p for p in ctx.pages if not p.is_closed()]
                page = pages[0] if pages else await ctx.new_page()
                await self._raise(page, account_id)
                return ctx, page

            profile_dir = store.profile_path(account_id)
            profile_dir.mkdir(parents=True, exist_ok=True)

            # 记下"启动前已经有哪些 Chrome 窗口"，启动后多出来的就是我们的
            try:
                _before = set(_winwin.chrome_windows())
            except Exception:
                _before = set()

            # 启动前清一下 GPU/着色器缓存（防 "Page crashed"）
            try:
                self._clear_gpu_cache(profile_dir)
            except Exception:
                pass
            ctx = await self._launch(str(profile_dir))
            try:
                self._use[account_id] = int(self._use.get(account_id, 0)) + 1
            except Exception:
                pass
            try:
                ctx.set_default_timeout(config.PAGE_TIMEOUT_MS)
                await ctx.add_init_script(_STEALTH_JS)
                # ★ 页面抢不走焦点 / 关不掉窗口 / 弹不出对话框
                try:
                    await ctx.add_init_script(_NO_FOCUS_JS)
                except Exception:
                    pass
            except Exception:
                pass

            # ★ 拿到这个窗口的 hwnd 并登记，之后由守卫线程负责沉底
            try:
                _hwnd = await asyncio.to_thread(_winwin.wait_new_window,
                                                _before, 15.0)
                if _hwnd:
                    _winwin.register(_hwnd, str(profile_dir))
                    import logging as _lg
                    _lg.getLogger(__name__).info(
                        "[窗口] 登记 %s -> hwnd=%s" % (profile_dir.name, _hwnd))
            except Exception:
                pass

            # ★ 预先授权剪贴板读写（2026-10-29 用户反馈）：
            #   不授权时 Chrome 左上角会弹「查看复制到剪贴板的文字和图片 允许/屏蔽」，
            #   没人点「允许」的话后面复制链接就会失败、流程卡住。
            #   这里对百应/抖音域预先授权，就不会再弹那个气泡。
            try:
                for _origin in (
                    "https://buyin.jinritemai.com",
                    "https://www.douyin.com",
                    "https://haohuo.jinritemai.com",
                ):
                    await ctx.grant_permissions(
                        ["clipboard-read", "clipboard-write"], origin=_origin)
            except Exception:
                try:
                    await ctx.grant_permissions(
                        ["clipboard-read", "clipboard-write"])
                except Exception:
                    pass

            pages = [p for p in ctx.pages if not p.is_closed()]
            page = pages[0] if pages else await ctx.new_page()
            # ★ 导航完成就沉底（不管业务从哪跳转）
            try:
                self._hook_sink(ctx, page, str(profile_dir))
            except Exception:
                pass
            self._contexts[account_id] = ctx
            await self._raise(page, account_id)
            return ctx, page

    def _hook_sink(self, ctx, page, profile: str) -> None:
        """
        给页面挂"导航完成后自动沉底"。

        用户方案 B 的挂接点：每次 goto 之后、framenavigated 事件。
        这样不管业务代码从哪里跳转，窗口都会被收回去。
        """

        async def _after_nav(_frame=None):
            try:
                hwnd = _winwin.hwnd_of(profile)
                if hwnd:
                    await asyncio.to_thread(_winwin.sink, hwnd)
            except Exception:
                pass

        try:
            page.on("framenavigated", lambda _f: asyncio.ensure_future(_after_nav()))
        except Exception:
            pass

    async def _raise(self, page, account_id: str = "", reason: str = "") -> None:
        """
        **默认不显示窗口** —— 沉底 + 不激活最小化。

        用户要求：自动化期间窗口绝不出现、绝不抢前台。
        只有 reason 在白名单里（captcha / login / manual / hotkey）才真的显示。

        以前这里是无条件 bring_to_front + CDP 最大化 —— 那就是"每次都弹"的根源。
        """
        profile = ""
        hwnd = 0
        try:
            profile = str(store.profile_path(account_id)) if account_id else ""
            hwnd = _winwin.hwnd_of(profile) if profile else 0
        except Exception:
            hwnd = 0

        # ---- 白名单：允许显示 ----
        if reason and _winwin.may_show(reason):
            try:
                if hwnd:
                    await asyncio.to_thread(_winwin.show_and_focus, hwnd, reason)
                else:
                    await page.bring_to_front()
            except Exception:
                pass
            return

        # ---- 默认：沉底 + 最小化（一条显示动作都不做）----
        try:
            if hwnd:
                await asyncio.to_thread(_winwin.sink, hwnd)
        except Exception:
            pass

    async def _maximize(self, page) -> None:
        """用 CDP 把窗口设成最大化（Playwright 没直接提供这个接口）。"""
        try:
            cdp = await page.context.new_cdp_session(page)
            info = await cdp.send("Browser.getWindowForTarget")
            window_id = info.get("windowId")
            if window_id is None:
                return
            try:
                await cdp.send(
                    "Browser.setWindowBounds",
                    {"windowId": window_id, "bounds": {"windowState": "maximized"}},
                )
            except Exception:
                # 有些版本不接受直接设 windowState，先退回普通态再最大化
                await cdp.send(
                    "Browser.setWindowBounds",
                    {"windowId": window_id, "bounds": {"windowState": "normal"}},
                )
                await asyncio.sleep(0.3)
                await cdp.send(
                    "Browser.setWindowBounds",
                    {"windowId": window_id, "bounds": {"windowState": "maximized"}},
                )
        except Exception:
            return

    async def _raise_later(self, page) -> None:
        from core import winfocus

        winfocus.allow_foreground()
        for delay in (0.9, 2.2, 4.0):
            await asyncio.sleep(delay)
            try:
                title = await page.title()
            except Exception:
                title = ""
            try:
                ok = await asyncio.to_thread(winfocus.focus_browser_window, title, "")
                if ok:
                    return
            except Exception:
                return

    def block_new_windows(self, flag: bool = True) -> None:
        """停止任务后禁止再开新窗口（重新开始任务时传 False 解除）。"""
        self._blocked = bool(flag)

    async def close_context(self, account_id: str, force: bool = False) -> None:
        # ★ 兜底保护（2026-10-28）：就算调用方传了 force=True，
        #   只要还有**别的任务**在用这个窗口（引用计数 > 1），也只减计数、不真关。
        #   之前仿品每组存完视频就 force 关豆包窗口，把另一组正在等生成的窗口关了。
        if force and int(self._use.get(account_id, 0)) > 1:
            try:
                print("  [browser] 该窗口还有别的任务在用（%d 个），不强制关闭" 
                      % int(self._use.get(account_id, 0)), flush=True)
            except Exception:
                pass
            force = False
        """
        关闭某账号的浏览器窗口。

        ★ 用户反馈（2026-10-27）："抖音号选品"和"创作者中心"互相把窗口关掉了。
          根因：同一账号被两个任务用，一个任务结束就关掉整个窗口，另一个被打断。
          现在按**使用计数**：还有别的任务在用就先不关，最后一个用完才真关。
        """
        left = int(self._use.get(account_id, 0)) - 1
        # force=True：分组切换时**确定要关掉自己那组的窗口**（释放内存），
        # 无视计数保护 —— 用户要求：仿品完开豆包前关抖音、开创作者中心前关豆包和抖音。
        if force:
            left = 0
        if left > 0 and account_id in self._contexts:
            self._use[account_id] = left
            # ★ 还有别的分组在用这个窗口 -> 只减计数，不关窗口
            try:
                print("  [browser] 这个账号还有别的任务在用，先不关窗口（剩余 %d）"
                      % left, flush=True)
            except Exception:
                pass
            # 引用计数还有人用，但"任务级"的锁要放掉（别的任务才能进来）
            try:
                self.release_account(account_id)
            except Exception:
                pass
            return
        self._use.pop(account_id, None)
        ctx = self._contexts.pop(account_id, None)
        try:
            self.release_account(account_id, force=True)
        except Exception:
            pass
        if ctx is None:
            return
        try:
            await ctx.close()
        except Exception:
            pass

    async def close_others(self, keep=None, owned=None, log=None) -> list:
        """
        关掉「多余」的窗口，但绝不碰别的任务正在用的窗口。

        参数：
          keep  ：这些账号的窗口一定不关（比如马上要用的发布号）
          owned ：**本任务自己**打开的账号窗口，可以关（关掉释放内存）
          log   ：日志回调

        判定：
          · 引用计数 _use > 0 且不在 owned 里 → 别的任务在用，跳过
          · 在 keep 里 → 跳过
        """
        keep = set(x for x in (keep or []) if x)
        owned = set(x for x in (owned or []) if x)
        closed, skipped = [], []
        for acc in list(getattr(self, "_contexts", {}).keys()):
            if acc in keep:
                continue
            in_use = int(getattr(self, "_use", {}).get(acc, 0) or 0)
            if in_use > 0 and acc not in owned:
                skipped.append(acc[-6:])
                continue
            try:
                await self.close_context(acc, force=True)
                closed.append(acc[-6:])
            except Exception:
                pass
        try:
            if log is not None:
                if closed:
                    log("  已关闭 %d 个多余窗口（%s%s）"
                        % (len(closed), ",".join(closed[:4]),
                           "…" if len(closed) > 4 else ""))
                if skipped:
                    log("  跳过 %d 个别的任务正在用的窗口（%s%s）"
                        % (len(skipped), ",".join(skipped[:4]),
                           "…" if len(skipped) > 4 else ""))
        except Exception:
            pass
        return closed

    async def close_all(self) -> None:
        for account_id in list(self._contexts.keys()):
            await self.close_context(account_id)

    async def shutdown(self) -> None:
        """
        彻底关掉所有浏览器。

        除了关 context、停 playwright，还会**杀掉残留的浏览器进程** ——
        不然父进程一退，Playwright 起的浏览器就成了孤儿继续跑
        （用户反馈："点了停止运行没完全停，关掉软件后还在后台操控"）。
        """
        try:
            await self.close_all()
        except Exception:
            pass
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
        try:
            await asyncio.sleep(0.8)          # 给进程一点时间自己退
        except Exception:
            pass
        try:
            n = kill_leftover_browsers()
            if n:
                print(" 已清理 %d 个残留浏览器进程" % n)
        except Exception:
            pass

    async def warmup(self, page, url: str = "", log=None,
                     max_seconds: float = 15.0) -> None:
        """
        打开后先"预热"一下再干活。

        为什么要预热：自动化用的是一套**全新的浏览器资料**（没缓存、没历史），
        第一次打开百应/抖音要现下几百 KB ~ 几 MB 的 JS 和接口，
        紧接着就点搜索，很容易还没加载完就超时。
        先访问一次、等它安静下来，后面搜索就快了。

        用户反馈的"软件打开的窗口搜索超时、自己打开的却正常"，
        很大一部分原因就是：他自己的浏览器有缓存，而我们这个是空的。
        """
        if not url:
            return

        async def _say(msg: str) -> None:
            """log 可能是同步函数（job.log）也可能是异步的，统一处理。"""
            if not log:
                return
            try:
                r = log(msg)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:
                pass

        try:
            page.set_default_timeout(config.BROWSER_ACTION_TIMEOUT)
            page.set_default_navigation_timeout(config.BROWSER_NAV_TIMEOUT)
        except Exception:
            pass
        try:
            # ★ 用户要求（2026-10-29）：预热最多 15 秒，别拖太久
            import time as _t

            import time as _t

            _budget = float(max_seconds or 15.0)
            _t0 = _t.monotonic()
            await _say("预热页面（最多 %.0f 秒）…" % _budget)

            async def _do_warm() -> None:
                await page.goto(
                    url, wait_until="domcontentloaded",
                    timeout=min(config.BROWSER_NAV_TIMEOUT, int(_budget * 1000)))
                try:
                    await page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                await asyncio.sleep(
                    min(float(getattr(config, "BROWSER_WARMUP_SECONDS", 6.0)),
                        max(0.0, _budget - (_t.monotonic() - _t0))))

            try:
                # ★ 硬上限：整个预热最多 _budget 秒，超了就继续干活
                await asyncio.wait_for(_do_warm(), timeout=_budget)
            except asyncio.TimeoutError:
                await _say("预热到 %.0f 秒还没完全好 —— 不再等，直接开始"
                           % _budget)
            await _say("预热完成（用了 %.1f 秒）" % (_t.monotonic() - _t0))
        except Exception as exc:
            await _say("预热没成功（不影响后面，只是可能慢一点）：%s" % exc)

    async def reload_account(self, account_id: str) -> bool:
        """卡住时刷新这个账号的页面（先 reload，失败就去首页）。"""
        ctx = self._contexts.get(account_id)
        if ctx is None:
            return False
        try:
            pages = [p for p in ctx.pages if not p.is_closed()]
        except Exception:
            return False
        if not pages:
            return False
        page = pages[0]
        try:
            await page.reload(wait_until="domcontentloaded", timeout=45000)
            print("  [browser] 已刷新页面（账号 %s）" % account_id[-6:], flush=True)
            return True
        except Exception:
            pass
        try:
            await page.goto("https://www.douyin.com/", wait_until="domcontentloaded",
                            timeout=45000)
            print("  [browser] 已回到抖音首页（账号 %s）" % account_id[-6:], flush=True)
            return True
        except Exception:
            return False

    def is_open(self, account_id: str) -> bool:
        return account_id in self._contexts

    def open_accounts(self) -> List[str]:
        return list(self._contexts.keys())
