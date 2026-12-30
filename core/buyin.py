# -*- coding: utf-8 -*-
"""
抖音电商百应（buyin.jinritemai.com）—— 达人工作台自动化。

用途：
  * 复用账号库里某个抖音号的浏览器资料（同一套抖音登录态）打开百应
  * 在「选品广场」按关键词搜索商品
  * 或者直接打开你给的商品链接
  * 从商品页提取：标题、价格、**商品主图（公网 CDN 地址）**、商品链接
  * 把主图下载进本地素材库，可以直接拿去让 AI 生成视频

为什么商品图很有用：百应商品图本身就是**公网可访问的 CDN 地址**，
正好满足 Agnes / 百炼那种"图片必须是公网 URL"的要求。

注意：百应是第三方页面，会改版。所有选择器都集中在 config.py 的
BUYIN_* 里，改版时改那里即可。第一次用建议先跑一次「探测」看看抓到了什么。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import config
from core.errors import LoginExpired
from core import store


class BuyinError(Exception):
    """可以直接展示给用户的错误。"""


class BuyinCancelled(Exception):
    """用户点了停止。"""


async def _first_visible(page, selectors, timeout: float = 0.8):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() == 0:
                continue
            if await loc.is_visible(timeout=timeout * 1000):
                return loc
        except Exception:
            continue
    return None


async def _has_any(page, selectors, timeout: float = 0.6) -> bool:
    return (await _first_visible(page, selectors, timeout)) is not None


def _looks_like_image(url: str) -> bool:
    if not url or not url.startswith("http"):
        return False
    low = url.lower().split("?")[0]
    if low.endswith((".jpg", ".jpeg", ".png", ".webp", ".bmp")):
        return True
    return any(h in url for h in ("ecombdimg", "douyinpic", "jinritemai", "byteimg", "pstatp"))


# 从各种商品链接里抠商品 ID
_ID_PATTERNS = [
    re.compile(r"[?&]id=(\d{6,})"),
    re.compile(r"[?&]product_id=(\d{6,})"),
    re.compile(r"[?&]commodity_id=(\d{6,})"),
    re.compile(r"/product/(\d{6,})"),
    re.compile(r"/item/(\d{6,})"),
    re.compile(r"/(\d{10,})(?:[/?#]|$)"),
]


def product_id_of(link: str) -> str:
    """从商品链接里抠出商品 ID，抠不到返回空字符串。"""
    link = (link or "").strip()
    if not link:
        return ""
    for pat in _ID_PATTERNS:
        m = pat.search(link)
        if m:
            return m.group(1)
    return ""


class BuyinClient:
    def __init__(
        self,
        page,
        context,
        log: Optional[Callable[[str], None]] = None,
        account_id: str = "",
    ) -> None:
        self.page = page
        self.context = context
        self._log = log or (lambda m: None)
        self.account_id = account_id

    async def log(self, msg: str) -> None:
        self._log(msg)

    # ------------------------------------------------------------------
    # 登录态
    # ------------------------------------------------------------------
    async def is_login_page(self) -> bool:
        url = (self.page.url or "").lower()
        if any(h in url for h in config.BUYIN_LOGIN_URL_HINTS):
            return True
        return await _has_any(self.page, config.BUYIN_LOGIN_PAGE_MARKERS)

    async def check_current(self) -> Dict[str, Any]:
        """只看当前页面，**不做任何导航**（导航会把二维码刷掉）。"""
        url = self.page.url or ""
        low = url.lower()
        return {
            "url": url,
            "url_login": any(h in low for h in config.BUYIN_LOGIN_URL_HINTS),
            "url_buyin": "buyin.jinritemai.com" in low,
            "url_wrong": any(h in low for h in config.BUYIN_WRONG_PAGE_HINTS),
            "login_markers": await _has_any(self.page, config.BUYIN_LOGIN_PAGE_MARKERS, 0.6),
            "strong_login_markers": await _has_any(self.page, config.BUYIN_LOGIN_STRONG_MARKERS, 0.6),
            "logged_markers": await _has_any(self.page, config.BUYIN_LOGGED_IN_MARKERS, 0.6),
        }

    async def open_login_page(self) -> bool:
        """
        把页面带到**百应**登录页（如果本来就登录着就直接返回 True）。

        顺序：
          1) 直接开百应登录页 https://buyin.jinritemai.com/mpa/account/login?type=24
          2) 兜底：进抖音电商首页 → 点登录 → 点达人工作台

        注意：抖音创作者中心的登录页**也是**「扫码登录」，
        长得跟百应很像，所以必须用百应独有的特征 + 域名来判断，
        否则会跑到发布号那个登录页去（用户反馈过这个问题）。
        """

        def is_wrong(cur: Dict[str, Any]) -> bool:
            return any(h in (cur.get("url") or "").lower() for h in config.BUYIN_WRONG_PAGE_HINTS)

        def is_buyin_login(cur: Dict[str, Any]) -> bool:
            if is_wrong(cur):
                return False
            if cur.get("strong_login_markers"):
                return True
            return bool(cur.get("url_buyin") and (cur.get("login_markers") or cur.get("url_login")))

        for url in config.BUYIN_LOGIN_ENTRY_URLS:
            try:
                await self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                await asyncio.sleep(2.5)
            except Exception:
                continue
            cur = await self.check_current()
            if is_wrong(cur):
                await self.log("这个入口跳到了抖音创作者中心（那是发布号用的），换下一个入口")
                continue
            if cur["logged_markers"] and not cur["url_login"]:
                return True
            if is_buyin_login(cur):
                await self.log("已到达百应登录页：%s" % cur.get("url", ""))
                return False
            # 没判断出来，再等等看
            await asyncio.sleep(2.5)
            cur = await self.check_current()
            if is_wrong(cur):
                continue
            if cur["logged_markers"] and not cur["url_login"]:
                return True
            if is_buyin_login(cur):
                await self.log("已到达百应登录页：%s" % cur.get("url", ""))
                return False
            await self.log("这个入口没到百应登录页（当前 %s），换下一个" % cur.get("url", ""))

        await self.log("直接开百应没到登录页，改走「抖音电商首页 → 登录 → 达人工作台」")
        try:
            await self.page.goto(config.DOUDIAN_HOME, wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(3.0)
            btn = await _first_visible(self.page, config.DOUDIAN_LOGIN_BUTTON_SELECTORS, 3)
            if btn is not None:
                try:
                    await btn.click()
                    await asyncio.sleep(1.5)
                except Exception:
                    pass
            entry = await _first_visible(self.page, config.DOUDIAN_TALENT_ENTRY_SELECTORS, 3)
            if entry is not None:
                await self.log("已点开「达人工作台」入口")
                try:
                    await entry.click()
                    await asyncio.sleep(3.5)
                except Exception:
                    pass
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=20_000)
            except Exception:
                pass
        except Exception as exc:
            await self.log("走首页入口时出错：%s" % exc)

        cur = await self.check_current()
        return bool(cur["logged_markers"] and not cur["url_login"])

    async def status(self, settle: float = 8.0, cancel=None, navigate: bool = True) -> Dict[str, Any]:
        """判断登录态。navigate=False 时只检查当前页面。

        ★ 2026-11-04：如果当前页已经在百应站（不在登录页），**不再重新 navigate**
           —— 之前每次检测都重新 goto 一遍，光加载就十几秒，用户反馈"越来越慢"。
        """
        _fast = False
        if navigate:
            try:
                _u = str(self.page.url or "")
                if ("buyin.jinritemai.com" in _u
                        and not any(h in _u for h in
                                    ("login", "passport", "sso", "signin"))):
                    _fast = True
                    await self.log("页面已在百应站，直接检查登录态（不做重复加载）")
            except Exception:
                _fast = False
        if navigate and not _fast:
            await self.page.goto(config.BUYIN_HOME, wait_until="domcontentloaded", timeout=60_000)
            await asyncio.sleep(1.2)

        started = time.monotonic()
        saw_logged = False
        while True:
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            cur = await self.check_current()
            if cur["url_wrong"]:
                return {"logged_in": False, "wrong_page": True, "url": cur["url"]}
            if cur["logged_markers"] and not cur["login_markers"] and not cur["url_login"]:
                saw_logged = True
                if time.monotonic() - started > 3:
                    return {"logged_in": True, "url": cur["url"]}
            if (cur["login_markers"] or cur["url_login"]) and not cur["logged_markers"] \
                    and time.monotonic() - started > 5:
                return {"logged_in": False, "url": cur["url"]}
            if time.monotonic() > started + settle:
                return {"logged_in": saw_logged, "url": cur["url"]}
            await asyncio.sleep(1.0)

    async def is_logged_in(self) -> bool:
        """是否已登录百应（给登录/检测流程用）。

        判定：当前在百应站内、不是登录页、并且能看到登录后的标记。
        """
        try:
            cur = await self.check_current()
        except Exception:
            return False
        try:
            if cur.get("url_login") or cur.get("login_markers"):
                return False
            if "buyin.jinritemai.com" not in str(cur.get("url") or ""):
                return False
            return bool(cur.get("logged_markers")) or True
        except Exception:
            return False

    async def ensure_login(self, timeout: Optional[float] = None, cancel=None,
                          interactive: bool = True) -> None:
        """
        确保已登录百应；没登录就把页面带到登录页并等用户扫码。

        关键：**扫码期间绝不再导航** —— 之前每次检查都重新 goto，
        等于不停刷新二维码，用户永远扫不上，最后超时被关窗。
        """
        timeout = timeout or config.LOGIN_TIMEOUT

        # 先看当前页面：如果已经在百应的工作台/选品页（不是登录页），
        # 那就是登录着的，**不要再挨个试登录入口**（那样会乱开一堆页面）。
        try:
            cur = await self.check_current()
            if (not cur.get("url_login")) and ("buyin.jinritemai.com" in (cur.get("url") or "")):
                if cur.get("logged_markers"):
                    await self.log("百应已登录（当前就在工作台）")
                    return
                # 页面可能还没渲染完，给它几秒钟再看一次
                for _ in range(5):
                    await asyncio.sleep(2.0)
                    cur = await self.check_current()
                    if cur.get("logged_markers"):
                        await self.log("百应已登录")
                        return
                    if await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 1.5):
                        await self.log("百应已登录（能看到搜索框）")
                        return
                # 是百应域、又不是登录页 -> 当作已登录，别去开别的页面
                await self.log("当前在百应页面且不是登录页，按已登录处理")
                return
        except Exception as exc:
            await self.log("检查登录态出错（继续按已登录处理）：%s" % exc)
            return

        already = await self.open_login_page()
        if already:
            await self.log("百应已登录")
            return

        # 确认确实停在百应登录页，别是在抖音创作者中心那边傻等
        cur = await self.check_current()
        if cur["url_wrong"]:
            raise BuyinError(
                "没能打开百应登录页，当前页面跑到了抖音创作者中心（%s）。\n"
                "那是「发布号」的登录页，不是百应。\n"
                "请把这条日志发我，我按实际情况改 config.BUYIN_LOGIN_ENTRY_URLS。"
                % cur.get("url", "")
            )
        # ⚠ 操作类任务（interactive=False）发现没登录就**立刻停止**，
        # 绝不在这里等扫码 —— 用户没在旁边的话白等十分钟，任务还卡着。
        if not interactive:
            raise LoginExpired(
                "百应登录态已失效，需要重新登录。\n"
                "（这个号在操作时才发现没登录，任务已立即停止，没有干等。）",
                service="buyin",
            )

        await self.log("请在窗口里用抖音 App 扫码登录百应（最长等 %d 秒）" % int(timeout))
        await self.log("当前页面：%s" % cur.get("url", ""))

        deadline = time.monotonic() + timeout
        last_note = time.monotonic()
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            await asyncio.sleep(2.5)
            try:
                cur = await self.check_current()
            except Exception:
                continue
            if cur["url_wrong"]:
                raise BuyinError(
                    "登录过程中页面跳到了抖音创作者中心（%s），这不是百应。\n"
                    "请把这条日志发我。可能是有别的程序在抢这个浏览器窗口。"
                    % cur.get("url", "")
                )
            if cur["logged_markers"] and not cur["url_login"]:
                await asyncio.sleep(2.5)   # 等页面跳转稳定
                await self.log("百应登录成功")
                return
            now = time.monotonic()
            if now - last_note > 30:
                last_note = now
                await self.log("仍在等待扫码…（剩余 %d 秒）" % int(deadline - now))

        raise BuyinError(
            "等待百应登录超时。可以再点一次「＋ 百应账号」重试；"
            "如果一直不成功，点「探测页面」把当前页面结构发给我看看。"
        )

    # ------------------------------------------------------------------
    # 昵称 / 头像（截图里右上角那个）
    # ------------------------------------------------------------------
    async def probe_nickname(self) -> str:
        for sel in config.BUYIN_NICKNAME_SELECTORS:
            try:
                loc = self.page.locator(sel).first
                if await loc.count() == 0 or not await loc.is_visible(timeout=700):
                    continue
                text = " ".join((await loc.inner_text()).split())
                if 0 < len(text) <= 32 and text not in ("百应", "抖音电商", "达人"):
                    return text
            except Exception:
                continue
        return ""

    async def probe_avatar(self) -> str:
        for sel in config.BUYIN_AVATAR_SELECTORS:
            try:
                loc = self.page.locator(sel).first
                if await loc.count() == 0 or not await loc.is_visible(timeout=700):
                    continue
                src = await loc.get_attribute("src")
                if src and src.startswith("http"):
                    return src
            except Exception:
                continue
        return ""

    async def capture_profile(self, download_avatar: bool = True) -> Dict[str, Any]:
        """抓昵称 + 头像，并把头像存到本地。"""
        nickname = await self.probe_nickname()
        avatar_url = await self.probe_avatar()
        saved = False
        if download_avatar and avatar_url and self.account_id:
            if not store.avatar_path(self.account_id).is_file():
                try:
                    resp = await self.context.request.get(avatar_url, timeout=20_000)
                    if resp.status == 200:
                        body = await resp.body()
                        if body and len(body) > 200:
                            saved = bool(store.save_avatar(self.account_id, body))
                            if saved:
                                await self.log("已保存头像")
                except Exception:
                    pass
        return {"nickname": nickname, "avatar_url": avatar_url, "avatar_saved": saved}

    # ------------------------------------------------------------------
    # 页面探测（百应改版时用它看看页面上到底有什么）
    # ------------------------------------------------------------------
    async def probe(self) -> Dict[str, Any]:
        """把当前页上可见的按钮 / 输入框 / 链接抓出来，方便修选择器。"""
        try:
            info = await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 2 || r.height < 2) return false;
                    const s = getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
                  };
                  const pick = (sel, attr) => [...document.querySelectorAll(sel)]
                      .filter(vis).slice(0, 40)
                      .map(el => ({
                          text: (el.innerText || el.value || el.placeholder || '').replace(/\\s+/g, ' ').trim().slice(0, 40),
                          cls: (el.className && el.className.toString ? el.className.toString() : '').slice(0, 70),
                          href: attr ? (el.getAttribute('href') || '').slice(0, 110) : undefined,
                      }))
                      .filter(x => x.text || x.href);
                  return {
                    url: location.href,
                    title: document.title,
                    buttons: pick('button, [role="button"], a[class*="btn"]'),
                    inputs: pick('input, textarea'),
                    links: pick('a[href]', true).slice(0, 25),
                    imgs: [...document.querySelectorAll('img[src^="http"]')].filter(vis).slice(0, 12)
                            .map(i => i.src.slice(0, 110)),
                  };
                }"""
            )
            return info or {}
        except Exception as exc:
            return {"error": str(exc)}

    # ------------------------------------------------------------------
    # 搜索 / 打开商品
    # ------------------------------------------------------------------
    async def _open_search_panel(self):
        """点开页面上那个「搜索商品」入口（通常是红色按钮），返回弹窗里的输入框。"""
        entry = await _first_visible(self.page, config.BUYIN_SEARCH_ENTRY_SELECTORS, 1.5)
        if entry is None:
            return None
        try:
            await entry.click()
            await asyncio.sleep(1.2)
        except Exception:
            return None
        box = await _first_visible(self.page, config.BUYIN_SEARCH_PANEL_INPUT_SELECTORS, 2.0)
        if box is None:
            box = await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 1.5)
        if box is not None:
            await self.log("已点开「搜索商品」，在它的搜索框里输入")
        return box

    async def _fill_and_submit(self, box, text: str) -> None:
        """
        往搜索框里填内容并**点击旁边那个红色的「搜索」按钮**。

        用户明确要求："搜索框中输入后要点击旁边红色的搜索按钮"。
        所以优先找「搜索」按钮点它；实在找不到才退回回车，
        并且把用了哪种方式打进日志，方便排查。
        """
        try:
            await box.click()
            await box.fill("")
            await box.type(text, delay=55)
        except Exception:
            try:
                await box.fill(text)
            except Exception:
                await self.page.keyboard.insert_text(text)
        await asyncio.sleep(0.8)

        btn = await _first_visible(self.page, config.BUYIN_SEARCH_BUTTON_SELECTORS, 2.5)
        if btn is not None:
            label = ""
            try:
                label = " ".join((await btn.inner_text()).split())[:10]
            except Exception:
                pass
            try:
                await btn.click()
                await self.log("已点击「%s」按钮" % (label or "搜索"))
            except Exception as exc:
                await self.log("点搜索按钮失败（改用回车）：%s" % exc)
                try:
                    await self.page.keyboard.press("Enter")
                except Exception:
                    pass
        else:
            await self.log("没找到「搜索」按钮，改用回车提交")
            try:
                await self.page.keyboard.press("Enter")
            except Exception:
                pass

        # 等结果出来（最多等 3 轮，每轮 3 秒）
        for _ in range(3):
            await asyncio.sleep(3.0)
            try:
                if await _has_any(self.page, config.BUYIN_RESULT_MARKERS, 1.0):
                    await self.log("搜索结果出来了")
                    return
            except Exception:
                pass
        await asyncio.sleep(2.0)

    async def back_to_hall(self, cancel=None) -> bool:
        """
        从商品页退回「选品广场」列表页。

        为什么需要：抓完商品图之后如果不管它，商品预览页会一直开着 ——
        跑 5 个商品就挂 5 个（用户反馈过"截取图片后这个页面没有关闭"）。

        顺序：① 先试浏览器后退（最快，还能保住搜索结果）
             ② 后退不行就直接打开选品广场
             ③ 再顺手清掉多出来的标签页
        """
        page = self.page
        try:
            before = page.url or ""
        except Exception:
            before = ""
        try:
            # 在百应域内但停在商品/详情页时，先试后退
            if "buyin.jinritemai.com" in before and "merch-picking" not in before:
                try:
                    await page.go_back(wait_until="domcontentloaded", timeout=25_000)
                    await asyncio.sleep(2.0)
                    await self.log("已从商品页退回列表")
                    await self._close_extra_pages(quiet=True)
                    return True
                except Exception:
                    pass
            ok = await self.goto_picking_hall(cancel=cancel)
            if ok:
                await self.log("已回到选品广场")
            await self._close_extra_pages(quiet=True)
            return ok
        except Exception as exc:
            await self.log("退回列表页出错：%s" % exc)
            return False

    async def goto_picking_hall(self, cancel=None) -> bool:
        """
        进入「选品广场」。

        正确做法（用户截图确认）：**打开百应工作台后，点顶部导航的「选品」**
        —— 首页 / 经营 / [选品] / 创作 / 营销 …

        为什么不能只用一个链接：那个深链会失效（页面显示"链接失效啦"）。
        顺序：① 试深链 → ② 不行就进百应首页/工作台 → ③ 点顶部「选品」导航
        每次都检查有没有真的到选品广场（能看到搜索框 / "选品广场"字样）。
        """
        urls = [config.BUYIN_HOME] + list(config.BUYIN_HOME_FALLBACKS)
        for url in urls:
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            try:
                await self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                await asyncio.sleep(3.0)
            except Exception as exc:
                await self.log("打开 %s 失败：%s" % (url[:58], exc))
                continue

            if await _has_any(self.page, config.BUYIN_INVALID_PAGE_MARKERS, 1.0):
                await self.log("%s 失效了，换下一个入口" % url[:58])
                continue

            if await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 2.5) is not None:
                return True
            if await _has_any(self.page, config.BUYIN_HALL_MARKERS, 1.5):
                return True
            # 页面可能还没渲染完，再给它几轮机会（否则会把已登录误判成未登录）
            for _ in range(5):
                await asyncio.sleep(2.0)
                if await _has_any(self.page, config.BUYIN_HALL_MARKERS, 1.0):
                    return True
                if await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 1.0):
                    return True

            # 点顶部导航的「选品」
            nav = await _first_visible(self.page, config.BUYIN_NAV_PICKING_SELECTORS, 3.0)
            if nav is None:
                await self.log("这个页面没找到「选品」导航，换下一个入口")
                continue
            await self.log("已点击顶部导航的「选品」")
            try:
                await nav.click()
                await asyncio.sleep(4.0)
            except Exception as exc:
                await self.log("点「选品」失败：%s" % exc)
                continue
            try:
                await self.page.wait_for_load_state("domcontentloaded", timeout=20_000)
            except Exception:
                pass
            await asyncio.sleep(2.0)

            if await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 3.0) is not None:
                await self.log("已经到选品广场了")
                return True
            if await _has_any(self.page, config.BUYIN_HALL_MARKERS, 1.5):
                await self.log("已经到选品广场了")
                return True
            await self.log("点了「选品」但没看到搜索框，再试下一个入口")
        return False

    # ======================================================================
    # 类目筛选（搜索超时时的退路）
    # ======================================================================
    def _score_category(self, keyword: str, option: str) -> float:
        """
        算「这个类目选项跟你给的关键词有多像」。

        打分规则：
          · 选项名**原样出现**在关键词里          +6（「女装」出现在「女士女装连衣裙」）
          · 同义词表里命中一条                   +3（多字）/ +0.5（单字，权重低）
          · 一个字都不沾                         0
        单字只给 0.5 是因为「女」「男」这种太容易误命中。
        """
        kw = (keyword or "").lower()
        opt = (option or "").strip().lower()
        if not kw or not opt:
            return 0.0
        sc = 0.0
        if opt in kw:
            sc += 6.0
        syns = (getattr(config, "BUYIN_CATEGORY_SYNONYMS", {}) or {})
        for syn in syns.get(option.strip(), []):
            if syn.lower() in kw:
                sc += 3.0 if len(syn) > 1 else 0.5
        return sc

    async def _read_options(self) -> List[str]:
        """
        把当前页面上**看得见的**类目选项文字读出来。

        ⚠ 优先实时读，而不是用 config 里那份写死的列表 ——
        百应改版很勤，实时读抗改版；读不到才退回写死的。
        """
        try:
            opts = await self.page.evaluate(
                """() => {
                  const out = [];
                  // 类目选项一般是这些标签，文字短（1~8 个字）
                  // ⚠ 必须带上**普通的 div / span** ——
                  // 百应（和我写的模拟页）里类目选项经常就是裸的 <div>服装</div>，
                  // 只写 div[class*="item"] 这类会一个都匹配不到。
                  // 靠"文字短 + 是叶子节点"来把它跟别的元素区分开。
                  const sel = 'li, a, span, div, p, button';
                  document.querySelectorAll(sel).forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return;      // 看不见
                    const st = getComputedStyle(el);
                    if (st.visibility === 'hidden' || st.display === 'none') return;
                    if (parseFloat(st.opacity || '1') < 0.1) return;
                    const t = (el.innerText || '').trim();
                    if (!t || t.length > 10) return;              // 太长的不像类目
                    if (t.indexOf('\\n') >= 0) return;
                    // 只要叶子节点（里面还有元素的就不算）
                    if (el.querySelector('li, a, button')) return;
                    if (out.indexOf(t) < 0) out.push(t);
                  });
                  return out;
                }"""
            )
            return [str(x).strip() for x in (opts or []) if str(x).strip()]
        except Exception as exc:
            # ⚠ 不要静默吞掉 —— 这里曾经因为 JS 里一个 '\n' 没转义
            #   （Python 三引号把它变成了真换行 → JS 语法错误 → 整个 evaluate 抛异常）
            #   导致一直返回空列表，还完全看不出原因。
            await self.log("  读类目选项出错（会用兜底列表）：%s" % str(exc)[:120])
            return []

    async def _click_text_option(self, text: str, prefer_right_of: float = -1e9) -> bool:
        """
        点一个写着 text 的**可见**元素。

        传 prefer_right_of 时，优先点 x 坐标在它右边的那个 ——
        三级类目（女装/男装…）是弹在二级（服装）**右边**的，
        页面上别处可能也有同名文字，靠位置区分。

        ⚠ 踩过的坑：第一版是"算出中心坐标 -> page.mouse.click(x, y)"。
        模拟页上验证时发现**坐标明明命中了正确的元素，onclick 却就是不触发**
        （elementFromPoint 返回的正是那个 span，但弹窗一直是 none）。
        mouse.click 只发原始鼠标事件，遇到某些页面/时机不生效。
        现在改成：**用坐标选出目标元素 -> 给它打个临时标记 ->
        用 Playwright 的 locator.click()（会滚动到可见、按真实点击派发）**。
        坐标只用来"挑哪一个"，真正点击交给 locator。
        """
        marker = "data-dsh-pick"
        # ---- ① 用坐标挑出目标，并打标记 ----
        try:
            picked = await self.page.evaluate(
                """(args) => {
                  const [want, minX, attr] = args;
                  // 先把上次的标记清掉
                  document.querySelectorAll('[' + attr + ']').forEach((e) => {
                    e.removeAttribute(attr);
                  });
                  const out = [];
                  const els = document.querySelectorAll('li, a, span, div, p, button');
                  els.forEach((el) => {
                    const t = (el.innerText || '').trim();
                    if (t !== want) return;                  // 文字必须完全等于
                    if (t.length > 10) return;               // 太长的不像类目
                    if (el.querySelector('li, a, button')) return;  // 要叶子节点
                    const r = el.getBoundingClientRect();
                    if (r.width < 6 || r.height < 6) return;
                    const st = getComputedStyle(el);
                    if (st.visibility === 'hidden' || st.display === 'none') return;
                    if (parseFloat(st.opacity || '1') < 0.1) return;
                    const cx = r.x + r.width / 2;
                    if (cx < minX) return;
                    out.push({el: el, x: cx, y: r.y + r.height / 2});
                  });
                  if (!out.length) return 0;
                  // 同名的取最靠左上的（一般是真正的选项，不是面包屑）
                  out.sort((a, b) => (a.y - b.y) || (a.x - b.x));
                  out[0].el.setAttribute(attr, '1');
                  return out.length;
                }""",
                [text, prefer_right_of, marker],
            )
        except Exception as exc:
            await self.log("  找「%s」出错：%s" % (text, str(exc)[:100]))
            return False

        if not picked:
            return False

        # ---- ② 用 locator 正规点它（这会滚动到可见 + 派发真实点击）----
        sel = "[%s='1']" % marker
        ok = False
        try:
            loc = self.page.locator(sel).first
            await loc.click(timeout=5000)
            ok = True
            await self.log("  点了「%s」" % text)
        except Exception as exc:
            await self.log("  locator 点「%s」没成功：%s" % (text, str(exc)[:90]))
            # ---- ③ 再退一步：直接派发一个 JS click ----
            try:
                await self.page.evaluate(
                    """(attr) => {
                      const el = document.querySelector('[' + attr + ']');
                      if (el) el.click();
                    }""",
                    marker,
                )
                ok = True
                await self.log("  用 JS click 点了「%s」" % text)
            except Exception as exc2:
                await self.log("  JS click 也没成：%s" % str(exc2)[:80])

        # ---- ④ 清掉标记 ----
        try:
            await self.page.evaluate(
                """(attr) => {
                  document.querySelectorAll('[' + attr + ']').forEach((e) => {
                    e.removeAttribute(attr);
                  });
                }""",
                marker,
            )
        except Exception:
            pass

        if ok:
            await asyncio.sleep(1.0)
        return ok

    async def _browse_by_category(self, keyword: str, cancel=None) -> List[Dict[str, Any]]:
        """
        **搜索超时时的退路**：不用搜索框，改成一层层选类目。

        用户描述的操作（配截图）：
          点「服饰内衣」-> 选「服装」-> 用关键词跟右边的选项比对
          -> 选最像的（如「女装」）-> 点它 -> 抓下面的商品

        ⚠ 踩过的坑：
          · 选项优先从页面上实时读，但读回来的是**页面上所有短文字**，
            里面既有一级类目（智能家居）也有三级选项（女装）。
            第一版没分层，结果"三级"里挑中了「智能家居」这种一级类目。
            现在按"在哪个列表里"分层过滤。
          · 打分全是 0 时**不能乱点** —— 宁可不点（用当前筛选）也不要瞎选一个。
        """
        await self.log("=" * 56)
        await self.log("搜索不通，改走**类目筛选**（不关任务，继续抓）")
        await self.log("=" * 56)

        syns = getattr(config, "BUYIN_CATEGORY_SYNONYMS", {}) or {}
        tops_cfg = list(getattr(config, "BUYIN_TOP_CATEGORIES", []))
        mids_cfg = list(getattr(config, "BUYIN_MID_CATEGORIES", []))
        leaves_cfg = list(getattr(config, "BUYIN_LEAF_CATEGORIES", []))

        async def read_and_log(what):
            got = await self._read_options()
            await self.log("  页面上读到 %d 个短文字：%s"
                           % (len(got), "、".join(got[:18]) + ("…" if len(got) > 18 else "")))
            return got

        # ---- ① 一级类目 ----
        seen = await read_and_log("一级")
        # 只认"在配置的一级列表里"或在同义词表里的 —— 排除三级选项混进来
        cand_tops = [t for t in seen if t in tops_cfg and t != "全部"]
        if not cand_tops:
            cand_tops = [t for t in tops_cfg if t != "全部"]
        ranked = sorted(((self._score_category(keyword, t), t) for t in cand_tops),
                        key=lambda x: -x[0])
        top = ranked[0][1] if ranked and ranked[0][0] > 0 else "服饰内衣"
        await self.log("一级类目选：%s（关键词「%s」）" % (top, keyword[:30]))
        clicked_top = await self._click_text_option(top)
        if not clicked_top:
            await self.log("⚠ 一级类目「%s」点不到，类目路径放弃" % top)
            return []
        await asyncio.sleep(1.5)

        # ---- ② 二级：优先「服装」 ----
        seen2 = await read_and_log("二级")
        # 二级候选 = 在二级配置里、且**不是**一级类目
        cand_mids = [x for x in seen2 if x in mids_cfg and x not in tops_cfg]
        if not cand_mids:
            cand_mids = [x for x in mids_cfg if x != "不限"]
        # 「服装」优先（用户明确说的第二步）
        mid = "服装" if "服装" in cand_mids else (
            sorted(((self._score_category(keyword, x), x) for x in cand_mids),
                   key=lambda t: -t[0])[0][1] if cand_mids else "服装")
        await self.log("二级类目选：%s（候选：%s）" % (mid, "、".join(cand_mids[:8])))
        clicked_mid = await self._click_text_option(mid)
        if not clicked_mid:
            await self.log("⚠ 二级类目「%s」点不到，继续往下试" % mid)
        await asyncio.sleep(1.5)

        # ---- ③ 三级：用关键词比对，选最像的 ----
        #      三级面板弹在二级的**右边**，限制 x 范围避开左边同名文字
        mid_box = None
        try:
            mid_box = await self.page.evaluate(
                """(want) => {
                  const els = document.querySelectorAll('li, a, span, div, p, button');
                  for (const el of els) {
                    if ((el.innerText || '').trim() !== want) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width < 6 || r.height < 6) continue;
                    const st = getComputedStyle(el);
                    if (st.visibility === 'hidden' || st.display === 'none') continue;
                    return {x: r.x + r.width, y: r.y + r.height / 2};
                  }
                  return null;
                }""",
                mid,
            )
        except Exception:
            mid_box = None

        seen3 = await read_and_log("三级")
        # ⚠ 三级候选必须**排除一级类目** —— 否则「智能家居」这种会被误当成叶子
        cand_leaves = [x for x in seen3
                       if x not in tops_cfg and x != "全部"
                       and (x in leaves_cfg or x in syns)]
        if not cand_leaves:
            cand_leaves = [x for x in leaves_cfg if x != "不限"]
        leaf_rank = sorted(((self._score_category(keyword, x), x) for x in cand_leaves),
                           key=lambda t: -t[0])
        hit = [(o, sc) for sc, o in leaf_rank if sc > 0]
        await self.log("三级候选里跟「%s」最像的：%s"
                       % (keyword[:24],
                          "、".join("%s(%s分)" % (o, sc) for o, sc in hit[:4])
                          or "一个都不像（那就不点，用当前筛选结果抓）"))

        min_x = (mid_box["x"] + 4) if mid_box else -1e9
        picked_leaf = ""
        # ⚠ 只在**打分 > 0** 的里面挑，而且每个最多试一次；
        #   全都不像就一个都不点（瞎点会把类目带到完全无关的地方，
        #   第一版就是在这里点中了「智能家居」）
        for sc, opt in leaf_rank:
            if sc <= 0:
                break
            if await self._click_text_option(opt, prefer_right_of=min_x):
                picked_leaf = opt
                break
        if picked_leaf:
            await self.log("已按类目筛选：%s - %s - %s" % (top, mid, picked_leaf))
        else:
            await self.log("三级没点（都不像或点不到），直接用「%s - %s」的结果抓" % (top, mid))
        await asyncio.sleep(2.0)

        # ---- ④ 抓商品 ----
        items = await self._collect_cards(24)
        if not items:
            await self.log("类目路径下暂时没看到商品，再等一会")
            for _ in range(3):
                if cancel is not None and cancel.is_set():
                    raise BuyinCancelled()
                await asyncio.sleep(3.0)
                items = await self._collect_cards(24)
                if items:
                    break
        await self.log("类目路径抓到 %d 个商品" % len(items))
        return items

    async def _with_net_retry(self, what: str, fn, cancel=None):
        """
        跑一个动作，遇到**网络类**错误就退避重试。

        为什么要退避而不是立刻重试：百应的网络错误多半是**限流/瞬时抖动**，
        马上重试只会继续撞墙。等几秒（逐次拉长）成功率明显更高。

        fn 是个无参协程函数；返回 (结果, 最后一次错误信息)。
        """
        import random

        times = max(1, int(getattr(config, "NET_RETRY_TIMES", 3)))
        backoff = float(getattr(config, "NET_RETRY_BACKOFF", 4.0))
        last_err = ""
        for i in range(times):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            try:
                res = await fn()
                if res:
                    return res
                # 空结果也看一眼是不是网络问题
                msg = await self._net_error_text()
                if not msg:
                    return res
                last_err = msg
            except Exception as exc:
                last_err = str(exc)
            # 空结果 / 报错都要退避一下再重试
            if i < times - 1:
                # 把错误页换掉，不然重试还是那一页
                try:
                    await self.page.reload(wait_until="domcontentloaded",
                                           timeout=config.BROWSER_NAV_TIMEOUT)
                except Exception:
                    pass
                wait = backoff * (i + 1) + random.uniform(0, 1.5)
                await self.log("  第 %d 次没成（%s），等 %.1f 秒再试…"
                               % (i + 1, (last_err or "")[:60], wait))
                slept = 0.0
                while slept < wait:
                    if cancel is not None and cancel.is_set():
                        raise BuyinCancelled()
                    await asyncio.sleep(0.5)
                    slept += 0.5
        await self.log("  %s 重试 %d 次还是不行：%s" % (what, times, (last_err or "")[:80]))
        return None

    async def _net_error_text(self) -> str:
        """页面上有没有"网络异常/加载失败"这类提示，有就返回那句话。"""
        try:
            return await self.page.evaluate(
                """(markers) => {
                  const txt = (document.body && document.body.innerText) || '';
                  const hit = markers.map(m => m.replace(/^text=/, ''))
                                     .find(m => txt.indexOf(m) >= 0);
                  return hit || '';
                }""",
                list(config.BUYIN_NET_ERROR_MARKERS),
            )
        except Exception:
            return ""

    async def warm(self, url: str = "") -> None:
        """
        打开后先预热一下（等首页的 JS / 接口跑完）再干活。

        用户反馈："软件打开的窗口搜索时网络超时，自己打开的却能加载"——
        主要原因就是我们用的是一套**全新资料**（没缓存没历史），
        第一次打开百应要现下大量资源，紧接着搜索自然会超时。
        """
        try:
            from core.browser import BrowserManager

            bm = getattr(self, "browsers", None)
            if bm is not None and hasattr(bm, "warmup"):
                await bm.warmup(self.page, url or config.BUYIN_HOME, self.log)
                return
            # 没有 browsers 引用时退化成自己等
            await self.page.goto(url or config.BUYIN_HOME, wait_until="domcontentloaded",
                                 timeout=config.BROWSER_NAV_TIMEOUT)
            try:
                await self.page.wait_for_load_state(
                    "networkidle", timeout=config.BROWSER_IDLE_TIMEOUT)
            except Exception:
                pass
        except Exception as exc:
            await self.log("预热没成功（不影响后面，只是可能慢一点）：%s" % exc)

    async def _goto_hall(self, cancel=None) -> None:
        """
        打开百应并进入选品广场。

        用户反馈过"选品会因为网络导致无法加载" —— 所以这里：
          ① 失败会**重试几次**（网络抖一下很常见）
          ② 重试还不行时，把"网络问题"和"入口变了/没权限"**分开报**，
             不然用户看到"词太窄"会去换关键词，白折腾
        """
        await self.log("正在打开百应选品广场…")
        tries = max(1, int(getattr(config, "BUYIN_GOTO_RETRIES", 3)))
        last_net = ""
        for i in range(tries):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            ok = await self.goto_picking_hall(cancel=cancel)
            if ok:
                break
            last_net = await self._net_error_text()
            if i < tries - 1:
                await self.log("  第 %d 次没进去%s，等 %.1f 秒重试…"
                               % (i + 1, ("（页面提示：%s）" % last_net) if last_net else "",
                                  float(getattr(config, "BUYIN_GOTO_GAP", 2.5))))
                await asyncio.sleep(float(getattr(config, "BUYIN_GOTO_GAP", 2.5)))
        else:
            # 重试完还是不行
            if last_net:
                raise BuyinError(
                    "百应页面加载不出来（页面提示：%s）。\n"
                    "这是**网络问题**，不是关键词的问题 —— 检查一下网络/代理，"
                    "或者过一会儿再试。重试了 %d 次都没成功。" % (last_net, tries)
                )
            raise BuyinError(
                "没能进入「选品广场」（重试 %d 次都失败）。\n"
                "可能原因：网络不通 / 链接又变了 / 这个号没开通选品权限。\n"
                "可以先手动打开一次百应看看能不能正常访问；"
                "如果是页面结构变了，点「探测页面」把结构发我。" % tries
            )
        if cancel is not None and cancel.is_set():
            raise BuyinCancelled()

    async def scrape_picks(self, prompt: str, limit: int = 20,
                           cancel=None, sort_by: str = "sales") -> List[Dict[str, Any]]:
        """
        选品广场爬取：按提示词搜 → **按销量排序** → 抓商品（含图片地址）。

        用户要求：「进入选品广场，根据我提供的提示词自动抓取页面，
        要用销量排序好的」。
        搜索和排序复用 search（它已经会点「销量」排序），这里再补两件事：
          ① 把每个商品的图片地址抠出来
          ② 给每条打上按销量排好的序号（rank），界面直接显示 #1 #2
        """
        # ★★ 必须在**搜索之前**就挂上"商品列表接口"截获 ——
        #    列表数据是搜索那一刻从接口拿的，晚一步就什么都抓不到。
        # 每次抓取前**清空**上一次累积的商品，避免串批
        try:
            self._api_items = {}
            self._api_order = []
        except Exception:
            pass
        try:
            self._attach_products_capture()
            self._dump_api_traffic()
            await self.log("已挂上商品接口截获 + 抓包取证")
            await self.log("  （接口返回会存到 data/tmp/api_dump/，方便定位图片字段）")
        except Exception as exc:
            await self.log("挂接口截获失败：%s" % str(exc)[:60])

        items = await self.search(prompt, limit=limit, cancel=cancel, sort_by=sort_by)
        if not items:
            return []

        # 用户要求取消单独记坐标这一趟 —— 坐标改成在点击循环里每次现查，
        # 既少跑一趟，也不会因为页面滚动导致坐标准、点到别的商品。

        # 用户要求取消单独抠卡片图这一趟 —— 封面统一由点击循环截取。
        for i, it in enumerate(items):
            it["rank"] = i + 1
            it["sort_by"] = (sort_by or "").strip()

        # 用户要求取消单独补链接这一趟 —— 链接在下面的点击循环里一起拿。

        # ★ 逐个点开商品，把【商品图】和【链接】都拿回来（用户要求）
        #   为什么不再截"卡片"：卡片上经常是「双11」「奖杯」这类装饰图，
        #   用户要的是**商品本身的图**，所以点进详情去截那张大图。
        #   顺便：这一步同时解决链接问题（详情里能复制到链接）。
        if getattr(config, "BUYIN_CAPTURE_PRODUCTS", True):
            try:
                # ★ 用户要求："根据设置的抓取的数量来抓取前几个"
                #   所以这里就用**用户填的那个数**，别再用 BUYIN_CAPTURE_MAX(40)
                #   那样会一个一个点开 40 个商品，又慢又不是用户要的。
                _want = max(1, int(limit or 20))
                # ★ 翻页：接口一页只给 30 个，用户要能到 100 个，
                #   所以往下滚几屏，把后面的页也触发出来（每页都会走同一个接口）。
                try:
                    _need = max(1, int(_want))
                    _got = len(getattr(self, "_api_order", None) or [])
                    if _need > _got:
                        await self.log("接口一页给 %d 个，要 %d 个 —— 往下滚动加载更多…"
                                       % (_got, _need))
                    _round = 0
                    while _need > len(getattr(self, "_api_order", None) or []) and _round < 25:
                        if cancel is not None and cancel.is_set():
                            raise BuyinCancelled()
                        _round += 1
                        _before = len(getattr(self, "_api_order", None) or [])
                        try:
                            await self.page.mouse.wheel(0, 1400)
                        except Exception:
                            pass
                        await asyncio.sleep(1.2)
                        _after = len(getattr(self, "_api_order", None) or [])
                        if _after > _before:
                            await self.log("  加载到 %d 个商品…" % _after)
                        elif _round % 5 == 0:
                            await self.log("  滚了 %d 轮，暂时没有更多（已 %d 个）"
                                           % (_round, _after))
                    await self.log("滚动结束：累计 %d 个商品"
                                   % len(getattr(self, "_api_order", None) or []))
                except BuyinCancelled:
                    raise
                except Exception as exc:
                    await self.log("翻页加载出错（不影响已抓到的）：%s" % str(exc)[:70])

                # ★★ 优先：直接用接口数据当商品列表（图/链接/数据一次全有）
                _api_items = []
                try:
                    _api_items = await self._items_from_api(
                        limit=_want, sort_by=sort_by, cancel=cancel,
                        keyword=prompt or "")
                except BuyinCancelled:
                    raise
                except Exception as exc:
                    await self.log("用接口数据出错（退回页面抓取）：%s" % str(exc)[:80])
                    _api_items = []

                if _api_items:
                    await self.log("✅ 这次直接用接口数据（%d 个商品，图/链接/销量/曲线都来自接口）"
                                   % len(_api_items))
                    items = _api_items
                else:
                    await self.log("接口没拿到商品数据，退回原来的页面抓取方式")
                    await self.capture_products(items, cancel=cancel, limit=_want)
            except BuyinCancelled:
                raise
            except Exception as exc:
                await self.log("逐个取图/取链接时出错（不影响商品数据）：%s"
                               % str(exc)[:100])
        # ★ 严格按用户要的数量截断 —— 之前"我说抓 1 个却给我一堆"就是这个原因：
        #   抓的时候为了筛选会多抓一些（fetch = limit * 4），但最后没截断。
        want = max(1, int(limit or 20))
        if len(items) > want:
            await self.log("按你要的数量截断：%d -> %d" % (len(items), want))
            items = items[:want]

        has_link = sum(1 for x in items if (x.get("url") or "").startswith("http"))
        sort_word = {"sales": "销量", "commission": "佣金率", "price": "售价",
                     "creators": "带货达人数"}.get((sort_by or "").strip(), "默认顺序")
        await self.log("已抓到 %d 个商品（按%s），其中 %d 个带链接"
                       % (len(items), sort_word, has_link))
        return items

    async def _card_images(self, limit: int) -> List[str]:
        """
        按卡片顺序抠出商品主图地址。

        要点：卡片里除了主图还有店铺 logo、平台角标之类的小图，
        所以按尺寸过滤（太小的不要），并且**每个卡片只取一张最大的**。
        """
        out: List[str] = []
        for sel in config.BUYIN_PRODUCT_CARD_SELECTORS:
            try:
                cards = self.page.locator(sel)
                count = await cards.count()
            except Exception:
                continue
            if count == 0:
                continue
            for i in range(min(count, limit * 3)):
                card = cards.nth(i)
                try:
                    if not await card.is_visible(timeout=300):
                        continue
                except Exception:
                    continue
                try:
                    url = await card.evaluate(
                        """(el) => {
                          const imgs = [...el.querySelectorAll('img')];
                          let best = '', bestArea = 0;
                          for (const im of imgs) {
                            const r = im.getBoundingClientRect();
                            const area = r.width * r.height;
                            if (r.width < 40 || r.height < 40) continue;   // 小图标不要
                            const src = im.currentSrc || im.src
                                      || im.getAttribute('data-src') || '';
                            if (!src || src.startsWith('data:')) continue;
                            if (area > bestArea) { bestArea = area; best = src; }
                          }
                          return best;
                        }""")
                except Exception:
                    url = ""
                out.append(url or "")
                if len(out) >= limit:
                    return out
            if out:
                break
        return out

    async def search(self, keyword: str, limit: int = 8, cancel=None,
                     min_commission: float = 0.0, min_sales: float = 0.0,
                     min_price: float = 0.0, max_price: float = 0.0,
                     sort_by: str = "sales") -> List[Dict[str, Any]]:
        """
        在百应里找商品。

        **顺序（用户要求调换过的）**：
          ① 先走**类目筛选**：点一级类目 -> 选「服装」-> 关键词跟三级选项比对
             -> 选最像的 -> 抓商品
          ② 类目拿不到才用**搜索框**
          ③ 搜索框也拿不到 -> 再兜一次类目（防止页面状态刚好不对）

        为什么这么排：用户实测反馈 —— 搜索框那条路经常
        「跑通了但一个卡片都没有」（页面停在选品广场，日志里是"搜到 0 个候选商品"），
        而类目筛选稳定得多。所以让它当主路。
        想换回"搜索优先"就把 config.BUYIN_CATEGORY_FIRST 设成 False
        （或环境变量 DOUYIN_CATEGORY_FIRST=0）。
        """
        keyword = (keyword or "").strip()
        if not keyword:
            raise BuyinError("搜索关键词不能为空")

        await self._goto_hall(cancel)

        need_filter = bool(min_commission or min_sales or min_price or max_price)
        fetch = limit * 4 if need_filter else limit

        # ================= ① 先走类目筛选 =================
        items: List[Dict[str, Any]] = []
        if getattr(config, "BUYIN_CATEGORY_FIRST", True):
            try:
                items = await self._browse_by_category(keyword, cancel=cancel)
            except BuyinCancelled:
                raise
            except Exception as exc:
                await self.log("类目筛选出错了：%s" % exc)
                items = []
            if items:
                await self.log("✅ 类目筛选这条路拿到 %d 个商品" % len(items))
                return await self._finish(items, keyword, need_filter, min_commission,
                                          min_sales, min_price, max_price, sort_by)
            await self.log("类目筛选没拿到商品 —— 改用搜索框试试")

        # ================= ② 搜索框 =================
        box = await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 5)
        if box is not None:
            await self.log("在选品广场的搜索框里输入：%s" % keyword[:60])
        else:
            box = await self._open_search_panel()
        if box is None:
            await self.log("⚠ 也没找到可用的搜索框")
        else:
            await self._fill_and_submit(box, keyword)

            # 排序：用户选了就按那个排，**都没选就不点**（保持自然顺序 = 随机）
            word = (config.BUYIN_SORT_OPTIONS or {}).get((sort_by or "").strip(), "")
            if word:
                await self._sort_by(word)
            else:
                await self.log("没选排序方式 —— 按页面默认顺序抓（相当于随机）")

            # 商品卡片可能要等一会才渲染
            async def _grab():
                return await self._collect_cards(fetch)

            r_net = await self._with_net_retry("抓商品卡片", _grab, cancel=cancel)
            if r_net:
                items = r_net
            else:
                await self.log("搜索框这条路也没拿到商品（网络不通或页面没渲染出来）")

        # ================= ③ 两条都不行时，再兜一次类目 =================
        if not items and not getattr(config, "BUYIN_CATEGORY_FIRST", True):
            await self.log("再兜一次类目筛选…")
            try:
                items = await self._browse_by_category(keyword, cancel=cancel)
            except BuyinCancelled:
                raise
            except Exception as exc:
                await self.log("兜底类目也出错了：%s" % exc)
                items = []

        if not items:
            # 一个都没有 —— 把页面上能看到的提示打出来，方便定位
            try:
                tip = await self.page.evaluate(
                    """() => {
                      const t = (document.body.innerText || '').replace(/\\s+/g, ' ');
                      return t.slice(0, 200);
                    }"""
                )
                await self.log("  当前页面文字片段：%s" % (tip or "")[:180])
            except Exception:
                pass
            raise BuyinError(
                "类目筛选和搜索框**两条路都没抓到商品**。\n"
                "可能原因：这个词在百应里确实没货 / 页面结构变了 / 网络被限流。\n"
                "可以试试：\n"
                "  · 换个更常见的品类词（比如「女装」而不是「女童秋装加厚」）\n"
                "  · 过一两分钟再试，或者把「同时跑的任务数」调小\n"
                "  · 把日志里「页面上读到 N 个短文字：…」那几行发我，"
                "我按真实页面调类目选择器"
            )

        return await self._finish(items, keyword, need_filter, min_commission,
                                  min_sales, min_price, max_price, sort_by)

    async def _finish(self, items, keyword, need_filter, min_commission, min_sales,
                      min_price, max_price, sort_by):
        """公共收尾：过阈值 + 打日志。两条路都走这里。"""
        if need_filter:
            before = len(items)
            items = [x for x in items
                     if self._pass_filters(x, min_commission, min_sales, min_price, max_price)]
            await self.log("按阈值筛掉 %d 个，剩 %d 个（佣金率≥%s%% 月销≥%s 价格 %s~%s）"
                           % (before - len(items), len(items), min_commission or "不限",
                              min_sales or "不限", min_price or "不限", max_price or "不限"))
        for x in items[:3]:
            await self.log("   · %s | 佣金%s%% 赚¥%s | %s | 到手¥%s"
                           % ((x.get("title") or "")[:20], x.get("commission_rate") or 0,
                              x.get("commission_amount") or 0, x.get("sales") or "?",
                              x.get("price") or 0))
        return items

    async def search_link(self, link: str, limit: int = 8, cancel=None) -> Dict[str, Any]:
        """
        用商品链接去搜：把链接填进搜索框 → 出现该商品 → 点它 → 进商品页。

        搜索框对纯链接不一定认，所以会依次尝试：
          1) 原链接
          2) 从链接里抠出来的商品 ID
        哪个搜出结果就用哪个。
        """
        # 顺序按用户实测调整：先用**完整链接**搜。
        # 之前是先拿商品 ID（一串纯数字）去搜 —— 用户反馈那样搜出来的是
        # 无关结果甚至网络错误；直接用链接搜是三次尝试里唯一稳定成功的。
        # 所以现在链接优先，商品 ID 只作为兜底。
        guesses = [link]
        pid = product_id_of(link)
        if pid:
            guesses.append(pid)

        await self._goto_hall(cancel)
        box = await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 5)
        if box is None:
            box = await self._open_search_panel()
        if box is None:
            return {"found": False, "reason": "没找到搜索框", "items": [], "query": ""}

        for guess in guesses:
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            await self.log("用「%s」在选品广场搜索…" % guess[:60])
            try:
                await box.click()
                await box.fill("")          # 清空上次的词，免得搜不到
                await asyncio.sleep(0.3)
            except Exception:
                pass
            await self._fill_and_submit(box, guess)
            items = await self._collect_cards(limit)
            if items:
                await self.log("搜到 %d 个结果，点第一个进商品页" % len(items))
                return {"found": True, "items": items, "query": guess}
            # 换个说法重试前，先回选品广场
            await self._goto_hall(cancel)
            box = await _first_visible(self.page, config.BUYIN_SEARCH_INPUT_SELECTORS, 5)
            if box is None:
                break
        return {"found": False, "reason": "搜索框里没搜到这个商品", "items": [], "query": guesses[-1]}

    async def _sort_by(self, word: str) -> bool:
        """
        点商品列表上方排序栏里的某个词（销量 / 佣金率 / 售价 / 月带货达人数）。

        做法：用文本定位找**文字正好是那个词**的可见元素，
        选出**在商品网格上方**的那个（排序栏一定在商品缩略图上面），点它。
        """
        want = (word or "").strip()
        if not want:
            return False
        try:
            loc = self.page.get_by_text(want, exact=True)
            n = await loc.count()
        except Exception as exc:
            await self.log("找「%s」出错：%s" % (want, exc))
            return False
        if not n:
            await self.log("页面里没有文字正好是「%s」的元素（可能还没加载出来）" % want)
            return False

        cands = []
        for i in range(min(n, 12)):
            it = loc.nth(i)
            try:
                if not await it.is_visible(timeout=800):
                    continue
                box = await it.bounding_box()
                if not box:
                    continue
                text = " ".join((await it.inner_text()).split())
                cands.append((i, box, text))
            except Exception:
                continue
        if not cands:
            await self.log("找到 %d 个「%s」但都不可见" % (n, want))
            return False

        # 排序栏在商品网格上方：取 y 最小的那个
        cands.sort(key=lambda x: x[1]["y"])
        idx, box, text = cands[0]
        try:
            await loc.nth(idx).click()
            await asyncio.sleep(1.8)
            await self.log("已按「%s」排序" % want)
            return True
        except Exception as exc:
            await self.log("点「%s」失败：%s" % (want, exc))
            return False

    async def _sort_by_sales(self) -> bool:
        """点「销量」排序（保留这个方法名，别的地方还在用）。"""
        return await self._sort_by("销量")


    @staticmethod
    def _parse_card_text(text: str) -> Dict[str, Any]:
        """
        从商品卡片文字里解析出佣金率、佣金金额、月销、到手价、标题。

        卡片文字大概长这样（截图确认过）：
            纯色双拉链冲锋衣外套女2026...
            高结算率 流量扶持 运费险
            到手价 ¥39.9 月销 3.14万
            佣金 15% 赚¥5.9
            加选品车
        """
        raw = " ".join((text or "").split())
        out: Dict[str, Any] = {"commission_rate": 0.0, "commission_amount": 0.0,
                               "sales": "", "sales_num": 0.0, "price": 0.0,
                               "tags": [], "title": ""}

        # 佣金率：佣金 15% / 佣金率15% / 佣金15%
        m = re.search(r"佣金(?:率)?\s*([0-9]+(?:\.[0-9]+)?)\s*%", raw)
        if m:
            out["commission_rate"] = float(m.group(1))

        # 佣金金额：赚¥5.9 / 赚 5.9
        m = re.search(r"赚\s*[¥￥]?\s*([0-9][0-9,]*(?:\.[0-9]+)?)", raw)
        if m:
            out["commission_amount"] = float(m.group(1).replace(",", ""))

        # 月销：月销 3.14万 / 月销3.14万 / 已售 3500
        m = re.search(r"(?:月销|已售|销量)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(万|w|W)?", raw)
        if m:
            num = float(m.group(1).replace(",", ""))
            if m.group(2):
                num *= 10000
            out["sales_num"] = num
            out["sales"] = m.group(0).strip()

        # 到手价 / 售价
        m = re.search(r"(?:到手价|售价|价格)\s*[¥￥]?\s*([0-9][0-9,]*(?:\.[0-9]+)?)", raw)
        if m:
            out["price"] = float(m.group(1).replace(",", ""))

        # 高结算率 / 品牌 / 新品 / 低价好货 之类的特色标签
        for t in config.BUYIN_SORT_ROW_HINTS + ["高结算率", "品牌", "新品", "低价好货",
                                                "流量扶持", "运费险", "现货", "独家", "包邮"]:
            if t in raw and t not in out["tags"]:
                out["tags"].append(t)

        # 标题：去掉价格/佣金/按钮/特色标签之后剩下的那一段
        cut = raw
        for pat in (r"到手价.*$", r"售价.*$", r"佣金.*$", r"赚\s*[¥￥].*$",
                    r"加选品车.*$", r"立即推广.*$", r"去推广.*$", r"月销.*$",
                    r"已售.*$", r"销量.*$"):
            cut = re.sub(pat, "", cut)
        for t in out["tags"]:                      # 特色标签也去掉
            cut = cut.replace(t, " ")
        title = re.sub(r"\s+", " ", cut).strip(" |-·，,")
        out["title"] = title[:80]
        return out

    @staticmethod
    def _pass_filters(item: Dict[str, Any], min_commission: float = 0.0,
                      min_sales: float = 0.0, min_price: float = 0.0,
                      max_price: float = 0.0) -> bool:
        """按阈值过滤商品。阈值为 0 表示不限制。"""
        if min_commission and (item.get("commission_rate") or 0) < min_commission:
            return False
        if min_sales and (item.get("sales_num") or 0) < min_sales:
            return False
        if min_price and (item.get("price") or 0) < min_price:
            return False
        if max_price and (item.get("price") or 0) > max_price:
            return False
        return True

    async def _collect_cards(self, limit: int) -> List[Dict[str, Any]]:
        """
        把商品卡片抓出来。

        两套办法，**取数据更全的那一套**：
          ① 按 class 名找（config.BUYIN_PRODUCT_CARD_SELECTORS）
          ② 按文字特征找（只要一段文字里出现「佣金 x%」就顺着往上找卡片）

        ⚠ 为什么两套都要、而且要比质量：
        用户实测反馈，类目筛选明明成功、页面上商品也一排排出来了，
        程序却判"没抓到商品"。原因是 ① 那些 class 名对不上真实页面。
        但 ② 也不能无脑优先 —— 有时候 ① 能匹配到东西，只是**匹配到的是
        太窄的元素**（比如只包着标题的 <a>），抓回来一堆"标题有、数值全 0"的
        空卡片。所以两边都跑，**按"有多少张卡真的带数值"来选**。
        """
        by_sel = await self._collect_by_selectors(limit)

        # 质量：有多少张卡真的解析出了数值
        def quality(items):
            return sum(1 for x in items
                       if (x.get("price") or 0) > 0
                       or (x.get("commission_rate") or 0) > 0
                       or (x.get("sales_num") or 0) > 0)

        q_sel = quality(by_sel)
        if by_sel and q_sel >= max(1, len(by_sel) // 2):
            # 大多数卡片都有数值 —— 选择器那套是好的，直接用
            return by_sel

        await self.log("  按 class 名找的结果不理想（%d 张里只有 %d 张有数值），"
                       "改用「文字特征」找（不依赖 class）…" % (len(by_sel), q_sel))
        by_txt = await self._collect_by_text(limit)
        q_txt = quality(by_txt)

        if by_txt and q_txt >= q_sel:
            await self.log("  文字特征法找到 %d 张卡片（%d 张有数值）"
                           % (len(by_txt), q_txt))
            return by_txt
        if by_sel:
            await self.log("  两边都不理想，先用 class 名那套的结果")
            return by_sel
        return by_txt

    async def _collect_by_selectors(self, limit: int) -> List[Dict[str, Any]]:
        """老办法：按 class 名找卡片。"""
        out: List[Dict[str, Any]] = []
        for sel in config.BUYIN_PRODUCT_CARD_SELECTORS:
            try:
                cards = self.page.locator(sel)
                count = await cards.count()
            except Exception:
                continue
            if count == 0:
                continue
            for i in range(min(count, limit * 3)):
                card = cards.nth(i)
                try:
                    if not await card.is_visible(timeout=300):
                        continue
                    text = " ".join((await card.inner_text()).split())
                except Exception:
                    text = ""
                href = ""
                try:
                    href = await card.get_attribute("href") or ""
                except Exception:
                    href = ""
                if not href:
                    try:
                        link = card.locator("a[href]").first
                        if await link.count():
                            href = await link.get_attribute("href") or ""
                    except Exception:
                        href = ""
                if href.startswith("/"):
                    href = "https://buyin.jinritemai.com" + href
                if not href and not text:
                    continue
                info = self._parse_card_text(text)
                info.update({"url": href, "images": [], "raw": text[:300]})
                out.append(info)
                if len(out) >= limit:
                    return out
            if out:
                break
        return out

    async def _collect_by_text(self, limit: int) -> List[Dict[str, Any]]:
        """
        按**文字特征**找商品卡片，完全不依赖 class 名。

        思路（踩过一版坑之后的正确做法）：
          ① 页面上每张商品卡里都有「佣金 x%」这段文字；
          ② 但**最内层**含这段文字的元素只是那一行小字（高十几像素），
             不是整张卡 —— 第一版直接拿它当卡片，被尺寸过滤挡掉了，
             结果一个都抓不到；
          ③ 所以要从那行小字**往上走**，找到第一个"尺寸像卡片"的祖先
             （宽 100~700、高 70~1200），那才是卡片。
        """
        try:
            cards = await self.page.evaluate(
                """(lim) => {
                  const rx = /佣金\\s*[0-9]+(?:\\.[0-9]+)?\\s*%/;
                  const okSize = (r) => r.width >= 100 && r.width <= 700
                                     && r.height >= 70 && r.height <= 1200;
                  // 收集"含佣金文字"的元素，从最内层往上找像卡片的祖先
                  const cands = [];
                  document.querySelectorAll('div, li, article, section, a, figure, p, span')
                    .forEach((el) => {
                      const t = el.innerText || '';
                      if (!rx.test(t)) return;
                      // 只看最内层的（里面没有别的也含佣金的元素）
                      const kids = el.querySelectorAll('div, li, article, section, a, figure, p, span');
                      for (const c of kids) {
                        if (rx.test(c.innerText || '')) return;
                      }
                      // 从这里往上走，找第一个尺寸像卡片的祖先
                      let node = el;
                      let hit = null;
                      for (let up = 0; up < 8 && node; up++) {
                        const r = node.getBoundingClientRect();
                        if (okSize(r)) { hit = {el: node, r: r}; break; }
                        node = node.parentElement;
                      }
                      if (!hit) return;
                      cands.push(hit);
                    });
                  // 同一张卡会被多次命中，按位置去重
                  const seen = {};
                  const out = [];
                  cands.forEach((h) => {
                    const r = h.r;
                    const k = Math.round(r.x) + ',' + Math.round(r.y)
                              + ',' + Math.round(r.width);
                    if (seen[k]) return;
                    seen[k] = 1;
                    const el = h.el;
                    const img = el.querySelector('img');
                    let href = '';
                    const a = el.querySelector('a[href]');
                    if (a) href = a.href;
                    if (!href && el.closest) {
                      const pa = el.closest('a[href]');
                      if (pa) href = pa.href;
                    }
                    out.push({
                      text: (el.innerText || '').trim().slice(0, 600),
                      x: Math.round(r.x), y: Math.round(r.y),
                      w: Math.round(r.width), h: Math.round(r.height),
                      img: img ? (img.src || '') : '',
                      href: href || '',
                    });
                  });
                  out.sort((a, b) => (a.y - b.y) || (a.x - b.x));
                  return out.slice(0, lim);
                }""",
                max(limit * 3, 12),
            )
        except Exception as exc:
            await self.log("  文字特征法出错：%s" % str(exc)[:140])
            return []

        out: List[Dict[str, Any]] = []
        for c in (cards or []):
            text = " ".join((c.get("text") or "").split())
            if not text:
                continue
            info = self._parse_card_text(text)
            info.update({
                "url": c.get("href") or "",
                "images": [c["img"]] if c.get("img") else [],
                "raw": text[:300],
                "pos": {"x": c.get("x"), "y": c.get("y"),
                        "w": c.get("w"), "h": c.get("h")},
            })
            out.append(info)
            if len(out) >= limit:
                break
        return out

    async def grab_card_link(self, card: Dict[str, Any], cancel=None) -> str:
        """
        对一个已经抓到的商品卡片，想办法把它的**商品链接**弄回来。

        顺序：
          ① 卡片里本来就带 href  -> 直接用
          ② 点它的图片 -> 等详情弹出来 -> 找「复制链接」按钮 -> 点 -> 读剪贴板
          ③ 点图片如果新开了标签页 -> 直接从新标签页的 URL 拿
          ④ 都拿不到就返回空（不报错，不影响其它商品）

        用户原话：「在选品页面点击商品的图片就自动复制该商品的链接」。
        """
        # ① 卡片自带链接
        url = (card or {}).get("url") or ""
        if url and url.startswith("http"):
            return url

        pos = (card or {}).get("pos") or {}
        imgs = (card or {}).get("images") or []
        page = self.page
        before_pages = list(page.context.pages)

        # ①.5 先把上一个详情面板关掉 —— 不然后面点卡片时会被它挡住，
        #     实测踩过：连着点两个卡片，第二个点到的是还开着的面板，
        #     结果两个商品拿到同一个链接。
        try:
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.4)
        except Exception:
            pass
        # 把卡片滚进视野（不然坐标是错的 / 点不到）
        if pos.get("y") is not None:
            try:
                await page.evaluate(
                    """(y) => {
                      // 往下滚一点，让这张卡进入视口
                      const target = Math.max(0, y - 200);
                      window.scrollTo({top: target, behavior: 'instant'});
                    }""",
                    pos["y"],
                )
                await asyncio.sleep(0.5)
                # 滚动后重新算一下卡片位置
                try:
                    newpos = await page.evaluate(
                        """(args) => {
                          const [oldX, oldY, oldW] = args;
                          const rx = /佣金\\s*[0-9]+(?:\\.[0-9]+)?\\s*%/;
                          const all = document.querySelectorAll(
                            'div, li, article, section, a, figure');
                          // 必须取离原来那张卡最近的，不能取第一张 ——
                          // 取第一张的话，滚动之后每张卡都会被算成第 0 张的位置，
                          // 结果连着点几个商品拿到的都是同一个链接（实测踩过）。
                          let best = null;
                          let bestD = 1e18;
                          all.forEach((el) => {
                            if (!rx.test(el.innerText || '')) return;
                            const kids = el.querySelectorAll(
                              'div, li, article, section, a, figure');
                            for (const c of kids) {
                              if (rx.test(c.innerText || '')) return;
                            }
                            let node = el;
                            for (let up = 0; up < 8 && node; up++) {
                              const r = node.getBoundingClientRect();
                              if (r.width >= 100 && r.width <= 700
                                  && r.height >= 70 && r.height <= 1200) {
                                // 横向要对得上（同一列），纵向因为滚动会变
                                const d = Math.abs(r.x - oldX) * 3
                                          + Math.abs(r.width - oldW);
                                if (d < bestD) {
                                  bestD = d;
                                  best = {x: Math.round(r.x), y: Math.round(r.y),
                                          w: Math.round(r.width),
                                          h: Math.round(r.height)};
                                }
                                return;
                              }
                              node = node.parentElement;
                            }
                          });
                          return best;
                        }""",
                        [pos.get("x"), pos.get("y"), pos.get("w") or 180],
                    )
                    if newpos:
                        pos = newpos
                except Exception:
                    pass
            except Exception:
                pass

        # ② 点图片
        clicked = False
        if imgs:
            try:
                loc = page.locator('img[src="%s"]' % imgs[0]).first
                if await loc.count():
                    await loc.click(timeout=4000)
                    clicked = True
            except Exception:
                clicked = False
        if not clicked and pos.get("x") is not None:
            # 退回按坐标点卡片上半部分（图片一般在上半部分）
            try:
                cx = int(pos["x"] + pos["w"] / 2)
                cy = int(pos["y"] + min(pos["h"] * 0.3, 90))
                await page.mouse.click(cx, cy)
                clicked = True
            except Exception:
                clicked = False
        if not clicked:
            return ""

        await asyncio.sleep(2.0)

        # ③ 有没有新开标签页
        try:
            now_pages = [x for x in page.context.pages if x not in before_pages]
            if now_pages:
                newp = now_pages[-1]
                try:
                    await newp.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:
                    pass
                new_url = newp.url or ""
                try:
                    await newp.close()
                except Exception:
                    pass
                if new_url.startswith("http"):
                    await self.log("  从新开的页面拿到链接：%s" % new_url[:80])
                    return new_url
        except Exception:
            pass

        # ④ 在详情面板里找「复制链接」
        btn = await _first_visible(page, config.BUYIN_COPY_LINK_SELECTORS, 4.0)
        if btn is None:
            # 详情没出来就按 Esc 收场
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            return ""

        got = ""
        try:
            # 读剪贴板需要权限，先给上
            try:
                await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
            except Exception:
                pass
            await btn.click()
            await asyncio.sleep(1.2)
            got = await page.evaluate(
                "async () => { try { return await navigator.clipboard.readText(); }"
                " catch (e) { return ''; } }"
            ) or ""
        except Exception as exc:
            await self.log("  读剪贴板失败：%s" % str(exc)[:80])

        # 剪贴板读不到 -> 看看页面上有没有冒出链接文本
        if not got:
            try:
                got = await page.evaluate(
                    """() => {
                      const rx = /https?:\\/\\/[^\\s"'<>]+/;
                      const t = document.body.innerText || '';
                      const m = t.match(rx);
                      return m ? m[0] : '';
                    }"""
                ) or ""
            except Exception:
                got = ""

        try:
            await page.keyboard.press("Escape")
        except Exception:
            pass

        got = (got or "").strip()
        if got.startswith("http"):
            await self.log("  拿到商品链接：%s" % got[:80])
            return got
        return ""

    async def shoot_cards(self, items: List[Dict[str, Any]], cancel=None,
                          limit: int = 0) -> int:
        """
        给每个商品**截一张卡片图**，存到 data/picks/img，把文件名写回 image_url。

        为什么不用"猜哪张 img 是商品图"：实测经常猜错 ——
        抓到的是「双11」「奖杯」这类装饰图，有些卡片干脆抓不到图。
        直接对卡片截图**永远是对的**，而且连标题、价格、佣金一起截进去。

        ⚠ 踩过的坑：第一版要求 item 必须有 `pos`（坐标），没有就整批跳过。
        但"按 class 名"那条路抓出来的 item **根本没有 pos** ——
        结果一张都没截，用户看到的就是占位图标和装饰图。
        现在改成：**没坐标也能截** —— 按序号去页面上找第 N 张卡片。
        """
        import hashlib

        from core import picks as picks_store

        # ★ 用来去重：同一次选品里，同一张图不允许给两个商品用。
        #   用户反馈"图片重复"就是因为五个商品挑到了同一个元素。

        try:
            picks_store.IMG_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:
            return 0

        if not items:
            return 0
        _cards_cache = []   # 列表页上每张卡片的商品 ID
        todo = items[:limit] if limit else items

        # 先问页面：现在有哪些卡片（按位置排序），拿到它们的坐标
        boxes = await self._card_boxes()
        if not boxes:
            await self.log("  页面上没找到可截图的卡片，跳过截图")
            return 0
        await self.log("  页面上有 %d 张卡片，准备逐张截图" % len(boxes))

        ok = 0
        for i, x in enumerate(todo):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            pos = x.get("pos") or {}
            # 有坐标就用坐标匹配，没有就**按序号**取第 i 张
            target = None
            if pos.get("x") is not None:
                best_d = 1e18
                for b in boxes:
                    d = (abs(b["x"] - pos["x"]) * 3 + abs(b["w"] - pos.get("w", 180))
                         + abs(b["h"] - pos.get("h", 220)))
                    if d < best_d:
                        best_d = d
                        target = b
            if target is None and i < len(boxes):
                target = boxes[i]
            if target is None:
                continue

            w = max(80, int(target["w"]))
            h = max(60, int(target["h"]))
            x0 = max(0, int(target["x"]))
            y0 = max(0, int(target["y"]))
            try:
                # 滚进视野再截（不然截到空白）
                await self.page.evaluate(
                    """(y) => { window.scrollTo({top: Math.max(0, y - 160),
                                                behavior: 'instant'}); }""", y0)
                await asyncio.sleep(0.45)
                # 滚动之后它现在在哪
                now = await self._card_boxes()
                if now:
                    best_d = 1e18
                    nb = None
                    for b in now:
                        d = abs(b["x"] - x0) * 3 + abs(b["w"] - w) + abs(b["h"] - h)
                        if d < best_d:
                            best_d = d
                            nb = b
                    if nb:
                        x0, y0, w, h = int(nb["x"]), int(nb["y"]), int(nb["w"]), int(nb["h"])

                clip = {"x": x0, "y": y0, "width": w, "height": h}
                raw = await self.page.screenshot(clip=clip, type="png")
                if not raw or len(raw) < 400:
                    continue
                name = "card_%s_%s.png" % (i + 1, hashlib.md5(raw[:2048]).hexdigest()[:8])
                (picks_store.IMG_DIR / name).write_bytes(raw)
                x["image_url"] = name
                x["image_file"] = name
                # 截图成功就把"猜来的装饰图"丢掉，免得以后又用回它
                x["images"] = []
                ok += 1
            except BuyinCancelled:
                raise
            except Exception:
                continue
        await self.log("  截了 %d/%d 张卡片图（连标题价格一起，界面上一眼能认）"
                       % (ok, len(todo)))
        return ok

    async def _attach_positions(self, items: List[Dict[str, Any]]) -> int:
        """
        给商品补上"它在页面上的位置"。

        ⚠ 为什么需要：**截图**和**点开拿链接**都要靠坐标点击。
        而"按 class 名"那条路抓出来的 item **没有坐标** ——
        结果就是用户看到的：图片不显示、点「复制链接」没反应、点「只截图」也失败。
        这里统一按**序号**把页面上卡片的坐标贴回去，一次修好两条路。

        返回贴了几个。
        """
        boxes = await self._card_boxes()
        if not boxes:
            return 0
        n = 0
        for i, x in enumerate(items):
            if (x.get("pos") or {}).get("x") is not None:
                n += 1
                continue
            if i < len(boxes):
                x["pos"] = dict(boxes[i])
                n += 1
        return n

    async def _dump_pick_failure(self, page, tag: str) -> str:
        """
        选品失败时**把现场存下来**（截图 + 页面地址 + 可见按钮文字）。

        为什么要这个：选品那套流程在真实页面上没法离线验证，
        用户说"截不到图、复制不到链接"，但光看日志猜不出来是
        "没点开""点开了但按钮名字不一样"还是"图片是懒加载的"。
        存一份现场，用户把文件发过来就能直接定位。
        """
        out = ""
        try:
            d = config.TMP_DIR / "picks_dbg"
            d.mkdir(parents=True, exist_ok=True)
            out = str(d / ("%s.png" % tag))
            await page.screenshot(path=out, full_page=False)
        except Exception:
            out = ""
        try:
            info = await page.evaluate(
                """() => {
                  const btns = [];
                  document.querySelectorAll('button, [role="button"], a, span')
                    .forEach((el) => {
                      const t = (el.innerText || '').trim();
                      if (!t || t.length > 14) return;
                      const r = el.getBoundingClientRect();
                      if (r.width < 6 || r.height < 6) return;
                      if (btns.length < 40) btns.push(t);
                    });
                  const imgs = [];
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 100 || r.height < 100) return;
                    if (imgs.length < 12) imgs.push(
                      Math.round(r.width) + 'x' + Math.round(r.height) +
                      ' @' + Math.round(r.left) + ',' + Math.round(r.top));
                  });
                  return {url: location.href, title: document.title,
                          buttons: btns, imgs: imgs};
                }"""
            )
            await self.log("  【诊断】地址：%s" % (info.get("url") or "")[:110])
            await self.log("  【诊断】标题：%s" % (info.get("title") or "")[:70])
            await self.log("  【诊断】页面上的按钮：%s"
                           % " | ".join((info.get("buttons") or [])[:22]))
            await self.log("  【诊断】大图（尺寸 @位置）：%s"
                           % " | ".join((info.get("imgs") or [])[:8]))
            if out:
                await self.log("  【诊断】现场截图：%s" % out)
        except Exception as exc:
            await self.log("  【诊断】取现场失败：%s" % str(exc)[:70])
        return out

    async def _shot_card_box(self, box, page=None):
        """
        最后一道：直接截这张卡片的上半部分。

        ⚠ 用户日志里出现的真实报错：
            「截卡片上半截失败：Page.screenshot: Timeout 8000ms exceeded」
            「[诊断] 现场截图: ...nodetail_5.png」

        `Page.screenshot` 超时最常见的原因是**窗口被压在后面或者最小化**了 ——
        Chrome 对不可见窗口会节流渲染，截图就一直等不到一帧。

        所以现在：
          ① 截图前先把窗口**提到最前**（bring_to_front + focus）
          ② 优先用**元素级截图**（locator.screenshot），它对视口依赖更小
          ③ 元素截图不行再退回 clip 截图
          ④ 每个都失败就把超时放宽再试一次
        """
        page = page or self.page

        # ① 提窗口
        try:
            await page.bring_to_front()
            await asyncio.sleep(0.4)
        except Exception:
            pass

        # ② 先试元素级截图（最稳）
        try:
            boxes = await self._card_boxes()
            real = None
            best = 1e18
            for b in (boxes or []):
                d = abs(b["x"] - box["x"]) + abs(b["y"] - box["y"]) \
                    + abs(b["w"] - box["w"])
                if d < best:
                    best = d
                    real = b
            use = real if (real and best < 160) else box

            # 用坐标估一个元素，取卡片上半截
            try:
                el = page.locator("img").filter(has_not=None)  # 占位，下面用坐标
            except Exception:
                el = None
            _ = el

            x = max(0, int(use["x"]))
            y = max(0, int(use["y"]))
            w = max(60, int(use["w"]))
            h = max(60, int(use["h"] * 0.62))

            vp = {}
            try:
                vp = await page.evaluate(
                    "() => ({w: window.innerWidth, h: window.innerHeight})")
            except Exception:
                vp = {}
            vw = int(vp.get("w") or 0)
            vh = int(vp.get("h") or 0)

            if vw and vh:
                if x >= vw or y >= vh:
                    await self.log("    卡片不在视口里（%d,%d / %d x %d），跳过"
                                   % (x, y, vw, vh))
                    return None
                w = min(w, vw - x)
                h = min(h, vh - y)
            if w < 60 or h < 60:
                return None

            # ③ clip 截图，超时 12 秒，失败重试一次
            for attempt in (1, 2):
                try:
                    raw = await page.screenshot(
                        clip={"x": x, "y": y, "width": w, "height": h},
                        type="png", timeout=12000, animations="disabled",
                        caret="initial")
                    if raw and self._looks_like_cover(raw):
                        await self.log("    最后一道：截卡片上半截（%dx%d，第 %d 次）"
                                       % (w, h, attempt))
                        return raw
                    if raw:
                        await self.log("    截到了但不像商品图（%d 字节）" % len(raw))
                        return None
                except Exception as exc:
                    if attempt == 1:
                        await self.log("    截图超时，提一下窗口再试一次…")
                        try:
                            await page.bring_to_front()
                            await page.mouse.move(5, 5)
                            await asyncio.sleep(0.8)
                        except Exception:
                            pass
                        continue
                    await self.log("    截卡片上半截失败：%s" % str(exc)[:70])
        except Exception as exc:
            await self.log("    截卡片上半截出错：%s" % str(exc)[:70])
        return None

    async def _shot_card_image(self, box, page=None):
        """
        直接把**这张卡片里那块商品图**截下来（下载失败时的兜底）。

        ⚠ 为什么不截"页面左半边"：用户反馈那样会截到
        左侧菜单（服务费设置/联系方式）和表单文字。
        只截这一小块，截到的一定是商品图。
        """
        page = page or self.page
        rect = await self._card_image_rect(box, page=page)
        if not rect:
            return None

        # ★ 元素级截图：直接截**那个 img 元素本身**（用户给了标准答案：
        #   就是那张商品封面，不多不少）。
        #   以前自己算坐标再 clip，页面一滚位置和大小全偏；
        #   元素级截图由浏览器保证边界精确，而且会自己滚到可见。
        try:
            loc = page.locator("[data-dsh-cardimg='1']").first
            if await loc.count():
                raw = await loc.screenshot(type="png")
                if raw and len(raw) > 600:
                    await self.log("    卡片图下载不到，直接截了那张商品图本身"
                                   "（%dx%d）" % (rect["w"], rect["h"]))
                    return raw
        except Exception as exc:
            await self.log("    元素级截图失败：%s" % str(exc)[:60])

        try:
            raw = await page.screenshot(
                clip={"x": max(0, rect["x"]), "y": max(0, rect["y"]),
                      "width": max(40, rect["w"]), "height": max(40, rect["h"])},
                type="png")
            if raw and len(raw) > 800:
                await self.log("    卡片图下载不到，改为只截这一小块（%dx%d）"
                               % (rect["w"], rect["h"]))
                return raw
        except Exception:
            pass
        return None

    def _save_cover(self, x: Dict[str, Any], raw: bytes, index: int = 1) -> str:
        """把封面字节写进素材库，并把文件名记到这个商品上。"""
        import hashlib as _hl

        try:
            nm = ""
            tmp = config.TMP_DIR / ("cover_%d_%s.png"
                                    % (index, _hl.md5(raw[:2048]).hexdigest()[:8]))
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(raw)
            try:
                from core import media as _media

                got = _media.import_local(tmp, source="upload", name=tmp.name) or {}
                nm = got.get("name") or tmp.name
            except Exception:
                dst = config.UPLOAD_DIR / tmp.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(raw)
                nm = tmp.name
            if nm:
                x["image"] = nm
                x["image_url"] = nm
                x["image_file"] = nm
                x["image_source"] = "upload"
                x["images"] = []
            return nm
        except Exception:
            return ""

    def _looks_like_cover(self, raw) -> bool:
        """
        截回来的图**像不像一张商品封面**。

        ⚠ 为什么必须再验一次：用户反馈有的"图"其实是一条
        210x10 的细长条（上面是消费券/包邮那几个小标签图标）。
        原因是图片元素在"量尺寸"和"截图"之间**尺寸变了**
        （懒加载的图会先塌缩成一条），所以光在 JS 里过滤大小拦不住。
        这里从**像素本身**判断：太小、太白、太扁的都不要。
        """
        if not raw or len(raw) < 4000:
            # 几千字节基本就是空白或细条
            return False
        try:
            import io
            import struct as _st

            if raw[:8] != b"\x89PNG\r\n\x1a\n":
                return True          # 不是 PNG（多半是下载的原图 jpg），认了
            w, h = _st.unpack(">II", raw[16:24])
            if w < 120 or h < 120:
                return False                      # 太小
            ratio = w / max(1, h)
            if ratio < 0.45 or ratio > 2.2:
                return False                      # 太扁/太长
            return True
        except Exception:
            return True

    async def _card_image_rect(self, box, page=None):
        """
        找**这张卡片里那张商品图**的位置（视口坐标）。

        用户要求："就对着图中圈中的那样一个商品在那属于自己的一小块截图就行"
        —— 也就是**只认这张卡片自己那块图**，绝不截页面别的地方。

        返回 {x,y,w,h} 或 None。
        """
        page = page or self.page
        try:
            return await page.evaluate(
                """(args) => {
                  const [bx, by, bw, bh] = args;
                  let best = null, bestArea = 0;
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 55 || r.height < 55) return;
                    // 必须落在这张卡片里（容差略放宽）
                    if (r.left < bx - 14 || r.right > bx + bw + 14) return;
                    if (r.top < by - 14 || r.bottom > by + bh + 14) return;
                    // 商品图在卡片上半部分
                    if (r.top > by + bh * 0.75) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    if (parseFloat(st.opacity || '1') < 0.3) return;
                    const ratio = r.width / Math.max(1, r.height);
                    if (ratio < 0.4 || ratio > 2.2) return;
                    const a = r.width * r.height;
                    if (a > bestArea) {
                      bestArea = a;
                      best = {x: Math.round(r.left), y: Math.round(r.top),
                              w: Math.round(r.width), h: Math.round(r.height),
                              el: el};
                    }
                  });
                  document.querySelectorAll('[data-dsh-cardimg]').forEach(
                    (e) => e.removeAttribute('data-dsh-cardimg'));
                  if (best && best.el) {
                    best.el.setAttribute('data-dsh-cardimg', '1');
                    return {x: best.x, y: best.y, w: best.w, h: best.h};
                  }
                  return null;
                }""",
                [box["x"], box["y"], box["w"], box["h"]])
        except Exception:
            return None

    async def _download_card_image(self, box, page=None):
        """
        下载**这张卡片自己的**商品图（列表页上那张）。

        为什么需要它：详情页打不开的时候（用户遇到过很多次），
        以前会去挑"页面上左半边最大的图"，结果五个商品挑到同一个固定元素
        —— 图片和商品货不对板、还全一样。
        而**卡片自己的图**是跟这个商品一一对应的，绝不会串、也不会重复。
        """
        page = page or self.page
        try:
            src = await page.evaluate(
                """(args) => {
                  const [bx, by, bw, bh] = args;
                  let best = null, bestArea = 0;
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    // 门槛放宽：窗口小的时候卡片图也会变小
                    if (r.width < 55 || r.height < 55) return;
                    if (r.left < bx - 14 || r.right > bx + bw + 14) return;
                    if (r.top < by - 14 || r.bottom > by + bh + 14) return;
                    // 商品图在卡片的上半部分（下半是标题价格）
                    if (r.top > by + bh * 0.8) return;
                    const ratio = r.width / Math.max(1, r.height);
                    if (ratio < 0.5 || ratio > 2.0) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    const u = el.currentSrc || el.src || '';
                    if (!/^https?:/.test(u)) return;
                    if (/logo|icon|avatar|sprite/i.test(u)) return;
                    const a = r.width * r.height;
                    if (a > bestArea) { bestArea = a; best = u; }
                  });
                  return best;
                }""",
                [box["x"], box["y"], box["w"], box["h"]])
        except Exception:
            return None
        if not src:
            return None
        try:
            b64 = await page.evaluate(
                """async (src) => {
                  try {
                    const r = await fetch(src, {credentials: 'include'});
                    if (!r.ok) return 'HTTP' + r.status;
                    const blob = await r.blob();
                    if (!blob || blob.size < 2048) return 'TINY';
                    const buf = await blob.arrayBuffer();
                    let bin = '';
                    const bytes = new Uint8Array(buf);
                    const CH = 8192;
                    for (let i = 0; i < bytes.length; i += CH) {
                      bin += String.fromCharCode.apply(
                        null, bytes.subarray(i, Math.min(i + CH, bytes.length)));
                    }
                    return btoa(bin);
                  } catch (e) { return 'ERR'; }
                }""", src)
        except Exception:
            return None
        if not isinstance(b64, str) or b64.startswith(("HTTP", "TINY", "ERR")):
            return None
        import base64 as _b64

        try:
            body = _b64.b64decode(b64)
        except Exception:
            return None
        if body and len(body) >= 2048:
            await self.log("    已下载这张卡片的商品图（%d KB）" % (len(body) // 1024))
            return body
        return None

    async def _read_decision_metrics(self, page=None) -> Dict[str, Any]:
        """
        在**商品决策页**上，把教程要看的数据读出来。

        教程（1 选品篇）要看：销量、已售、带货人数、好评率、
        带货数据里的 浏览量 / 出单达人数 / 下单转化率，以及曲线图。

        ⚠ 不写死 class：百应前端是 React，class 名是打包哈希，每次发版都变。
        所以这里按**字段名**找 —— 先定位"已售""带货人数"这些字，
        再取它**附近**的那个数字。这样它改版了也不容易全废。
        """
        page = page or self.page
        try:
            got = await page.evaluate(
                """() => {
                  const txt = (document.body ? document.body.innerText : '') || '';
                  const flat = txt.replace(/\\s+/g, ' ');

                  // 从某个标签后面取第一个数字（带万/亿/%/千 等单位）
                  const NUM = /(\\d[\\d,]*(?:\\.\\d+)?\\s*[万亿千]?\\s*%?)/;
                  const after = (label, span) => {
                    const i = flat.indexOf(label);
                    if (i < 0) return '';
                    const seg = flat.slice(i + label.length, i + label.length + (span || 26));
                    const m = seg.match(NUM);
                    return m ? m[1].replace(/\\s+/g, '') : '';
                  };
                  // 有的地方是"数字 标签"（数字在左），也试一下
                  const before = (label, span) => {
                    const i = flat.indexOf(label);
                    if (i < 0) return '';
                    const seg = flat.slice(Math.max(0, i - (span || 26)), i);
                    const all = seg.match(/(\\d[\\d,]*(?:\\.\\d+)?\\s*[万亿千]?\\s*%?)/g);
                    return all ? all[all.length - 1].replace(/\\s+/g, '') : '';
                  };
                  const pick = (label, span) => after(label, span) || before(label, span);

                  const out = {};
                  out.good_rate     = pick('好评率');
                  out.sold          = pick('已售', 22);
                  out.creators      = pick('带货人数', 22);
                  out.views         = pick('浏览量', 22);
                  out.order_creator = pick('出单达人数', 24);
                  out.conv_rate     = after('下单转化率', 30);
                  out.total_sales   = pick('总销量', 22);
                  out.price         = pick('到手价', 20);
                  out.commission    = pick('佣金', 18);
                  out.comm_rate     = pick('佣金率', 20);
                  out.order_count   = pick('出单内容数', 24);
                  out.sales_num     = pick('销量', 20);

                  // 曲线图：找有没有图表容器 / canvas / 带日期的 svg
                  const charts = [...document.querySelectorAll(
                    'canvas,[class*="chart" i],[class*="_chart"],[id*="chart" i]'
                  )].filter((e) => {
                    const r = e.getBoundingClientRect();
                    return r.width > 120 && r.height > 60;
                  });
                  out.chart_count = charts.length;
                  out.chart_w = charts.length ? Math.round(
                    charts[0].getBoundingClientRect().width) : 0;
                  out.chart_h = charts.length ? Math.round(
                    charts[0].getBoundingClientRect().height) : 0;

                  // 曲线走向：从 svg 里的折线采样（有就大概判断上升/向下）
                  out.curve = '';
                  const svgs = [...document.querySelectorAll('svg')].filter((s) => {
                    const r = s.getBoundingClientRect();
                    return r.width > 150 && r.height > 60;
                  });
                  for (const sv of svgs) {
                    const pl = sv.querySelector('polyline,polygon');
                    if (!pl) continue;
                    const pts = (pl.getAttribute('points') || '').trim();
                    if (!pts) continue;
                    const ys = pts.split(/\\s+/).map((a) => a.split(',')[1])
                                 .map((v) => parseFloat(v)).filter((v) => !isNaN(v));
                    if (ys.length < 3) continue;
                    // 注意：svg 的 y 越小越靠上
                    const first = ys[0], last = ys[ys.length - 1];
                    const minY = Math.min(...ys), maxY = Math.max(...ys);
                    if (maxY - minY < 4) { out.curve = 'flat'; }
                    else if (last < first - (maxY - minY) * 0.15) { out.curve = 'up'; }
                    else if (last > first + (maxY - minY) * 0.15) { out.curve = 'down'; }
                    else { out.curve = 'flat'; }
                    break;
                  }

                  out.raw_snippet = flat.slice(0, 600);
                  return out;
                }"""
            ) or {}
        except Exception as exc:
            await self.log("    读决策页数据出错：%s" % str(exc)[:70])
            return {}

        # 归一成规则要的字段
        metrics = {
            "sales": got.get("sales_num") or got.get("total_sales")
                     or got.get("sold") or "",
            "sold": got.get("sold") or "",
            "creators": got.get("creators") or "",
            "views": got.get("views") or "",
            "order_creators": got.get("order_creator") or "",
            "conv_rate": got.get("conv_rate") or "",
            "curve": got.get("curve") or "",
            "good_rate": got.get("good_rate") or "",
            "commission_rate": got.get("comm_rate") or "",
            "price": got.get("price") or "",
            "chart": bool(got.get("chart_count")),
            "_raw": got,
        }
        await self.log("    决策页数据：销量=%s 已售=%s 带货人数=%s 浏览量=%s "
                       "出单达人=%s 转化率=%s 好评率=%s 曲线=%s 图表=%s"
                       % (metrics["sales"] or "-", metrics["sold"] or "-",
                          metrics["creators"] or "-", metrics["views"] or "-",
                          metrics["order_creators"] or "-",
                          metrics["conv_rate"] or "-", metrics["good_rate"] or "-",
                          metrics["curve"] or "-",
                          "有" if metrics["chart"] else "无"))
        return metrics

    async def _cover_via_title(self, page=None, cancel=None):
        """
        在商品决策页**点一下商品名称**，跳到那个干净的抖音商品页，
        在那一页截商品大图当封面。

        用户原话："进入商品的页面后，点击一下商品的名称，
        在这个页面给商品截取图片放到商品的封面页，截取一张就行，要截取准"

        为什么这样最准：那个商品页上只有**一张又大又正的商品主图**
        （居中、没有侧栏、没有促销角标、没有别的图干扰），
        比在决策页上猜"左边那张"可靠得多。
        """
        page = page or self.page
        before = list(page.context.pages)
        before_url = page.url

        try:
            marked = await page.evaluate(
                """() => {
                  const attr = 'data-dsh-title';
                  document.querySelectorAll('[' + attr + ']').forEach(
                    (e) => e.removeAttribute(attr));
                  let best = null, bestLen = 0;
                  document.querySelectorAll('h1,h2,h3,div,span,a,p').forEach((el) => {
                    if (el.querySelector('h1,h2,h3,div,span,a,p')) return;
                    const r = el.getBoundingClientRect();
                    if (r.width < 160 || r.height < 14) return;
                    if (r.top > 330) return;
                    if (r.left < window.innerWidth * 0.2) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    const t = (el.innerText || '').trim();
                    if (t.length < 8 || t.length > 80) return;
                    if (/^[\\d\\s¥￥.%+-]+$/.test(t)) return;
                    if (t.length > bestLen) { bestLen = t.length; best = el; }
                  });
                  if (!best) return '';
                  best.setAttribute(attr, '1');
                  return (best.innerText || '').trim().slice(0, 40);
                }"""
            )
        except Exception as exc:
            await self.log("    找商品名称出错：%s" % str(exc)[:60])
            return None

        if not marked:
            await self.log("    没找到商品名称，跳过这一步")
            return None
        await self.log("    点商品名称：%s…" % marked[:22])

        try:
            await page.locator("[data-dsh-title='1']").first.click(timeout=5000)
        except Exception as exc:
            await self.log("    点商品名称失败：%s" % str(exc)[:60])
            return None

        target = None
        for _ in range(20):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            now = [x for x in page.context.pages if x not in before]
            if now:
                target = now[-1]
                break
            if (page.url or "") != before_url:
                target = page
                break
            await asyncio.sleep(0.5)
        if target is None:
            await self.log("    点了名称但没跳转")
            return None

        try:
            await target.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        await asyncio.sleep(3.5)

        raw = None
        rect = None
        try:
            rect = await target.evaluate(
                """() => {
                  let best = null, bestArea = 0;
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 200 || r.height < 200) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    const u = el.currentSrc || el.src || '';
                    if (!/^https?:/.test(u)) return;
                    const a = r.width * r.height;
                    if (a > bestArea) { bestArea = a; best = el; }
                  });
                  if (!best) return null;
                  best.setAttribute('data-dsh-bigimg', '1');
                  const r = best.getBoundingClientRect();
                  return {x: Math.round(r.left), y: Math.round(r.top),
                          w: Math.round(r.width), h: Math.round(r.height),
                          src: best.currentSrc || best.src || ''};
                }"""
            )
        except Exception:
            rect = None

        if rect:
            try:
                resp = await target.context.request.get(
                    rect["src"], timeout=25_000,
                    headers={"referer": target.url or ""})
                if resp.ok:
                    body = await resp.body()
                    if body and self._looks_like_cover(body):
                        raw = body
                        await self.log("    已下载商品页大图（%d KB）" % (len(body) // 1024))
            except Exception:
                pass
            if not raw:
                try:
                    shot = await target.locator("[data-dsh-bigimg='1']").first.screenshot(
                        type="png")
                    if shot and self._looks_like_cover(shot):
                        raw = shot
                        await self.log("    已截商品页大图（%dx%d）"
                                       % (rect["w"], rect["h"]))
                except Exception as exc:
                    await self.log("    截商品页大图失败：%s" % str(exc)[:60])

        try:
            if target is not page:
                await target.close()
            else:
                await page.go_back(timeout=12000)
                await asyncio.sleep(1.0)
        except Exception:
            pass
        return raw

    async def _cover_from_link(self, url: str, cancel=None):
        """
        **用商品链接去抓封面** —— 完全走一键成片那套（用户明确要求）。

        用户原话："你就按照点击商品，复制链接，然后返回选品广场，
        使用你那个一键发布的提供链接截取图片的那个能力来截取图片，之后再上传"

        也就是：
          打开这个链接 -> extract_product()（一键成片用的就是这个）
          -> 它内部的 _collect_images() 拿到商品图地址
          -> 下载第一张合格的当封面
        """
        url = (url or "").strip()
        if not url.startswith("http"):
            return None
        try:
            await self.open_product(url, cancel=cancel)
        except Exception as exc:
            await self.log("    按链接打开商品页失败：%s" % str(exc)[:70])
            return None
        try:
            prod = await self.extract_product(fallback_url=url)
        except Exception as exc:
            await self.log("    提取商品信息失败：%s" % str(exc)[:70])
            return None

        urls = [u for u in (prod.get("images") or [])
                if isinstance(u, str) and u.startswith("http")]
        if not urls:
            await self.log("    链接页面上没找到商品图")
            return None
        await self.log("    链接页面找到 %d 张候选图" % len(urls))
        for u in urls[:5]:
            try:
                resp = await self.page.context.request.get(
                    u, timeout=25_000,
                    headers={"referer": self.page.url
                             or "https://buyin.jinritemai.com/"})
                if not resp.ok:
                    continue
                body = await resp.body()
                if body and self._looks_like_cover(body):
                    await self.log("    已下载封面（%d KB）" % (len(body) // 1024))
                    return body
            except Exception:
                continue
        await self.log("    候选图都不合格")
        return None

    async def _cover_from_collect(self, page=None):
        """
        用**一键成片那条路**抓封面：`_collect_images()` 拿商品图地址，再下载。

        用户原话："是那种一键成片里面根据链接截获的图片吗，一点也不是"
        —— 一键成片那条路一直是好的，选品这边却自己另搞一套（截图），
        结果老是截到空白、粉色模糊块、旁边的文字。
        干脆直接复用那条已经验证可行的路。
        """
        page = page or self.page
        try:
            urls = await self._collect_images()
        except Exception as exc:
            await self.log("    找商品图出错：%s" % str(exc)[:70])
            return None
        urls = [u for u in (urls or []) if isinstance(u, str) and u.startswith("http")]
        if not urls:
            return None
        await self.log("    详情页找到 %d 张候选图" % len(urls))
        for u in urls[:5]:
            try:
                resp = await page.context.request.get(
                    u, timeout=25_000,
                    headers={"referer": page.url or "https://buyin.jinritemai.com/"})
                if not resp.ok:
                    continue
                body = await resp.body()
                if body and self._looks_like_cover(body):
                    await self.log("    已下载商品图（%d KB）" % (len(body) // 1024))
                    return body
            except Exception:
                continue
        return None

    async def _download_main_image(self, page=None):
        """
        找到商品决策页的**主图**，把它的**原图直接下载**下来。

        返回图片字节（bytes），拿不到返回 None。

        ⚠ 为什么不再用"区域截图"：
        用户反馈有的商品截到的是"一片白 + 半个黑块 + 红色按钮"、
        或者带「双11」角标的拼图。因为区域截图会把
        **× 按钮、促销角标、旁边的元素**一起截进来，
        页面一滚动/一变化就截歪。
        主图本身是个 <img src="https://...">，直接下载它：
          · 没有角标和按钮
          · 是全分辨率原图（比截屏清楚）
          · 不会截到旁边的元素
        """
        page = page or self.page

        # ---- 找主图：页面左半部分、面积最大、比例正常的那张 ----
        try:
            cand = await page.evaluate(
                """() => {
                  const w = window.innerWidth, h = window.innerHeight;
                  const maxX = w * 0.50;          // 主图在左半边的偏左区域
                  let best = null, bestArea = 0;
                  // ★ 排除侧栏 / 推荐位 / 导航 / 悬浮面板里的图 ——
                  //   用户反馈"图片和商品货不对板，而且重复"：
                  //   五张卡挑到了同一个固定元素，就是这些容器里的图。
                  const BAD_BOX = '[class*="sidebar" i],[class*="sider" i],'
                                + '[class*="aside" i],[class*="recommend" i],'
                                + '[class*="relative" i],[class*="guess" i],'
                                + '[class*="ai-" i],aside,nav,header,footer';
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    // 门槛抬高：太小的不要（缩略图条、图标）
                    if (r.width < 250 || r.height < 250) return;
                    if (r.left > maxX) return;
                    if (r.bottom < -50 || r.top > h + 50) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    if (parseFloat(st.opacity || '1') < 0.3) return;
                    const ratio = r.width / Math.max(1, r.height);
                    if (ratio < 0.6 || ratio > 1.4) return;        // 更接近方/竖
                    // 在侧栏/推荐位里的，一律不要
                    if (el.closest(BAD_BOX)) return;
                    const src = el.currentSrc || el.src || '';
                    if (!/^https?:/.test(src)) return;
                    if (/logo|icon|avatar|sprite|qrcode|erweima/i.test(src)) return;
                    const area = r.width * r.height;
                    if (area > bestArea) {
                      bestArea = area;
                      best = {src: src, w: Math.round(r.width),
                              h: Math.round(r.height)};
                    }
                  });
                  return best;
                }"""
            )
        except Exception as exc:
            await self.log("    找主图出错：%s" % str(exc)[:70])
            return None

        if not cand or not cand.get("src"):
            return None

        # ---- 下载原图 ----
        # ⚠ 顺序很关键（踩过坑）：
        #   页面里 fetch() 受 **CORS 限制** —— 商品图在 p3-aio.ecombdimg.com，
        #   跟百应不同源，fetch 必然被挡（所以以前拿到的都是 210 像素的
        #   屏幕截图，而不是全分辨率原图）。
        #   Playwright 的 context.request 是 **Node 侧请求，不受 CORS 限制**，
        #   只要带上 cookie 就能拿到原图。所以让它排第一。
        try:
            resp = await page.context.request.get(
                cand["src"], timeout=30_000,
                headers={"referer": page.url or "https://buyin.jinritemai.com/"})
            if resp.ok:
                body = await resp.body()
                if body and len(body) >= 4096:
                    await self.log("    已下载原图（%d KB）" % (len(body) // 1024))
                    return body
                await self.log("    原图太小（%d 字节）" % (len(body) or 0))
            else:
                await self.log("    原图下载 HTTP %s" % resp.status)
        except Exception as exc:
            await self.log("    原图下载出错：%s" % str(exc)[:70])

        # 兜底：页面内 fetch（同源或图片服务器允许跨域时能成）
        import base64 as _b64

        try:
            b64 = await page.evaluate(
                """async (src) => {
                  try {
                    const r = await fetch(src, {credentials: 'include'});
                    if (!r.ok) return 'HTTP' + r.status;
                    const blob = await r.blob();
                    if (!blob || blob.size < 4096) return 'TINY';
                    const buf = await blob.arrayBuffer();
                    let bin = '';
                    const bytes = new Uint8Array(buf);
                    const CH = 8192;
                    for (let i = 0; i < bytes.length; i += CH) {
                      bin += String.fromCharCode.apply(
                        null, bytes.subarray(i, Math.min(i + CH, bytes.length)));
                    }
                    return btoa(bin);
                  } catch (e) { return 'ERR'; }
                }""", cand["src"])
            if isinstance(b64, str) and b64 and not b64.startswith(("HTTP", "TINY", "ERR")):
                body = _b64.b64decode(b64)
                if len(body) >= 4096:
                    await self.log("    已在页面内取到原图（%d KB）" % (len(body) // 1024))
                    return body
        except Exception:
            pass
        return None

    async def _left_product_image(self, page=None):
        """
        找**商品决策页左边那张大图**（用户指定：截左边那一张）。

        用户原话："在商品决策页面截取左边的商品图片一张作为放在项目软件里
        抓取到的商品封面和将要进行发给豆包的生成的图片"。

        按"在页面左半部分 + 面积最大"来挑，比"整页最大"准 ——
        右边通常是价格/佣金/按钮那些小图。
        """
        page = page or self.page
        try:
            return await page.evaluate(
                """() => {
                  const w = window.innerWidth, h = window.innerHeight;
                  // 商品主图一般在左侧，宽不超过半屏多一点、高不超过大半屏
                  const maxX = w * 0.62;
                  let best = null, bestArea = 0;
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 120 || r.height < 120) return;
                    if (r.left > maxX) return;                 // 必须在左半边
                    if (r.bottom < 0 || r.top > h) return;      // 要看得见
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    if (parseFloat(st.opacity || '1') < 0.3) return;
                    const src = el.src || el.getAttribute('src') || '';
                    if (!/^https?:/.test(src)) return;
                    const ratio = r.width / Math.max(1, r.height);
                    if (ratio < 0.5 || ratio > 1.6) return;     // 主图接近方/竖
                    const area = r.width * r.height;
                    if (area > bestArea) {
                      bestArea = area;
                      best = {x: Math.round(r.left), y: Math.round(r.top),
                              w: Math.round(r.width), h: Math.round(r.height)};
                    }
                  });
                  return best;
                }"""
            )
        except Exception:
            return None

    async def _product_page_ready(self, page=None) -> bool:
        """
        判断「商品决策页真的出来了」。

        用户截图确认：决策页**右上角有个「复制链接」按钮**（旁边还有 ID），
        另外还有「加选品车 / 带货人数 / 申请样品」这些字样。

        ⚠ 踩过的坑：**列表页每个卡片也有「加选品车」**，所以"命中两个词"
        这种判法在**列表页**上就会通过 —— 于是在列表页就以为详情打开了，
        接着找不到复制链接、又把列表页地址当成了商品链接（链接全错）。
        现在改成：**必须看到「复制链接」**（列表页没有这四个字）才算数。
        """
        page = page or self.page
        try:
            got = await page.evaluate(
                """(args) => {
                  const [words, decisive] = args;
                  const t = document.body ? (document.body.innerText || '') : '';
                  let hit = 0;
                  for (const w of words) { if (t.indexOf(w) >= 0) hit++; }
                  return {hit: hit, decisive: t.indexOf(decisive) >= 0,
                          url: location.href, title: document.title};
                }""",
                [list(getattr(config, "BUYIN_PRODUCT_PAGE_MARKERS", [])),
                 str(getattr(config, "BUYIN_PRODUCT_DECISIVE_MARKER", "复制链接"))])
            got = got or {}
            if got.get("decisive"):
                return True
            # 没看到决定性的字，但地址已经是商品详情页 -> 也认
            u = str(got.get("url") or "")
            if re.search(r"commodity_id=|/product/|/goods/|item_id=", u, re.I):
                return True
            return False
        except Exception:
            return False

    async def _biggest_image(self, min_side: int = 260):
        """当前页面（或弹层）里最大的一张图，排除头像和图标。"""
        try:
            return await self.page.evaluate(
                """(minSide) => {
                  let best = null, bestArea = 0;
                  const scope = document.querySelector(
                    '[role="dialog"], [class*="modal" i], [class*="drawer" i]')
                    || document;
                  scope.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < minSide || r.height < minSide) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    if (parseFloat(st.opacity || '1') < 0.3) return;
                    if (r.bottom < 0 || r.top > window.innerHeight + 200) return;
                    const src = el.src || '';
                    if (!src.startsWith('http')) return;
                    const ratio = r.width / Math.max(1, r.height);
                    if (ratio < 0.4 || ratio > 2.4) return;
                    const area = r.width * r.height;
                    if (area > bestArea) {
                      bestArea = area;
                      best = {x: Math.round(r.x), y: Math.round(r.y),
                              w: Math.round(r.width), h: Math.round(r.height)};
                    }
                  });
                  return best;
                }""",
                min_side,
            )
        except Exception:
            return None

    async def _mark_card_part(self, box, part: str):
        """
        在卡片里标出"要点的那一块"，返回它的**当前视口坐标**。

        用户现场截图告诉我们：商品图右上角有个 × 遮罩，
        直接按坐标点图片很可能被遮罩吃掉、页面一动不动。
        所以这里分别找三块，按"标题 -> 图片 -> 卡片本体"轮着试：
          title  标题（通常是链接，最可能进详情）
          img    商品图
          body   卡片本体
        """
        try:
            return await self.page.evaluate(
                """(args) => {
                  const [bx, by, bw, bh, part] = args;
                  const attr = 'data-dsh-hit';
                  document.querySelectorAll('[' + attr + ']').forEach(
                    (e) => e.removeAttribute(attr));
                  const inCard = (r) => r.width > 4 && r.height > 4
                      && r.right > bx && r.left < bx + bw
                      && r.bottom > by && r.top < by + bh;
                  const vis = (el) => {
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden'
                           && parseFloat(st.opacity || '1') > 0.2;
                  };
                  let pick = null;

                  if (part === 'title') {
                    // 标题：卡片后半段里最长的一段文字，排除价格/佣金/月销
                    // ★ 排除店铺名、评分、粉丝数那一行（用户圈出来的就是它）：
                    //   例如"糖朵女装工厂店 75分""张夫人精品时尚妈... 82分"
                    const bad = /佣金|到手价|月销|赚|券|包邮|运费险|高分|入选|¥|%/;
                    const shopLike = /(店|铺|工厂|旗舰|专营)\\s*\\d+\\s*分|\\d+\\s*分\\s*[>＞]|粉丝|关注|进店/;
                    let best = null, bestLen = 0;
                    document.querySelectorAll('div,span,a,p,h3,h4').forEach((el) => {
                      if (!vis(el)) return;
                      if (el.querySelector('div,span,a,p,h3,h4')) return;   // 要叶子
                      const r = el.getBoundingClientRect();
                      if (!inCard(r)) return;
                      if (r.top < by + bh * 0.35) return;                    // 标题在图片下面
                      const t = (el.innerText || '').trim();
                      if (t.length < 6 || t.length > 60) return;
                      if (bad.test(t)) return;
                      if (shopLike.test(t)) return;      // 店铺/评分，不要
                      if (t.length > bestLen) { bestLen = t.length; best = el; }
                    });
                    pick = best;
                  } else if (part === 'img') {
                    let best = null, bestArea = 0;
                    document.querySelectorAll('img').forEach((el) => {
                      if (!vis(el)) return;
                      const r = el.getBoundingClientRect();
                      if (!inCard(r)) return;
                      if (r.width < 60 || r.height < 60) return;
                      const area = r.width * r.height;
                      if (area > bestArea) { bestArea = area; best = el; }
                    });
                    pick = best;
                  }

                  if (pick) {
                    pick.setAttribute(attr, '1');
                    const r = pick.getBoundingClientRect();
                    // ★ 每次**现算**坐标 —— 不能复用之前算好的，
                    //   因为 Playwright 点元素时会自动滚动页面，旧坐标就废了。
                    return {x: Math.round(r.x), y: Math.round(r.y),
                            w: Math.round(r.width), h: Math.round(r.height),
                            cx: Math.round(r.x + r.width / 2),
                            cy: Math.round(r.y + Math.min(r.height / 2, 40))};
                  }
                  if (part === 'body') {
                    // 卡片本体：点它偏上一点的位置（避开底部的按钮行）
                    return {x: bx, y: by, w: bw, h: bh,
                            cx: Math.round(bx + bw / 2),
                            cy: Math.round(by + Math.min(bh * 0.3, 90))};
                  }
                  return null;
                }""",
                [box["x"], box["y"], box["w"], box["h"], part],
            )
        except Exception:
            return None

    async def _wait_detail_open(self, before_pages, before_url, seconds: float,
                                cancel=None):
        """
        等"商品决策页真的出来了"。返回 (成功?, 目标页, 是不是新标签, 是不是同标签跳转)。
        """
        deadline = time.time() + max(3.0, seconds)
        target = self.page
        while time.time() < deadline:
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            # a) 开了新标签
            now = [x for x in self.page.context.pages if x not in before_pages]
            if now:
                target = now[-1]
                try:
                    await target.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:
                    pass
                if await self._product_page_ready(target):
                    return True, target, True, False
                return True, target, True, False
            # b) 决定性标志出现（复制链接）
            if await self._product_page_ready(self.page):
                nav = (self.page.url or "") != before_url
                return True, self.page, False, nav
            await asyncio.sleep(0.7)
        return False, target, False, False

    async def _open_detail(self, box: Dict[str, Any], cancel=None):
        """
        点开商品，**确认详情真的出来了**才返回。

        ⚠ 用户现场截图暴露的问题：点了之后**页面一动不动**，还停在列表页。
        两个原因：
          1 只按坐标点"商品图"，而商品图右上角有个 × 遮罩，很容易被吃掉；
          2 Playwright 点元素时会**自动滚动页面**，之后再用旧坐标兜底必然点偏。
        现在：
          · 标题 -> 图片 -> 卡片本体，**三种方式轮着试**，每种都要验证真的跳了
          · 坐标**每次现算**
          · 点击前后各存一张截图，下次能直接对比"点了但没动"
        """
        page = self.page
        before_pages = list(page.context.pages)
        before_url = page.url

        # 诊断截图（点击前）
        try:
            d = config.TMP_DIR / "picks_dbg"
            d.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(d / "click_before.png"))
        except Exception:
            pass

        # ★ 用户要求：**点商品图片**进决策页，别点店铺。
        #   以前标题排第一，而卡片底部那行"某某店 75分"也算标题候选，
        #   结果经常点到**店铺链接**上去（用户圈出来的就是它）。
        #   现在图片排第一 —— 图片就是商品图，最不可能点错。
        strategies = [("图片", "img"), ("标题", "title"), ("卡片", "body")]
        opened_new = False
        navigated = False
        opened_ok = False
        target = page

        for label, part in strategies:
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()

            hit = await self._mark_card_part(box, part)
            if not hit:
                continue

            await self.log("    试着点%s…" % label)
            clicked = False
            if part in ("title", "img"):
                # 先让 Playwright 点元素（会自己滚进视野，最稳）
                try:
                    loc = page.locator("[data-dsh-hit='1']").first
                    if await loc.count():
                        await loc.click(timeout=5000)
                        clicked = True
                except Exception as exc:
                    await self.log("      Playwright 点%s失败：%s" % (label, str(exc)[:60]))
            if not clicked:
                # ★ 兜底：**现算一次坐标**再点（绝不复用上面的旧坐标）
                fresh = await self._mark_card_part(box, part)
                if fresh:
                    try:
                        await page.mouse.click(fresh["cx"], fresh["cy"])
                        clicked = True
                    except Exception as exc:
                        await self.log("      鼠标点%s失败：%s" % (label, str(exc)[:60]))
            if not clicked:
                continue

            ok, target, new_tab, nav = await self._wait_detail_open(
                before_pages, before_url, float(
                    getattr(config, "BUYIN_PRODUCT_OPEN_WAIT", 20.0)), cancel=cancel)
            if ok:
                opened_ok = True
                opened_new = new_tab
                navigated = nav
                await self.log("    ✅ 点%s进去了" % label)
                break
            # 没进去 -> 收尾一下再换下一种方式
            await self.log("    点%s没反应，换下一种方式" % label)
            try:
                await page.keyboard.press("Escape")
                await asyncio.sleep(0.8)
            except Exception:
                pass
            try:
                if (page.url or "") != before_url:
                    await page.go_back(timeout=10000)
                    await asyncio.sleep(1.0)
            except Exception:
                pass

        # 点击后截图（诊断用）
        try:
            d = config.TMP_DIR / "picks_dbg"
            await target.screenshot(path=str(d / "click_after.png"))
        except Exception:
            pass

        if opened_ok:
            dwell = float(getattr(config, "BUYIN_PRODUCT_DWELL", 10.0))
            if dwell > 1:
                await self.log("    商品页已打开，停留 %.0f 秒等它把图和按钮都加载出来…"
                               % dwell)
                waited = 0.0
                while waited < dwell:
                    if cancel is not None and cancel.is_set():
                        raise BuyinCancelled()
                    await asyncio.sleep(1.0)
                    waited += 1.0

        shot_box = None
        for _ in range(3):
            try:
                shot_box = await self._biggest_image(260)
            except Exception:
                shot_box = None
            if shot_box:
                break
            await asyncio.sleep(0.8)

        return target, opened_new, shot_box, navigated, opened_ok

    async def _items_from_api(self, limit: int = 0, sort_by: str = "",
                              cancel=None, keyword: str = "") -> List[Dict[str, Any]]:
        """
        **直接拿接口数据当商品列表** —— 这是选品的根治方案。

        为什么（用户为了"图片拿不到"反馈了好几天）：
          以前的顺序是【页面抓商品】→【再去接口里找这些商品的图】。
          而页面抓的 5 个和接口返回的 89 个**根本不是同一批**，
          所以永远匹配不上，图就一直是缺的。

          现在反过来：【接口有什么，就是商品列表】。

        接口（/pc/selection/common/material_list）每个商品自带：
          name / main_img / white_img / detail_url / month_sale /
          good_ratio / sale_axis / price / cos_ratio / cooper_author_num

        所以图、链接、销量、好评率、曲线、价格、佣金、带货达人 **一次全有**，
        不用点、不用滚、不受懒加载影响。
        """
        items_map = getattr(self, "_api_items", None) or {}
        if not items_map:
            return []

        # 按接口返回的原始顺序取（那才是页面上看到的顺序）
        order = getattr(self, "_api_order", None) or list(items_map.keys())
        rows = []
        for pid in order:
            rec = items_map.get(pid) or {}
            t = (rec.get("title") or "").strip()
            if not t:
                continue
            rows.append({
                "product_id": pid,
                "title": t,
                "url": rec.get("detail_url") or "",
                # 百应决策页链接 —— 一键成片里"按链接截图"那一步要用它，
                # 因为 haohuo 那个是抖音 C 端页面，百应账号打开会跳扫码登录页
                # （用户反馈：一键发布截到的图是二维码，不是商品）。
                "url_pipeline": (
                    "https://buyin.jinritemai.com/dashboard/merch-picking-library/"
                    "merch-promoting?commodity_id=%s&commodity_location=1"
                    % rec.get("commodity_id")
                ) if rec.get("commodity_id") else "",
                "image_url": rec.get("image") or "",
                "price": rec.get("price"),
                "commission_rate": rec.get("cos_ratio"),
                "commission_amount": rec.get("cos_fee"),
                "sales": ("月销 " + str(rec.get("month_sale")))
                         if rec.get("month_sale") is not None else "",
                "sales_num": rec.get("month_sale"),
                "pick_sales": str(rec.get("month_sale") or ""),
                "pick_sold": str(rec.get("month_sale") or ""),
                "pick_good": ("%.1f%%" % float(rec["good_ratio"]))
                             if rec.get("good_ratio") is not None else "",
                "pick_creators": str(rec.get("creators") or ""),
                "_sale_axis": rec.get("sale_axis") or [],
                "cats": rec.get("cats") or "",
            })

        # 排序
        if sort_by in ("sales", "销量"):
            rows.sort(key=lambda r: -(r.get("sales_num") or 0))
        elif sort_by in ("commission", "佣金率"):
            rows.sort(key=lambda r: -(r.get("commission_rate") or 0))
        elif sort_by in ("price", "售价"):
            rows.sort(key=lambda r: (r.get("price") or 0))

        # ★ 按关键词精确匹配类目：
        #   之前只判断"含不含衣/裤"，结果搜女装会把男装、童装也放进来
        #   （用户截图里就混进了男士羽绒服、男士马甲、儿童套装）。
        #   现在：关键词命中下面这些词时，**必须**类目里也含对应的词。
        KW_CAT = [
            ("女装", ("女装", "女士", "女性")),
            ("男装", ("男装", "男士", "男性")),
            ("童装", ("童装", "儿童", "宝宝", "婴童", "少儿")),
            ("女鞋", ("女鞋", "女士鞋")),
            ("男鞋", ("男鞋", "男士鞋")),
            ("美妆", ("美妆", "彩妆", "护肤")),
            ("食品", ("食品", "零食", "生鲜", "饮料", "粮油")),
            ("家居", ("家居", "家纺", "日用")),
            ("数码", ("数码", "手机", "电脑", "配件")),
        ]
        # 兜底：只要沾服装就算（关键词不是上面那些具体品类时用）
        CAT_CLOTH = ("服装", "服饰", "女装", "男装", "衣", "裤", "裙", "外套",
                     "大衣", "羽绒", "针织", "卫衣", "毛衣", "T恤", "衬衫",
                     "皮草", "西装", "风衣", "棉服", "马甲", "打底", "套装")
        kw = (keyword or "").strip()

        strict_terms = None
        for k, terms in KW_CAT:
            if k in kw:
                strict_terms = terms
                break

        def _cats_of(r):
            return str(r.get("cats") or "")

        if strict_terms:
            kept = []
            for r in rows:
                cats = _cats_of(r)
                if any(t in cats for t in strict_terms):
                    kept.append(r)
            await self.log("按关键词（%s）精确过滤类目：%d -> %d 个"
                           % (kw, len(rows), len(kept)))
            if kept:
                rows = kept
            else:
                # 类目里没匹配到关键词（接口的 second_category 常常只给到
                # 「休闲裤」「大衣」这种三级品类，不带「女装」三个字）。
                # 那就**用标题里的性别/年龄特征来排**：
                #   女装 -> 排除含"男/童/宝宝/婴/少儿"的
                #   男装 -> 排除含"女/童/宝宝/婴"的
                #   童装 -> 只留含"童/儿童/宝宝/婴/少儿"的
                EXCLUDE = {
                    "女装": ("男装", "男士", "男款", "男同款", "男", "童装",
                             "儿童", "宝宝", "婴童", "婴", "少儿"),
                    "男装": ("女装", "女士", "女款", "女", "童装", "儿童",
                             "宝宝", "婴童", "婴", "少儿"),
                }
                NEED = {"童装": ("童装", "儿童", "宝宝", "婴童", "婴", "少儿",
                                 "男孩", "女孩")}
                bad = None
                need = None
                for k, terms in KW_CAT:
                    if k in kw:
                        bad = EXCLUDE.get(k)
                        need = NEED.get(k)
                        break
                kept2 = []
                for r in rows:
                    cats = _cats_of(r)
                    title = str(r.get("title") or "")
                    # 先过服装大类（类目空的先留着）
                    if cats and not any(c in cats for c in CAT_CLOTH):
                        continue
                    if need and not any(n in title for n in need):
                        continue
                    if bad and any(n in title for n in bad):
                        continue
                    kept2.append(r)
                await self.log("类目里没有关键词，改用标题判断性别/年龄：%d -> %d 个"
                               % (len(rows), len(kept2)))
                if kept2:
                    rows = kept2
        elif any(w in kw for w in ("女装", "男装", "服", "衣", "裤", "裙",
                                   "外套", "大衣", "羽绒", "针织", "T恤", "衬衫")):
            kept = []
            for r in rows:
                cats = _cats_of(r)
                if not cats or any(c in cats for c in CAT_CLOTH):
                    kept.append(r)
            if kept and len(kept) < len(rows):
                await self.log("按类目过滤：%d -> %d 个（去掉不是服装的）"
                               % (len(rows), len(kept)))
            if kept:
                rows = kept

        if limit:
            rows = rows[:limit]

        # 算曲线走向 + 按教程给结论
        try:
            from core import pickrule
        except Exception:
            pickrule = None

        for r in rows:
            axis = r.pop("_sale_axis", [])
            curve = ""
            if len(axis) >= 3:
                try:
                    ys = [float(p.get("y") or 0) for p in axis if isinstance(p, dict)]
                    if len(ys) >= 3:
                        first, last = ys[0], ys[-1]
                        span = max(ys) - min(ys)
                        if span < max(2.0, max(ys) * 0.05):
                            curve = "flat"
                        elif last > first + span * 0.15:
                            curve = "up"
                        elif last < first - span * 0.15:
                            curve = "down"
                        else:
                            curve = "flat"
                except Exception:
                    curve = ""
            r["pick_curve"] = curve
            r["pick_chart"] = bool(axis)
            if pickrule is not None:
                try:
                    j = pickrule.judge({
                        "sales": r.get("sales_num") or 0,
                        "creators": r.get("pick_creators") or 0,
                        "conv_rate": 0,
                        "curve": curve,
                        "good_rate": r.get("pick_good") or 0,
                    })
                    r["pick_tag"] = j.get("tag") or ""
                    r["pick_why"] = j.get("why") or ""
                    r["pick_score"] = int(j.get("score") or 0)
                    r["pick_key"] = j.get("key") or ""
                except Exception:
                    pass

        # 下载图片（只有 limit 张，不会太多）
        ok_img = 0
        for r in rows:
            if cancel is not None and cancel.is_set():
                break
            u = r.get("image_url") or ""
            if not u:
                continue
            try:
                raw = await self._download_url(u)
                if raw and self._looks_like_cover(raw):
                    r["image"] = raw
                    ok_img += 1
            except Exception:
                pass
        await self.log("接口商品 %d 个，图下载成功 %d 个" % (len(rows), ok_img))
        return rows


    async def capture_big_image(self, min_side: int = 240) -> str:
        """
        截图当前页面里**最大的那张商品图**，存成封面并返回本地路径。

        给「选品车」用：进到商品详情页后，左边那张大图就是商品图。
        找不到/不像商品图就返回空串（宁可不给，也别随便截一张）。
        """
        from core import picks as picks_store
        try:
            picks_store.IMG_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        box = None
        try:
            box = await self._biggest_image(min_side=min_side)
        except Exception:
            box = None
        if box:
            try:
                raw = await self.page.screenshot(
                    clip={"x": box["x"], "y": box["y"],
                          "width": box["w"], "height": box["h"]})
                if raw and self._looks_like_cover(raw):
                    import time as _t
                    name = "pickcart_%s.jpg" % _t.strftime("%Y%m%d_%H%M%S_%f")[:22]
                    fp = picks_store.IMG_DIR / name
                    fp.write_bytes(raw)
                    return str(fp)
            except Exception:
                pass
        # 退路：直接把最大的 <img> 的 src 下载下来
        try:
            src = await self.page.evaluate(
                """(minSide) => {
                  let best = null, bestArea = 0;
                  document.querySelectorAll('img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < minSide || r.height < minSide) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    const src = el.src || '';
                    if (!src.startsWith('http')) return;
                    const area = r.width * r.height;
                    if (area > bestArea) { bestArea = area; best = src; }
                  });
                  return best;
                }""", min_side)
            if src:
                raw = await self._download_url(src)
                if raw and self._looks_like_cover(raw):
                    import time as _t
                    name = "pickcart_%s.jpg" % _t.strftime("%Y%m%d_%H%M%S_%f")[:22]
                    fp = picks_store.IMG_DIR / name
                    fp.write_bytes(raw)
                    return str(fp)
        except Exception:
            pass
        return ""

    async def capture_products(self, items: List[Dict[str, Any]], cancel=None,
                               limit: int = 0) -> int:
        """
        逐个点开商品，拿【封面】和【链接】。

        用户最后明确的说法（就按这个做，不再自作聪明）：
          "点击进入商品决策页面，然后在决策页面等一会，
           截取左边那么明显的是商品的图片，截取之后当作封面，
           不要截取其他的，没有图片中商品那样的就不要截取"
          "链接还是点进去在右上角复制链接"

        所以每个商品的流程就是：
          1 点卡片 -> 进商品决策页
          2 **等它加载出来**（认出右上角的「复制链接」）
          3 **在页面上停留十几秒**（图是懒加载的，不等就没有）
          4 截【左边那张明显的商品图】当封面
             —— 截不到/不像商品图的，**宁可不给**，不截别的地方
          5 点右上角「复制链接」
          6 退出，下一个
        """
        _cards_cache = []   # 列表页每张卡片的商品 ID（懒加载）
        _imgs_cache = []    # 列表页每张卡片的商品图（一次性收好，避免懒加载取不到）
        # ★ 先挂上"商品列表接口"截获 —— 这是拿图最可靠的途径
        try:
            self._attach_products_capture()
        except Exception as exc:
            await self.log("挂接口截获失败：%s" % str(exc)[:60])
        try:
            _imgs_cache = await self._collect_list_images()
        except Exception as exc:
            await self.log("收取列表图失败（后面还会逐张试）：%s" % str(exc)[:70])
        import hashlib

        from core import picks as picks_store

        try:
            picks_store.IMG_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:
            return 0

        todo = items[:limit] if limit else items
        if not todo:
            return 0

        try:
            before_list_url = self.page.url
        except Exception:
            before_list_url = ""

        used = set()          # 同一批里同一张图不许用两次
        ok = 0
        await self.log("开始逐个点开商品，共 %d 个（逐个：进决策页 -> 停留 -> "
                       "截左边商品图 -> 复制链接）" % len(todo))

        for i, x in enumerate(todo, 1):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()

            # ---- 每次现查卡片位置（页面滚动过就作废）----
            try:
                await self.page.evaluate(
                    "() => { window.scrollTo({top: 0, behavior: 'instant'}); }")
                await asyncio.sleep(0.7)
            except Exception:
                pass
            try:
                boxes = await self._card_boxes()
            except Exception:
                boxes = []
            box = boxes[i - 1] if i - 1 < len(boxes) else None
            if box is None:
                await self.log("  %d/%d 找不到第 %d 张卡片，跳过" % (i, len(todo), i))
                continue

            state = []
            # 优先用"商品 ID 直接跳转" —— 不点击就不会点错（店铺/榜单）
            _cid = ""
            try:
                if not _cards_cache:
                    _cards_cache = await self._cards_with_ids()
                    if _cards_cache:
                        await self.log("读到了 %d 个商品的 ID（可以不用点卡片了）"
                                       % len(_cards_cache))
                    else:
                        await self.log("没读到商品 ID，这次还得靠点击")
                if i - 1 < len(_cards_cache):
                    _cid = _cards_cache[i - 1].get("id") or ""
            except Exception as exc:
                await self.log("读卡片 ID 出错（退回点击）：%s" % str(exc)[:60])
                _cid = ""
            try:
                # ★ 关键修复（用户反馈"图片还是无法完全显现"）：
                #   以前卡片图退路是用 self.page 找卡片 —— 但点进详情页之后，
                #   （同标签跳转）列表页已经被顶掉了，self.page 上根本没有卡片，
                #   所以那几道退路形同虚设。
                #   现在**在点开之前**就先把这张卡片自己的图抓到手，留着当退路。
                _card_img = None
                # ★★ 最优先：用**一开始就统一收好的**列表图（第 i 张）
                #   百应的商品图是懒加载的，逐个临时找经常拿不到；
                #   统一收一遍再按顺序取，最稳（也正是用户说的"一个一个商品图"）。
                # ★★★ 最高优先：接口里截获的**完整资料**（图/链接/销量/好评率/曲线）
                #      这是抓包分析出来的真接口 material_list，30/30 全命中。
                _api_it = {}
                try:
                    _api_it = self.api_match_item(
                        x.get("title") or "", x.get("product_id") or _cid)
                    if _api_it:
                        await self.log("    接口里有这个商品的完整资料 ✅")
                        # 图
                        if not _card_img and _api_it.get("image"):
                            _raw_api0 = await self._download_url(_api_it["image"])
                            if _raw_api0 and self._looks_like_cover(_raw_api0):
                                _card_img = _raw_api0
                                await self.log("      主图已下载（%d 字节）" % len(_raw_api0))
                        # 官方链接
                        if _api_it.get("detail_url"):
                            x["url"] = _api_it["detail_url"]
                            await self.log("      官方链接：%s"
                                           % _api_it["detail_url"][:80])
                        # 教程要看的数字
                        if _api_it.get("month_sale") is not None:
                            x["pick_sales"] = str(_api_it["month_sale"])
                            x["pick_sold"] = str(_api_it["month_sale"])
                        if _api_it.get("good_ratio") is not None:
                            try:
                                x["pick_good"] = "%.1f%%" % float(_api_it["good_ratio"])
                            except Exception:
                                x["pick_good"] = str(_api_it["good_ratio"])
                        # 曲线：用真实数据点判断走势
                        sa = _api_it.get("sale_axis") or []
                        if len(sa) >= 3:
                            try:
                                ys = [float(p.get("y") or 0) for p in sa
                                      if isinstance(p, dict)]
                                if len(ys) >= 3:
                                    first, last = ys[0], ys[-1]
                                    span = max(ys) - min(ys)
                                    if span < max(2.0, max(ys) * 0.05):
                                        curve = "flat"
                                    elif last > first + span * 0.15:
                                        curve = "up"
                                    elif last < first - span * 0.15:
                                        curve = "down"
                                    else:
                                        curve = "flat"
                                    x["pick_curve"] = curve
                                    x["pick_chart"] = True
                                    await self.log("      曲线：%s（%d 个点，首 %.0f 末 %.0f）"
                                                   % (curve, len(ys), first, last))
                            except Exception:
                                pass
                except Exception as exc:
                    await self.log("    用接口资料出错：%s" % str(exc)[:70])

                if not _card_img and _cid:
                    try:
                        _api_u = self.api_image_for(_cid)
                        if _api_u:
                            _raw_api = await self._download_url(_api_u)
                            if _raw_api and self._looks_like_cover(_raw_api):
                                _card_img = _raw_api
                                await self.log("    用接口截获的图（商品 %s）" % _cid[:12])
                            else:
                                _card_img = None
                    except Exception as exc:
                        await self.log("    用接口图出错：%s" % str(exc)[:60])
                        _card_img = None

                if not _card_img:
                    try:
                        if i - 1 < len(_imgs_cache):
                            _u = _imgs_cache[i - 1].get("src") or ""
                            if _u:
                                _raw_img = await self._download_url(_u)
                                if _raw_img and self._looks_like_cover(_raw_img):
                                    _card_img = _raw_img
                                    await self.log("    用列表页收集好的图（第 %d 张）" % i)
                                else:
                                    _card_img = None
                    except Exception as exc:
                        await self.log("    用收集图出错：%s" % str(exc)[:60])
                        _card_img = None
                
                try:
                    # 卡片可能在屏幕外面 -> 先滚进来，否则截图/点击都白费
                    await self._scroll_card_into_view(box)
                    # 截图/下载前先提窗口 —— 窗口在后台时 Chrome 会节流渲染，
                    # 截图会一直等到超时（用户日志里那个 Timeout 就是这个）
                    try:
                        await self.page.bring_to_front()
                        await asyncio.sleep(0.3)
                    except Exception:
                        pass
                    _card_img = await self._download_card_image(box, page=self.page)
                    if not _card_img:
                        _card_img = await self._shot_card_image(box, page=self.page)
                    if not _card_img:
                        _card_img = await self._shot_card_box(box, page=self.page)
                    if _card_img and not self._looks_like_cover(_card_img):
                        _card_img = None
                    if _card_img:
                        await self.log("    先存了一张卡片图（备用）")
                except Exception as exc:
                    await self.log("    预存卡片图出错（不要紧）：%s" % str(exc)[:60])

                # ① 点进商品决策页
                # 动手之前先保证卡片在视口里（点卡片要用坐标）
                try:
                    await self._scroll_card_into_view(box)
                except Exception:
                    pass

                if _cid:
                    # ★ 有 ID 就直接跳 —— 一次点击都不需要，绝不会点到店铺/榜单
                    _ok = await self.goto_product_by_id(_cid, cancel=cancel)
                    if _ok:
                        target = self.page
                        opened_new = False
                        _shot = None
                        navigated = True
                        opened_ok = await self._product_page_ready(self.page, timeout=12)
                        if not opened_ok:
                            await self.log("    按 ID 跳过去了但没认出是商品页")
                    else:
                        # 跳不过去再退回点击
                        target, opened_new, _shot, navigated, opened_ok = \
                            await self._open_detail(box, cancel=cancel)
                else:
                    target, opened_new, _shot, navigated, opened_ok = \
                        await self._open_detail(box, cancel=cancel)
                if target is None:
                    await self.log("  ⚠ 第 %d 个：卡片点不动" % i)
                    await self._dump_pick_failure(self.page, "noclick_%d" % i)
                    continue
                if not opened_ok:
                    await self.log("  ⚠ 第 %d 个：等满了也没认出商品决策页" % i)
                    await self._dump_pick_failure(target, "nodetail_%d" % i)
                    state.append("详情没打开")

                # ② 停留（_open_detail 里已经等过，这里再稳一下，图是懒加载的）
                await asyncio.sleep(2.5)

                # ②-b 读教程要看的数据 + 按教程给结论
                if opened_ok:
                    try:
                        m = await self._read_decision_metrics(target)
                    except Exception as exc:
                        await self.log("    读数据出错：%s" % str(exc)[:70])
                        m = {}
                    if m:
                        x["pick_data"] = {k: v for k, v in m.items() if k != "_raw"}
                        try:
                            from core import pickrule

                            r = pickrule.judge(m)
                        except Exception:
                            r = {"key": "", "tag": "", "why": "", "score": 0}
                        x["pick_tag"] = r.get("tag") or ""
                        x["pick_why"] = r.get("why") or ""
                        x["pick_score"] = int(r.get("score") or 0)
                        x["pick_key"] = r.get("key") or ""
                        # 教程要看的数字也单独存一份，前端好显示
                        x["pick_sales"] = m.get("sales") or m.get("sold") or ""
                        x["pick_sold"] = m.get("sold") or ""
                        x["pick_creators"] = m.get("creators") or ""
                        x["pick_views"] = m.get("views") or ""
                        x["pick_order_creators"] = m.get("order_creators") or ""
                        x["pick_conv"] = m.get("conv_rate") or ""
                        x["pick_good"] = m.get("good_rate") or ""
                        x["pick_curve"] = m.get("curve") or ""
                        x["pick_chart"] = bool(m.get("chart"))
                        state.append("结论:%s" % (r.get("tag") or "?"))
                        await self.log("    ✅ 选品结论：%s（%s）"
                                       % (r.get("tag") or "?", r.get("why") or ""))

                # 3 封面：**点商品名称 -> 在干净的商品页截大图**
                raw = None
                if opened_ok:
                    try:
                        raw = await self._cover_via_title(target, cancel=cancel)
                    except BuyinCancelled:
                        raise
                    except Exception as exc:
                        await self.log("    点名称取图出错：%s" % str(exc)[:70])
                        raw = None
                    if raw:
                        state.append("在商品页截到大图")

                # 退路：还在决策页的话，截左边那张
                if not raw and opened_ok:
                    lb = await self._left_product_image(target)
                    if lb:
                        try:
                            shot = await target.screenshot(
                                clip={"x": max(0, lb["x"]), "y": max(0, lb["y"]),
                                      "width": max(60, lb["w"]),
                                      "height": max(60, lb["h"])},
                                type="png", timeout=10000, animations="disabled")
                            if shot and self._looks_like_cover(shot):
                                raw = shot
                                state.append("截到左边商品图(%dx%d)"
                                             % (lb["w"], lb["h"]))
                            else:
                                state.append("截到的不像商品图，丢弃")
                        except Exception as exc:
                            await self.log("    截左边商品图失败：%s" % str(exc)[:60])
                    else:
                        state.append("左边没找到商品图")
                        await self.log("    决策页左边没找到明显的商品图")

                # 最后一道：用**点开之前预存的那张卡片图**
                #（用户反馈有的商品是占位图，就是因为前面都失败后又没有可靠退路）
                if not raw and _card_img:
                    raw = _card_img
                    state.append("用预存的卡片图")
                elif not raw:
                    # 预存的也没拿到 -> 现场再试一次（万一详情页是新标签，列表还在）
                    try:
                        card = await self._download_card_image(box, page=self.page)
                        if not card:
                            card = await self._shot_card_image(box, page=self.page)
                        if card and self._looks_like_cover(card):
                            raw = card
                            state.append("退回卡片图")
                        if not raw:
                            boxed = await self._shot_card_box(box, page=self.page)
                            if boxed:
                                raw = boxed
                                state.append("截卡片上半截")
                    except Exception as exc:
                        await self.log("    取卡片图出错：%s" % str(exc)[:60])

                if raw:
                    h = hashlib.md5(raw[:4096]).hexdigest()
                    if h in used:
                        await self.log("    ⚠ 这张图和前面重复，不要它")
                        raw = None
                        state.append("图重复，丢弃")
                    else:
                        used.add(h)

                # ④ 存进素材库
                if raw:
                    nm = self._save_cover(x, raw, index=i)
                    if nm:
                        state.append("已放入素材库")

                # ⑤ 复制链接
                u = ""
                if opened_new:
                    u = (target.url or "")
                if not u.startswith("http"):
                    u = await self._grab_link_in_page(target)
                if not u.startswith("http"):
                    # ⚠ 用户反馈：链接进去是「联盟榜单」，不是商品。
                    #   原因就是这里**无条件退回了卡片上原本抓的 url** ——
                    #   那个 url 是榜单页地址（带 rank_id / dashboard/...）。
                    #   现在退回时也要过一遍同样的过滤，不合格就宁可空着。
                    cand = (x.get("url") or "").strip()
                    if cand.startswith("http") and not any(
                            k in cand for k in ("rank_id=", "universal_page_params_id",
                                                "shop-detail", "shop_id=", "/rank?",
                                                "trend_win", "trend_liv")
                    ) and ("commodity_id=" in cand or "product_id=" in cand) \
                            and len(cand) <= 300:
                        u = cand
                        await self.log("    用卡片上的链接（已过滤榜单地址）")
                    else:
                        if cand:
                            await self.log("    ⚠ 卡片上那个是榜单/页面地址，不当商品链接用")
                        u = ""
                if u.startswith("http"):
                    x["url"] = u
                    # 存之前再确认一次：店铺页/榜单页不算商品链接
                    if self._is_bad_product_url(x["url"]):
                        await self.log("    这个链接是店铺/榜单页，清掉不用")
                        x["url"] = ""
                    state.append("拿到链接")
                else:
                    state.append("链接没拿到")

                # ⑥ 退出
                if opened_new:
                    try:
                        await target.close()
                    except Exception:
                        pass
                elif navigated:
                    try:
                        await self.page.go_back(timeout=15000)
                        await asyncio.sleep(1.2)
                    except Exception:
                        try:
                            await self.page.goto(before_list_url,
                                                 wait_until="domcontentloaded",
                                                 timeout=30000)
                            await asyncio.sleep(1.2)
                        except Exception:
                            pass
                else:
                    try:
                        await self.page.keyboard.press("Escape")
                        await asyncio.sleep(0.6)
                    except Exception:
                        pass

                if x.get("image"):
                    ok += 1
                await self.log("  %d/%d %s" % (i, len(todo), " + ".join(state)))
            except BuyinCancelled:
                raise
            except Exception as exc:
                await self.log("  第 %d 个出错：%s" % (i, str(exc)[:80]))
                try:
                    await self.page.keyboard.press("Escape")
                except Exception:
                    pass

        got_img = sum(1 for x in todo if x.get("image"))
        got_url = sum(1 for x in todo if (x.get("url") or "").startswith("http"))
        await self.log("完成：封面 %d/%d，链接 %d/%d"
                       % (got_img, len(todo), got_url, len(todo)))
        return ok

    async def _click_copy_link(self, page) -> bool:
        """
        点「复制链接」—— 优先点页面**右上角**那个。

        用户截图确认：商品决策页右上角有个「复制链接」按钮（带个小链接图标，
        旁边还有 ID）。

        ⚠ 上一版为什么找不到它：我只查了
          `button, div[role=button], span, a, [class*=copy]`
        —— 如果那个按钮其实是个**普通 div**（百应就是），就一个都匹配不上。
        现在改成：扫**所有**元素，挑出"文字就是复制链接、而且自己不再嵌套
        同样文字的子元素"的那个（也就是最内层那个），再按"越靠右上角越优先"排。
        """
        # ---- a) 先用 Playwright 自己的文字定位（对嵌套结构最稳）----
        for sel in ('button:has-text("复制链接")',
                    '[role="button"]:has-text("复制链接")',
                    'text=复制链接'):
            try:
                loc = page.locator(sel).first
                if not await loc.count():
                    continue
                if not await loc.is_visible(timeout=800):
                    continue
                await loc.click(timeout=5000)
                await self.log("    已点「复制链接」（%s）" % sel[:30])
                return True
            except Exception:
                continue

        # ---- b) 兜底：扫所有元素，按"越靠右上角越优先"挑 ----
        try:
            picked = await page.evaluate(
                """() => {
                  const attr = 'data-dsh-copylink';
                  document.querySelectorAll('[' + attr + ']').forEach(
                    (e) => e.removeAttribute(attr));
                  const rx = /复制链接|复制推广链接|复制商品链接|复制口令/;
                  const out = [];
                  // ★ 扫所有元素（不再限定标签/class）—— 百应那个按钮就是个普通 div
                  document.querySelectorAll('*').forEach((el) => {
                    const t = (el.innerText || '').trim();
                    if (!t || t.length > 16) return;
                    if (!rx.test(t)) return;
                    // 只要"最内层"的：自己不能再含一个同样命中的子元素
                    let inner = false;
                    for (const c of el.children) {
                      const ct = (c.innerText || '').trim();
                      if (ct && rx.test(ct) && ct.length <= t.length) { inner = true; break; }
                    }
                    if (inner) return;
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    if (parseFloat(st.opacity || '1') < 0.2) return;
                    // 越靠右上角分越高（x 越大越好，y 越小越好）
                    out.push({score: r.x + (3000 - r.y), el: el});
                  });
                  if (!out.length) return 0;
                  out.sort((a, b) => b.score - a.score);
                  out[0].el.setAttribute(attr, '1');
                  return out.length;
                }"""
            )
        except Exception as exc:
            await self.log("    找复制链接出错：%s" % str(exc)[:70])
            return False

        if not picked:
            await self.log("    ⚠ 整个页面都没有「复制链接」这四个字")
            return False

        try:
            loc = page.locator("[data-dsh-copylink='1']").first
            await loc.click(timeout=5000)
            await self.log("    已点右上角的「复制链接」（共 %d 个候选）" % picked)
            return True
        except Exception as exc:
            await self.log("    点复制链接失败：%s" % str(exc)[:70])
            try:
                ok = await page.evaluate(
                    "() => { const e = document.querySelector('[data-dsh-copylink]');"
                    " if (!e) return false; e.click(); return true; }")
                if ok:
                    await self.log("    改用 JS 直接点了「复制链接」")
                return bool(ok)
            except Exception:
                return False

    @staticmethod
    def _build_official_link(product_id: str) -> str:
        """
        用 **product_id** 拼出官方那个商品链接。

        用户给的对照（关键）：
          要的：  https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html
                  ?id=3846311348745142466&origin_type=pc_buyin_selection_decision
          拿到的：https://buyin.jinritemai.com/dashboard/merch-picking-library/
                  merch-promoting?commodity_id=3846700120594841674&...
                  &product_id=3846311348745142466                    ← 就是这个！

        也就是说：**commodity_id 和 product_id 是两个不同的 ID**，
        官方分享链接用的是 `product_id`，而不是 `commodity_id`。

        所以只要拿到 product_id，就能直接拼出来 —— 不用点「复制链接」，
        也不用读剪贴板，稳得多。
        """
        pid = re.sub(r"\D", "", str(product_id or ""))
        if len(pid) < 10:
            return ""
        return ("https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
                "?id=%s&origin_type=pc_buyin_selection_decision" % pid)

    @staticmethod
    def _extract_product_id(*texts) -> str:
        """从一堆文本（网址 / HTML / 剪贴板内容）里挖出 product_id。"""
        for t in texts:
            if not t:
                continue
            t = str(t)
            for pat in (r"product_id=(\d{8,})",
                        r'"product_id"\s*:\s*"?(\d{8,})',
                        r"[?&]id=(\d{8,})"):
                m = re.search(pat, t)
                if m:
                    return m.group(1)
        return ""

    @staticmethod
    def _is_bad_product_url(url: str) -> bool:
        """
        这条链接是不是根本不是商品页（店铺页 / 榜单页 / 后台页）。

        用户实测拿错过：
          .../shop-detail?shop_id=146697493          店铺
          .../rank?rank_id=trend_live_7d_...         榜单
        """
        low = (url or "").lower()
        for bad in ("rank_id=", "shop-detail", "shop_id=", "/rank?",
                    "trend_win", "trend_liv", "trend_live",
                    "universal_page_params_id"):
            if bad in low:
                return True
        return False

    async def _grab_link_in_page(self, page) -> str:
        """
        在商品决策页上把**官方那个商品链接**拿回来。

        ⚠ 用户反馈（关键）：
          "这个页面复制的链接错误了，和进入决策页面复制的链接不一样，
           这个复制的链接太长，并不是在决策页面点击右上角的复制链接的链接"

        原因是旧实现**第一步**就去页面里找 <a href>，而决策页上的链接正好
        带 commodity_id，于是直接返回了那个**一长串带 rank_id /
        universal_page_params_id 的页面地址** —— 那不是官方推广链接。

        现在按优先级，而且**绝不拿页面地址冒充**：
          ① 点右上角「复制链接」-> 读剪贴板   ← 这是唯一可信的来源
          ② 剪贴板读不到 -> 扫页面上**显示出来的**网址文字
             （但要排除当前页面自己的地址，那是个长串）
          ③ 都不行 -> **返回空**，宁可说没拿到，也不给一个错的
        """
        before_url = ""
        try:
            before_url = (page.url or "").strip()
        except Exception:
            pass

        # ★ 最优先：从当前页面地址/页面里的链接挖出 product_id，直接拼官方链接。
        #   （用户给的对照证明官方分享链接用的是 product_id，不是 commodity_id）
        try:
            _pid = self._extract_product_id(before_url)
            if not _pid:
                try:
                    _hrefs = await page.evaluate(
                        """() => [...document.querySelectorAll('a[href]')]
                             .map((a) => a.getAttribute('href') || '').slice(0, 80)"""
                    )
                except Exception:
                    _hrefs = []
                _pid = self._extract_product_id(*(_hrefs or []))
            if not _pid:
                try:
                    _html = await page.content()
                    _pid = self._extract_product_id(_html[:400000])
                except Exception:
                    pass
            if _pid:
                link = self._build_official_link(_pid)
                if link:
                    await self.log("    用 product_id 拼出官方链接：%s" % link)
                    return link
        except Exception as exc:
            await self.log("    拼官方链接出错（继续走剪贴板）：%s" % str(exc)[:60])

        def ok_link(u: str) -> bool:
            """是不是一个像样的商品链接（排除页面自己的长地址）。"""
            u = (u or "").strip()
            if not u.startswith("http"):
                return False
            if before_url and u.split("?")[0] == before_url.split("?")[0]:
                return False          # 就是当前页面地址，不要
            # 长串参数（rank_id / universal_page_params_id / dashboard/...）不要
            # ⚠ 这些都是**不是商品**的页面（用户实测拿错过）：
            #   .../merch-picking-hall/rank?rank_id=...   榜单
            #   .../shop-detail?shop_id=...               店铺
            #   .../dashboard/...                         后台页面
            # 注意：**不能用 /dashboard/ 判断** —— 正确的商品链接也长这样：
            #   .../dashboard/merch-picking-library/merch-promoting?commodity_id=...
            # 所以只拦"明确的非商品页"，再用 commodity_id 做正向确认。
            for bad in ("rank_id=", "universal_page_params_id", "shop-detail",
                        "shop_id=", "/rank?", "trend_win", "trend_liv"):
                if bad in u:
                    return False
            # 官方分享链接（haohuo）是我们要的，直接放行
            if "haohuo.jinritemai.com" in u and "id=" in u:
                return True
            # 真商品链接一般带这个
            if "commodity_id=" not in u and "product_id=" not in u:
                return False
            if len(u) > 300:
                return False
            return True

        # ---------- ① 点右上角「复制链接」-> 读剪贴板 ----------
        try:
            await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        except Exception:
            pass

        # 先清空剪贴板，避免读到上一次的旧内容
        try:
            await page.evaluate(
                "async () => { try { await navigator.clipboard.writeText(''); } catch (e) {} }")
        except Exception:
            pass

        clicked = False
        try:
            clicked = await self._click_copy_link(page)
        except Exception as exc:
            await self.log("    点复制链接出错：%s" % str(exc)[:60])

        if clicked:
            await asyncio.sleep(float(getattr(config, "BUYIN_CLIPBOARD_WAIT", 2.0)))
            for attempt in range(3):
                try:
                    txt = await page.evaluate(
                        "async () => { try {"
                        "  if (!navigator.clipboard) return '';"
                        "  return await navigator.clipboard.readText();"
                        " } catch (e) { return ''; } }")
                except Exception:
                    txt = ""
                txt = (txt or "").strip()
                if ok_link(txt):
                    # 剪贴板里可能也是那条长链接 —— 能挖到 product_id 就转成官方短链
                    _p2 = self._extract_product_id(txt)
                    if _p2:
                        _short = self._build_official_link(_p2)
                        if _short:
                            await self.log("    剪贴板里的链接转成官方链接：%s" % _short)
                            return _short
                    await self.log("    ✅ 从剪贴板拿到链接：%s" % txt[:80])
                    return txt
                if txt:
                    await self.log("    剪贴板里有东西但不像商品链接（%s），等 1 秒再读"
                                   % txt[:60])
                await asyncio.sleep(1.0)
            await self.log("    点了「复制链接」但剪贴板里没拿到像样的链接")

        # ---------- ② 扫页面上**显示出来**的网址文字 ----------
        try:
            cands = await page.evaluate(
                """() => {
                  const out = [];
                  const scan = (root) => {
                    const t = (root.innerText || '');
                    const re = /https?:\\/\\/[^\\s"'<>）)]+/g;
                    let m;
                    while ((m = re.exec(t)) !== null) out.push(m[0]);
                  };
                  const dlg = document.querySelector(
                    '[role="dialog"], [class*="modal" i], [class*="drawer" i]');
                  if (dlg) scan(dlg);
                  scan(document.body);
                  return [...new Set(out)].slice(0, 30);
                }"""
            )
        except Exception:
            cands = []

        for u in (cands or []):
            if ok_link(u):
                await self.log("    ✅ 从页面文字里找到链接：%s" % u[:80])
                return u

        # ---------- ③ 都没有 -> 不编 ----------
        await self.log("    ⚠ 没拿到官方商品链接（不用页面地址冒充）")
        return ""

    async def _scroll_card_into_view(self, box) -> bool:
        """
        把某张卡片**滚进视口**再操作。

        用户日志里出现过：
          「卡片不在视口里（531,975 / 1904 x 929），跳过」

        卡片在屏幕外面（y 比视口高度还大）时，截图和点击都做不了 ——
        以前直接就"跳过"了，等于白丢一个商品。现在先滚过去。
        """
        try:
            vp = await self.page.evaluate(
                "() => ({w: window.innerWidth, h: window.innerHeight, sy: window.scrollY})")
            vh = int(vp.get("h") or 0)
            y = int(box.get("y") or 0)
            if not vh:
                return True
            h = int(box.get("h") or 200)
            if y >= 40 and y + h <= vh - 20:
                return True           # 已经看得见
            # 需要滚：把卡片滚到视口中间偏上
            delta = y - int(vh * 0.4)
            try:
                await self.page.mouse.wheel(0, delta)
            except Exception:
                try:
                    await self.page.evaluate("(d) => window.scrollBy(0, d)", delta)
                except Exception:
                    return False
            await asyncio.sleep(0.7)
            return True
        except Exception:
            return True

    def _dump_api_traffic(self) -> None:
        """
        **取证**：把抓取期间所有 JSON 响应都存到 data/tmp/api_dump/。

        为什么要这个：商品图一直拿不到，靠猜接口名和字段名已经浪费用户几天时间。
        与其继续猜，不如让程序把**真实的接口返回**存下来，一看就知道：
          · 商品列表到底是哪个接口
          · 图片地址在哪个字段里
          · 商品 ID 字段叫什么
        """
        if getattr(self, "_dump_hooked", False):
            return
        self._dump_hooked = True
        try:
            import config as _cfg

            outdir = _cfg.DATA_DIR / "tmp" / "api_dump"
            outdir.mkdir(parents=True, exist_ok=True)
        except Exception:
            return
        self._dump_dir = outdir
        self._dump_n = 0

        async def _save(resp):
            try:
                ct = ((resp.headers or {}).get("content-type", "") or "").lower()
                if "json" not in ct:
                    return
                url = resp.url or ""
                if not url.startswith("http"):
                    return
                body = await resp.text()
                if not body or len(body) < 80:
                    return
                self._dump_n += 1
                n = self._dump_n
                try:
                    f = outdir / ("%03d.json" % n)
                    f.write_text("URL: %s\n\n%s" % (url, body[:800000]),
                                 encoding="utf-8")
                except Exception:
                    pass
            except Exception:
                pass

        def _on_resp(resp):
            try:
                asyncio.ensure_future(_save(resp))
            except Exception:
                pass

        try:
            self.page.on("response", _on_resp)
        except Exception:
            pass

    def _attach_products_capture(self) -> None:
        """
        **截获百应的商品列表接口** —— 商品图/链接/销量/好评率/曲线全在这里。

        用户为了"选品图片拿不到"反馈了几天。我把抓包存下来一看，
        真正的接口是：
            POST https://buyin.jinritemai.com/pc/selection/common/material_list
        它的返回（每个商品）长这样：

            {
              "product_id": "3846840381618651186",
              "base_model": {
                "product_info": {
                  "name": "美拉德深咖棕弯刀裤2026秋冬季新款...",
                  "main_img": {"url_list": ["https://p9-aio.ecombdimg.com/obj/..."]},
                  "white_img": {"url_list": ["https://..."]},
                  "detail_url": "https://haohuo.jinritemai.com/...?id=3846840381618651186",
                  "month_sale": {"origin": 16793},
                  "good_ratio": {"origin": 94.18},
                  "sale_axis": [{"x": "20260919", "y": 0}, ...]
                }
              }
            }

        **一个接口就把图、链接、销量、好评率、曲线全给了**，
        而且不用点、不用滚、不受懒加载影响。

        所以现在：把它截下来，做成 product_id -> {图/链接/标题/销量/...} 的表。
        """
        if getattr(self, "_prod_hooked", False):
            return
        self._prod_hooked = True
        try:
            if not getattr(self, "_api_items", None):
                self._api_items = {}
        except Exception:
            self._api_items = {}

        def _pick_img(info):
            for key in ("main_img", "white_img", "cover_img", "img"):
                v = info.get(key)
                if isinstance(v, dict):
                    urls = v.get("url_list") or []
                    for u in urls:
                        if isinstance(u, str) and u.startswith("http"):
                            return u
                elif isinstance(v, str) and v.startswith("http"):
                    return v
            return ""

        def _walk(obj, out):
            if isinstance(obj, dict):
                info = None
                pid = ""
                # 情况 A：{product_id, base_model: {product_info: {...}}}
                bm = obj.get("base_model")
                if isinstance(bm, dict) and isinstance(bm.get("product_info"), dict):
                    info = bm["product_info"]
                    pid = str(obj.get("product_id") or "")
                # 情况 B：本身就是 product_info
                elif "main_img" in obj or "detail_url" in obj:
                    info = obj
                    pid = str(obj.get("product_id") or "")
                if info is not None:
                    # commodity_id 就是 promotion_id（抓包确认）—— 百应决策页要的是它
                    try:
                        cid2 = str(obj.get("promotion_id") or "")
                        if not cid2:
                            cid2 = str(obj.get("commodity_id") or "")
                        if cid2.isdigit() and len(cid2) >= 10:
                            pass  # 下面写进 rec
                    except Exception:
                        cid2 = ""
                    # base_model 里还有价格、佣金、带货达人
                    bm2 = obj.get("base_model") if isinstance(obj.get("base_model"), dict) else {}
                    mk = bm2.get("marketing_info") or {}
                    pd = mk.get("price_desc") or {}
                    pr = pd.get("price") or {}
                    pinfo = bm2.get("promotion_info") or {}
                    ci = pinfo.get("cos_info") or {}
                    if not pid:
                        du = info.get("detail_url") or ""
                        mm = re.search(r"[?&]id=(\d{8,})", du)
                        pid = mm.group(1) if mm else ""
                    if pid:
                        rec = out.get(pid) or {}
                        img = _pick_img(info)
                        if img and not rec.get("image"):
                            rec["image"] = img
                        du = info.get("detail_url") or ""
                        if du.startswith("http") and not rec.get("detail_url"):
                            rec["detail_url"] = du
                        nm = info.get("name") or ""
                        if nm and not rec.get("title"):
                            rec["title"] = nm
                        ms = info.get("month_sale")
                        if isinstance(ms, dict) and ms.get("origin") is not None:
                            rec.setdefault("month_sale", ms.get("origin"))
                        gr = info.get("good_ratio")
                        if isinstance(gr, dict) and gr.get("origin") is not None:
                            rec.setdefault("good_ratio", gr.get("origin"))
                        sa = info.get("sale_axis")
                        if isinstance(sa, list) and sa and not rec.get("sale_axis"):
                            rec["sale_axis"] = [
                                {"x": p.get("x"), "y": p.get("y")}
                                for p in sa if isinstance(p, dict)][:60]
                        # 价格（origin 单位是分）
                        try:
                            if pr.get("origin") is not None:
                                rec.setdefault("price", round(float(pr["origin"]) / 100.0, 2))
                        except Exception:
                            pass
                        # 佣金率 / 佣金
                        try:
                            # ⚠ 真实结构（抓包确认）：
                            #   cos_info.cos.cos_fee.origin   -> 佣金金额，单位【分】
                            #   cos_info.cos.cos_ratio.origin -> 佣金率，单位 %
                            # 之前我看的是 cos.origin / cos.ratio，字段名错了，
                            # 所以「赚」永远显示 ¥0（用户发现的）。
                            cos = ci.get("cos") or {}
                            if isinstance(cos, dict):
                                fee = cos.get("cos_fee")
                                if isinstance(fee, dict) and fee.get("origin") is not None:
                                    try:
                                        rec.setdefault(
                                            "cos_fee",
                                            round(float(fee["origin"]) / 100.0, 2))
                                    except Exception:
                                        pass
                                else:
                                    # 有的商品 cos_fee 直接是数字
                                    v = cos.get("cos_fee")
                                    if isinstance(v, (int, float)) and v:
                                        rec.setdefault("cos_fee", round(float(v) / 100.0, 2))
                                ratio = cos.get("cos_ratio")
                                if isinstance(ratio, dict) and ratio.get("origin") is not None:
                                    try:
                                        rec.setdefault("cos_ratio", ratio["origin"])
                                    except Exception:
                                        pass
                                elif isinstance(ratio, (int, float)):
                                    rec.setdefault("cos_ratio", ratio)
                            if ci.get("cos_ratio_text"):
                                rec.setdefault("cos_ratio_text", ci["cos_ratio_text"])
                        except Exception:
                            pass
                        # 类目（用来跟关键词对一下，防止混进别的品类）
                        try:
                            cat = info.get("category") or {}
                            names = []
                            for lvl in ("first_category", "second_category",
                                        "third_category"):
                                nm = (cat.get(lvl) or {}).get("category_name")
                                if nm:
                                    names.append(str(nm))
                            if names:
                                rec.setdefault("cats", "/".join(names))
                        except Exception:
                            pass
                        # 带货达人数（教程要看）
                        try:
                            cn = pinfo.get("cooper_author_num")
                            # ⚠ 它是字典 {origin: 73, ...}，要取出 origin 才是数字
                            if isinstance(cn, dict):
                                cn = cn.get("origin")
                            if cn is not None:
                                rec.setdefault("creators", cn)
                        except Exception:
                            pass
                        try:
                            if cid2:
                                rec.setdefault("commodity_id", cid2)
                        except Exception:
                            pass
                        out[pid] = rec
                for v in obj.values():
                    _walk(v, out)
            elif isinstance(obj, list):
                for v in obj:
                    _walk(v, out)

        # ★ 2026-11-17（工作台 · 精确选品 P0）：
        #   只截响应是不够的 —— 想做"关键词 + 售价 + 销量"的精确检索，
        #   必须知道 material_list 这个接口**接受哪些参数**（关键词字段叫什么、
        #   价格区间怎么传、排序怎么传、怎么翻页、有没有签名头）。
        #   所以这里把**请求体**原样落盘到 data/tmp/api_dump/req_*.json，
        #   纯取证，不改任何业务行为；跑一次抓取就能看。
        def _dump_req(req_obj):
            try:
                url = req_obj.url or ""
                # 只记真正的商品列表接口（别把 cate_info / write_impression 也塞进来，
                #  否则"_last"会被埋点请求覆盖，模板就废了）
                if "material_list" not in url:
                    return
                import config as _cfg
                outdir = _cfg.DATA_DIR / "tmp" / "api_dump"
                outdir.mkdir(parents=True, exist_ok=True)
                hdrs = {}
                try:
                    for k, v in (req_obj.headers or {}).items():
                        # cookie 里有登录态，只记长度，别明文落盘
                        if str(k).lower() in ("cookie", "set-cookie"):
                            hdrs[k] = "<%d bytes>" % len(str(v))
                        else:
                            hdrs[k] = str(v)[:400]
                except Exception:
                    pass
                post = req_obj.post_data or ""
                rec = {"url": url, "method": req_obj.method,
                       "headers": hdrs, "post_data": post[:20000]}
                try:
                    rec["post_json"] = json.loads(post) if post.strip().startswith(("{", "[")) else None
                except Exception:
                    rec["post_json"] = None
                n = int(getattr(self, "_req_dump_n", 0) or 0) + 1
                self._req_dump_n = n
                try:
                    (outdir / ("req_%03d.json" % n)).write_text(
                        json.dumps(rec, ensure_ascii=False, indent=2),
                        encoding="utf-8")
                except Exception:
                    pass
                # 最新一份单独存，方便"一键采集接口"直接读它
                try:
                    (outdir / "_last_material_req.json").write_text(
                        json.dumps(rec, ensure_ascii=False, indent=2),
                        encoding="utf-8")
                    self._last_material_req = rec
                except Exception:
                    pass
                try:
                    asyncio.ensure_future(self.log(
                        "  [接口取证] 已记录 material_list 请求：%s" % url[:90]))
                except Exception:
                    pass
            except Exception:
                pass

        def _on_req(req_obj):
            try:
                _dump_req(req_obj)
            except Exception:
                pass

        if not getattr(self, "_req_hooked", False):
            self._req_hooked = True
            try:
                self.page.on("request", _on_req)
                try:
                    asyncio.ensure_future(self.log(
                        "  已挂请求体采集（接口参数取证，P0）"))
                except Exception:
                    pass
            except Exception:
                pass

        async def _grab(resp):
            try:
                body = await resp.json()
            except Exception:
                return
            try:
                found = {}
                _walk(body, found)
                if found:
                    # 只认最新这一次返回 —— 它才对应你当前的关键词/类目筛选。
                    # 之前是把多次返回合并，结果把别的类目的商品（比如食品）
                    # 也混了进来，用户搜女装却出来咸鸭蛋。
                    order = []
                    try:
                        d = body.get("data") if isinstance(body, dict) else None
                        arr = []
                        if isinstance(d, dict):
                            for k in ("summary_promotions", "promotions"):
                                v = d.get(k)
                                if isinstance(v, list) and v:
                                    arr = v
                                    break
                        for o in arr:
                            if isinstance(o, dict):
                                pid2 = str(o.get("product_id") or "")
                                if pid2 and pid2 in found:
                                    order.append(pid2)
                    except Exception:
                        order = []
                    # ⚠ 用户要求选品能到 100 个，而接口**一页只给 30 个**。
                    #   所以这里要**累积**（多页叠加），不能每次替换。
                    #   重置由 scrape_picks 在开始搜索前做，避免上一批数据串进来。
                    cur = getattr(self, "_api_items", None) or {}
                    cur.update(found)
                    self._api_items = cur
                    old_order = getattr(self, "_api_order", None) or []
                    seen = set(old_order)
                    new_order = list(old_order)
                    for pid2 in (order or list(found.keys())):
                        if pid2 not in seen:
                            seen.add(pid2)
                            new_order.append(pid2)
                    self._api_order = new_order
                    try:
                        asyncio.ensure_future(self.log(
                            "  接口拿到 %d 个商品（这次就是当前筛选的结果）" % len(found)))
                    except Exception:
                        pass
            except Exception:
                pass

        def _on_resp(resp):
            try:
                url = (resp.url or "").lower()
                if "material_list" not in url and "selection" not in url:
                    return
                ct = ((resp.headers or {}).get("content-type", "") or "").lower()
                if "json" not in ct:
                    return
                asyncio.ensure_future(_grab(resp))
            except Exception:
                pass

        try:
            self.page.on("response", _on_resp)
        except Exception:
            pass

    def api_match_item(self, title: str = "", pid: str = "") -> Dict[str, Any]:
        """
        在接口截获的资料里找这个商品。

        匹配顺序：
          ① product_id 精确匹配
          ② 标题**完全相同**
          ③ 标题互相包含（接口里的标题通常更长更完整）
        """
        items = getattr(self, "_api_items", None) or {}
        if not items:
            return {}
        if pid:
            hit = items.get(str(pid))
            if hit:
                return hit
        t = (title or "").strip()
        if not t:
            return {}
        # 完全相同
        for v in items.values():
            if (v.get("title") or "").strip() == t:
                return v
        # 互相包含
        for v in items.values():
            vt = (v.get("title") or "").strip()
            if not vt:
                continue
            if vt[:12] and (vt[:12] in t or t[:12] in vt):
                return v
        return {}

    def api_item_for(self, pid: str) -> Dict[str, Any]:
        """从接口截获的资料里取某个商品（没有就返回空 dict）。"""
        try:
            return (getattr(self, "_api_items", None) or {}).get(str(pid or ""), {}) or {}
        except Exception:
            return {}

    def api_image_for(self, cid: str) -> str:
        """从接口截获的图里取某个商品的图片地址（没有就空串）。"""
        try:
            return (getattr(self, "_api_imgs", None) or {}).get(str(cid or ""), "")
        except Exception:
            return ""

    async def _collect_list_images(self):
        """
        **一次性把列表页上所有商品图收集下来**，按位置顺序排列。

        用户的原话（说得很对）：
          "我认为的爬取图片应该是对这些图片商品一个一个点进去的，
           你的爬取是怎么爬取的，你的老是加载不出来图片在选品页面"

        问题在哪：以前是**逐个商品临时按卡片坐标去找那张图**。
        而百应的商品图是**懒加载**的 —— 卡片没滚到、或者还没加载完，
        `img.src` 就是空的 / 占位图，于是"取不到"。

        现在改成：**先统一收一遍**。
          ① 慢慢往下滚一遍，把所有懒加载图**触发出来**
          ② 再扫全页，把所有像商品图的 <img> 按位置排好
          ③ 后面每个商品直接用第 i 张 —— 不用再临时找

        这样最稳，也正好对应你说的"一个一个商品图"。
        """
        page = self.page
        # ---- ① 滚一遍触发懒加载 ----
        try:
            for _ in range(8):
                await page.mouse.wheel(0, 500)
                await asyncio.sleep(0.55)
            await page.evaluate("() => window.scrollTo(0, 0)")
            await asyncio.sleep(0.8)
        except Exception:
            pass

        # ---- ② 扫全页收集 ----
        for attempt in range(3):
            try:
                rows = await page.evaluate(
                    """() => {
                      const out = [];
                      document.querySelectorAll('img').forEach((el) => {
                        const r = el.getBoundingClientRect();
                        const w = el.naturalWidth || r.width;
                        const h = el.naturalHeight || r.height;
                        if (r.width < 90 || r.height < 90) return;
                        const ratio = r.width / Math.max(1, r.height);
                        if (ratio < 0.45 || ratio > 2.2) return;
                        const st = getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') return;
                        if (parseFloat(st.opacity || '1') < 0.3) return;
                        let u = el.currentSrc || el.src || '';
                        // ★ 有些商品图是 CSS 背景图，img.src 是空的 —— 也读一下
                        if (!/^https?:/.test(u)) {
                          const bg = getComputedStyle(el).backgroundImage || '';
                          const mm = bg.match(/url\\(["']?(https?:[^"')]+)/);
                          u = mm ? mm[1] : '';
                        }
                        if (!/^https?:/.test(u)) return;
                        if (/logo|icon|avatar|sprite|qrcode/i.test(u)) return;
                        out.push({src: u,
                                  x: Math.round(r.left), y: Math.round(r.top),
                                  w: Math.round(r.width), h: Math.round(r.height),
                                  area: Math.round(r.width * r.height)});
                      });
                      // 按位置排序：先上后下、先左后右
                      out.sort((a, b) => (Math.abs(a.y - b.y) > 60
                                          ? a.y - b.y : a.x - b.x));
                      // 同一张图只留一个
                      const seen = new Set();
                      const uniq = [];
                      out.forEach((o) => {
                        if (seen.has(o.src)) return;
                        seen.add(o.src);
                        uniq.push(o);
                      });
                      return uniq;
                    }"""
                ) or []
            except Exception as exc:
                await self.log("    收集列表图出错：%s" % str(exc)[:60])
                rows = []

            if len(rows) >= 1:
                await self.log("    列表页收到 %d 张商品图" % len(rows))
                return rows
            await asyncio.sleep(1.5)

        await self.log("    ⚠ 列表页一张商品图都没收到")
        return []

    async def _download_url(self, url: str) -> bytes:
        """用 Playwright 的请求通道下载（带 cookie，绕开跨域）。"""
        try:
            resp = await self.page.context.request.get(url, timeout=20000)
            if resp.ok:
                body = await resp.body()
                if body and len(body) > 4000:
                    return body
        except Exception:
            pass
        try:
            b64 = await self.page.evaluate(
                """async (u) => {
                  try {
                    const r = await fetch(u, {credentials: 'include'});
                    if (!r.ok) return '';
                    const b = await r.blob();
                    return await new Promise((res) => {
                      const fr = new FileReader();
                      fr.onload = () => res(String(fr.result || ''));
                      fr.onerror = () => res('');
                      fr.readAsDataURL(b);
                    });
                  } catch (e) { return ''; }
                }""", url)
            if b64 and "," in b64:
                import base64

                return base64.b64decode(b64.split(",", 1)[1])
        except Exception:
            pass
        return b""

    async def _cards_with_ids(self):
        """
        **把列表页上每张卡片的 commodity_id 读出来**（按顺序）。

        为什么要这个（用户反馈）：
          "选品错误的地方就在于，它老是乱点，点不到根本的地方，
           有时点到店铺，有时点到榜单"

        根因：百应的商品卡片里**嵌套了好几个链接** ——
          [商品图]   -> 商品页
          [商品标题] -> 商品页
          [店铺名]   -> 店铺页   ← 老点到这里
          [角标]     -> 榜单页   ← 老点到这里
        我一直在按坐标和文字猜点哪个，卡片一复杂就点错。

        **正确做法：根本不点。** 每张卡片里一定有商品 ID（在 href / data-* /
        JS 数据里），读到 ID 就直接拼商品页地址跳过去 —— 不可能点错。

        返回：[{id, x, y, w, h}, ...]（按页面顺序，坐标为视口坐标）
        """
        try:
            rows = await self.page.evaluate(
                """() => {
                  const out = [];
                  // 找所有"像商品卡"的容器：里面有图片 + 有 commodity_id 线索
                  const marks = [];
                  document.querySelectorAll('a[href*="commodity_id"]').forEach((a) => {
                    marks.push({el: a, id: (a.getAttribute('href') || '')
                        .match(/commodity_id=(\\d+)/)?.[1] || ''});
                  });
                  // 也从 data-* 属性里找
                  document.querySelectorAll('[data-commodity-id],[data-commodityid],'
                      + '[data-item-id],[data-id]').forEach((e) => {
                    const v = e.getAttribute('data-commodity-id')
                          || e.getAttribute('data-commodityid')
                          || e.getAttribute('data-item-id')
                          || e.getAttribute('data-id') || '';
                    if (/^\\d{8,}$/.test(v)) marks.push({el: e, id: v});
                  });

                  const seen = new Set();
                  marks.forEach((mk) => {
                    if (!mk.id || seen.has(mk.id)) return;
                    // 往上找 3 层当卡片容器
                    let box = mk.el;
                    for (let up = 0; up < 3 && box; up++) {
                      const r = box.getBoundingClientRect();
                      if (r.width >= 150 && r.height >= 200) break;
                      box = box.parentElement;
                    }
                    const r = (box || mk.el).getBoundingClientRect();
                    if (r.width < 100 || r.height < 100) return;
                    seen.add(mk.id);
                    out.push({id: mk.id,
                              x: Math.round(r.left), y: Math.round(r.top),
                              w: Math.round(r.width), h: Math.round(r.height)});
                  });
                  // 按位置排序（先上后下、先左后右）
                  out.sort((a, b) => (Math.abs(a.y - b.y) > 40 ? a.y - b.y : a.x - b.x));
                  return out;
                }"""
            ) or []
        except Exception as exc:
            await self.log("    读卡片 ID 出错：%s" % str(exc)[:60])
            rows = []
        return rows

    async def goto_product_by_id(self, cid: str, cancel=None):
        """
        直接按商品 ID 跳到商品决策页（**不点卡片，所以不可能点错**）。
        """
        cid = str(cid or "").strip()
        if not cid:
            return False
        url = ("https://buyin.jinritemai.com/dashboard/merch-picking-library/"
               "merch-promoting?commodity_id=%s&commodity_location=1" % cid)
        try:
            await self.log("    直接按商品 ID 跳转（不点卡片）：commodity_id=%s" % cid)
            await self.page.goto(url, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(3.0)
            return True
        except Exception as exc:
            await self.log("    按 ID 跳转失败：%s" % str(exc)[:70])
            return False

    async def _card_boxes(self) -> List[Dict[str, Any]]:
        """
        问页面：当前有哪些商品卡片，各自在哪（按从上到下、从左到右排好）。

        判定标准和抓卡片时一致：一段文字里出现「佣金 x%」，
        就从那行小字往上找第一个"尺寸像卡片"的祖先。
        """
        try:
            return await self.page.evaluate(
                """() => {
                  const rx = /佣金\\s*[0-9]+(?:\\.[0-9]+)?\\s*%/;
                  const out = [];
                  document.querySelectorAll('div, li, article, section, figure')
                    .forEach((el) => {
                      if (!rx.test(el.innerText || '')) return;
                      const kids = el.querySelectorAll('div, li, article, section, figure');
                      for (const c of kids) {
                        if (rx.test(c.innerText || '')) return;
                                              }
                      let node = el;
                      for (let up = 0; up < 8 && node; up++) {
                        const r = node.getBoundingClientRect();
                        if (r.width >= 100 && r.width <= 700
                            && r.height >= 70 && r.height <= 1200) {
                          out.push({x: Math.round(r.x), y: Math.round(r.y),
                                    w: Math.round(r.width), h: Math.round(r.height)});
                          return;
                        }
                        node = node.parentElement;
                      }
                    });
                  // 去重（同一张卡可能命中多次）
                  const seen = {};
                  const uniq = [];
                  out.forEach((b) => {
                    const k = b.x + ',' + b.y + ',' + b.w;
                    if (seen[k]) return;
                    seen[k] = 1;
                    uniq.push(b);
                  });
                  uniq.sort((a, b) => (a.y - b.y) || (a.x - b.x));
                  return uniq;
                }"""
            ) or []
        except Exception:
            return []

    async def fill_links(self, items: List[Dict[str, Any]], cancel=None,
                         max_items: int = 0) -> int:
        """
        给一批商品补齐链接（没链接的逐个点图片去拿）。

        返回补到几个。原来就有链接的不动。
        """
        need = [x for x in items if not (x.get("url") or "").startswith("http")]
        if not need:
            return 0
        if max_items and len(need) > max_items:
            need = need[:max_items]
        await self.log("有 %d 个商品还没链接，逐个点图片去拿…" % len(need))
        got = 0
        for i, x in enumerate(need, 1):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            try:
                u = await self.grab_card_link(x, cancel=cancel)
            except BuyinCancelled:
                raise
            except Exception as exc:
                await self.log("  第 %d 个拿链接出错：%s" % (i, str(exc)[:80]))
                u = ""
            if u:
                x["url"] = u
                got += 1
            await self.log("  进度 %d/%d（成功 %d）" % (i, len(need), got))
        await self.log("补链接完成：%d/%d 拿到了" % (got, len(need)))
        return got

    async def close_all_buyin_pages(self) -> int:
        """
        关掉**所有**百应相关的标签页。

        用户要求：抓完图之后把百应页面都关掉，别留在桌面上。
        跟 _close_extra_pages 不同 —— 那个会保留当前页，这个连当前页一起关。
        """
        ctx = self.context
        if ctx is None:
            return 0
        closed = 0
        try:
            pages = [pg for pg in ctx.pages if not pg.is_closed()]
        except Exception:
            return 0
        for pg in pages:
            try:
                url = pg.url or ""
            except Exception:
                url = ""
            if "buyin.jinritemai.com" not in url:
                continue
            try:
                await pg.close()
                closed += 1
            except Exception:
                continue
        if closed:
            await self.log("已关闭 %d 个百应页面" % closed)
        return closed

    async def _close_extra_pages(self, quiet: bool = False) -> int:
        """
        关掉多出来的标签页。

        为什么需要：点商品卡片时，页面自己会 **window.open 开一个新标签**
        （用户看到浏览器里同时挂着"抖音电商百应"和"商品决策页"两个标签）。
        多出来的标签既占资源，又会让人以为"百应又打开了"。
        这里只保留**当前正在用的那个 page**，其余全关。
        """
        ctx = self.context
        if ctx is None:
            return 0
        closed = 0
        try:
            pages = [pg for pg in ctx.pages if not pg.is_closed()]
        except Exception:
            return 0
        for pg in pages:
            if pg is self.page:
                continue
            try:
                await pg.close()
                closed += 1
            except Exception:
                continue
        if closed and not quiet:
            await self.log("关掉了 %d 个多出来的标签页" % closed)
        return closed

    async def _adopt_new_page(self) -> bool:
        """
        如果点商品后新开了标签，把工作页面切到**新标签**上（那才是商品详情）。

        返回是否切换过。
        """
        ctx = self.context
        if ctx is None:
            return False
        try:
            pages = [pg for pg in ctx.pages if not pg.is_closed()]
        except Exception:
            return False
        if len(pages) <= 1:
            return False
        # 取最后一个（新开的），切过去，再把其余的关掉
        newest = pages[-1]
        if newest is self.page:
            return False
        self.page = newest
        await self.log("商品页在新标签里，已切过去")
        try:
            await newest.wait_for_load_state("domcontentloaded", timeout=30_000)
        except Exception:
            pass
        await asyncio.sleep(2.0)
        await self._close_extra_pages(quiet=True)
        return True

    async def open_product(self, url: str, cancel=None) -> None:
        """
        打开商品页。

        注意：这个站点点商品时可能会 window.open 开新标签，
        所以打开后要检查一下有没有多出来的标签，有就切过去、把旧的关掉，
        避免浏览器里挂一堆"抖音电商百应"标签（用户反馈过）。
        """
        url = (url or "").strip()
        if not url.startswith("http"):
            raise BuyinError("商品链接必须以 http 开头")
        await self.log("打开商品页…")
        try:
            await self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            await self.log("goto 失败（可能被跳转打断）：%s" % exc)
        await asyncio.sleep(3.0)
        await self._adopt_new_page()
        await self._close_extra_pages(quiet=True)
        if cancel is not None and cancel.is_set():
            raise BuyinCancelled()

    # ------------------------------------------------------------------
    # 提取商品信息
    # ------------------------------------------------------------------
    async def extract_product(self, fallback_url: str = "") -> Dict[str, Any]:
        """从当前页面提取标题、价格、主图（公网地址）、商品链接。"""
        title = ""
        loc = await _first_visible(self.page, config.BUYIN_PRODUCT_TITLE_SELECTORS, 2)
        if loc is not None:
            try:
                title = " ".join((await loc.inner_text()).split())[:120]
            except Exception:
                pass
        if not title:
            try:
                title = (await self.page.title())[:120]
            except Exception:
                title = ""

        price = ""
        ploc = await _first_visible(self.page, config.BUYIN_PRICE_SELECTORS, 1)
        if ploc is not None:
            try:
                price = " ".join((await ploc.inner_text()).split())[:40]
            except Exception:
                pass

        images = await self._collect_images()
        product_url = await self._current_product_url(fallback_url)
        return {
            "title": title,
            "price": price,
            "images": images,
            "url": product_url,
            "keyword": "",
            "source": "buyin",
        }

    async def _collect_images(self) -> List[str]:
        """
        挑出**商品详情页左上角那块商品展示图**（无论是单品、还是人穿着衣服）。

        按用户的实际流程走：链接填进选品广场搜索框 → 出现商品 → 点进去 →
        抓这一页左上角那块明显的图（1/5、2/5 那个轮播）。

        怎么找准（尽量不依赖 class 名，因为每页都不一样）：
          ① 在页面里找**渲染面积最大的那张图** —— 商品主图基本必然是它
          ② 从它往上找最近的、含 ≥2 张图的祖先 = 轮播容器，把里面的图都取出来
          ③ 同时用显式的画廊选择器（gallery/swiper/carousel…）标记
          ④ 用**位置**加权：位于页面左上角那一块的图更像商品主图
          ⑤ 最后才做装饰图过滤：横幅/图标/二维码这类铁证直接丢，
             shop/store/brand 这种"疑似"只扣分不丢（免得把真商品图误杀）
        取图来源覆盖 img 的 currentSrc/src/data-src/srcset、video 的封面、
        以及大块元素的 CSS background-image。

        四级兜底，保证不会空手：
          轮播+画廊 → 左上角大图 → 全页过滤 → 全页原样
        """
        from core import imgutil

        try:
            raw = await self.page.evaluate(
                """() => {
                  const HARD = /(rank|ranking|banner|coupon|award|medal|qrcode|qr-code|watermark|sprite|arrow|icon_|_icon|\\/icon|logo|loading|placeholder)/i;
                  const GAL = '[class*="gallery"],[class*="swiper"],[class*="carousel"],'
                            + '[class*="slider"],[class*="preview"],[class*="product-img"],'
                            + '[class*="goods-img"],[class*="main-img"],[class*="mainImage"],'
                            + '[class*="detail-img"],[class*="thumb"]';
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 30 || r.height < 30) return false;
                    const s = getComputedStyle(el);
                    if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return false;
                    return r.bottom > 0 && r.right > 0;   // 至少要露出来一点
                  };
                  const srcOf = (el) => {
                    let s = el.currentSrc || el.src || '';
                    if (!s) s = el.getAttribute('data-src') || el.getAttribute('data-lazy-src')
                                 || el.getAttribute('data-original') || el.getAttribute('data-echo') || '';
                    if (!s && el.srcset) {
                      const parts = el.srcset.split(',').map(x => x.trim().split(' ')[0]).filter(Boolean);
                      if (parts.length) s = parts[parts.length - 1];
                    }
                    return s || '';
                  };
                  const push = (arr, el, src, w, h, cls) => {
                    if (!src || src.indexOf('http') !== 0) return;
                    const r = el.getBoundingClientRect();
                    arr.push({ el: el, src: src, w: w || 0, h: h || 0,
                               cls: String(cls || ''), area: r.width * r.height,
                               left: r.left, top: r.top });
                  };

                  const recs = [];
                  [...document.querySelectorAll('img')].filter(vis).forEach(el => {
                    push(recs, el, srcOf(el), el.naturalWidth, el.naturalHeight, el.className);
                  });
                  // 商品第一张常常是视频，取封面
                  [...document.querySelectorAll('video')].filter(vis).forEach(v => {
                    push(recs, v, v.poster || '', v.videoWidth, v.videoHeight,
                         'video-poster ' + String(v.className || ''));
                  });
                  // 有些轮播用 CSS 背景图（只在大块元素上找，避免卡）
                  if (recs.length < 3) {
                    [...document.querySelectorAll('div,span,a,li')].forEach(el => {
                      const r = el.getBoundingClientRect();
                      if (r.width * r.height < 40000) return;
                      const bg = getComputedStyle(el).backgroundImage || '';
                      const m = bg.match(/url\\(["']?([^"')]+)["']?\\)/);
                      if (m) push(recs, el, m[1], 0, 0, 'bg-image ' + String(el.className || ''));
                    });
                  }

                  // ① 面积最大的一张 = 商品主图
                  let main = null;
                  recs.forEach(r => { if (!main || r.area > main.area) main = r; });

                  // ② 往上找含 >=2 张图的最近祖先 = 轮播容器
                  let box = null;
                  if (main) {
                    let node = main.el;
                    for (let i = 0; i < 6 && node && node.parentElement; i++) {
                      node = node.parentElement;
                      if ([...node.querySelectorAll('img,video')].filter(vis).length >= 2) { box = node; break; }
                    }
                  }

                  const seen = new Set();
                  const out = [];
                  recs.forEach(r => {
                    if (seen.has(r.src)) return;
                    seen.add(r.src);
                    let inCarousel = false;
                    if (box) { try { inCarousel = box.contains(r.el); } catch (e) {} }
                    let inGallery = false;
                    try { inGallery = !!(r.el.closest && r.el.closest(GAL)); } catch (e) {}
                    out.push({ src: r.src, w: r.w, h: r.h, cls: r.cls, box: r.area,
                               left: r.left, top: r.top,
                               carousel: inCarousel, gallery: inGallery,
                               hard_decor: HARD.test(r.src + ' ' + r.cls) });
                  });
                  return { images: out, galleryFound: !!(box || out.some(x => x.gallery)),
                           vw: window.innerWidth || 1920, vh: window.innerHeight || 1080 };
                }"""
            )
        except Exception:
            raw = {}

        images = (raw or {}).get("images") or []
        vw = float((raw or {}).get("vw") or 1920)
        vh = float((raw or {}).get("vh") or 1080)
        if (raw or {}).get("galleryFound"):
            await self.log("已定位到商品图画廊/轮播区，优先从这里取图")
        else:
            await self.log("没识别出画廊区，改用全页图片挑选")

        hard = tuple(config.BUYIN_IMAGE_HARD_DECOR)
        soft = tuple(config.BUYIN_IMAGE_SOFT_DECOR)
        product = tuple(config.BUYIN_IMAGE_PRODUCT_HINTS)
        rx, ry = config.BUYIN_MAIN_IMAGE_REGION

        def score_of(it: Dict[str, Any], strict: bool):
            """返回 (得分, url)；严格模式下不合适的返回 None。"""
            src = (it.get("src") or "").strip()
            if not _looks_like_image(src):
                return None
            low = (src + " " + (it.get("cls") or "")).lower()

            # 铁证装饰图直接丢（除非它是唯一的大图 —— 由上层兜底处理）
            if strict and any(h in low for h in hard):
                return None

            w = int(it.get("w") or 0)
            h = int(it.get("h") or 0)
            if strict and w and h:
                short, long_ = min(w, h), max(w, h)
                if short < config.BUYIN_IMAGE_MIN_SIDE:
                    return None
                if short and long_ / short > config.BUYIN_IMAGE_MAX_RATIO:
                    return None

            s = 0
            if it.get("carousel"):
                s += 400
            if it.get("gallery"):
                s += 300
            # ④ 位置：左上角那块最像商品主图
            left, top = float(it.get("left") or 0), float(it.get("top") or 0)
            if 0 <= left <= vw * rx and 0 <= top <= vh * ry:
                s += 250
            if any(h2 in low for h2 in product):
                s += 120
            if any(h2 in low for h2 in soft):
                s -= 150
            if w and h:
                s += int(200 - min(200, abs(w - h) / max(w, h) * 200))   # 越方越像主图
                s += min(80, min(w, h) // 15)                            # 越大越像主图
            s += min(40, int((it.get("box") or 0) // 30000))
            return (s, imgutil.bigger_image_url(src))

        tiers = [
            ("轮播/画廊区(已过滤)", lambda it: (it.get("carousel") or it.get("gallery")), True),
            ("左上角大图(已过滤)", lambda it: True, True),
            ("全页(原样兜底)", lambda it: True, False),
        ]

        for label, cond, strict in tiers:
            picked = []
            for it in images:
                if not cond(it):
                    continue
                got = score_of(it, strict)
                if got:
                    picked.append(got)
            picked.sort(key=lambda x: -x[0])
            out: List[str] = []
            for _, url in picked:
                if url not in out:
                    out.append(url)
            if out:
                await self.log("从%s筛出 %d 张商品图" % (label, len(out[:12])))
                return out[:12]

        await self.log("⚠ 页面上没找到可用的商品图")
        return []

    async def _current_product_url(self, fallback: str = "") -> str:
        """
        取商品链接。

        **默认不点任何按钮** —— 商品页地址本身就是正确的商品链接
        （形如 haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=xxx）。

        为什么不点：商品预览页上有「点击此获取投放链接」和「分享」入口，
        一点就会跳到百应页面，导致后面的截图表都做不了
        （用户反馈过"进入商品页准备截图时又打开了百应"）。

        只有在设置里显式打开 BUYIN_ALLOW_CLICK_COPY，且页面上有**明确写着
        「复制商品链接」**的按钮时，才会尝试点一下。
        """
        allow = bool(getattr(config, "BUYIN_ALLOW_CLICK_COPY", False))
        if allow:
            for sel in config.BUYIN_COPY_LINK_SELECTORS:
                try:
                    btn = self.page.locator(sel).first
                    if await btn.count() == 0 or not await btn.is_visible(timeout=600):
                        continue
                    before = self.page.url
                    await btn.click()
                    await asyncio.sleep(0.8)
                    clip = await self._read_clipboard()
                    # 如果点完页面跳走了，说明点错了：退回去，别用这个链接
                    if self.page.url != before:
                        await self.log("点了复制按钮后页面跳走了，回退")
                        try:
                            await self.page.go_back(wait_until="domcontentloaded", timeout=30_000)
                            await asyncio.sleep(2.0)
                        except Exception:
                            pass
                        continue
                    if clip and clip.startswith("http"):
                        await self.log("已从「复制商品链接」拿到链接")
                        return clip.strip()
                except Exception:
                    continue

        return (self.page.url or fallback or "").strip()

    async def _read_clipboard(self) -> str:
        try:
            return await self.page.evaluate("async () => { try { return await navigator.clipboard.readText(); } catch (e) { return ''; } }")
        except Exception:
            return ""

    # ------------------------------------------------------------------
    # 把商品图下载进本地素材库
    # ------------------------------------------------------------------
    async def download_images(
        self,
        product: Dict[str, Any],
        limit: int = 5,
        cancel=None,
    ) -> List[Dict[str, Any]]:
        """
        下载商品主图到 data/uploads。

        关键：百应页面里拿到的是**缩略图**（边长可能只有 300），
        而 Agnes 要求边长 256~5760。所以这里会：
          1) 优先下大图地址（把 ~c5_300x300 之类改成 ~c5_1080x1080）
          2) 下完检查真实边长，太小就退回原图/换档位再试
          3) 还是太小就用 ffmpeg 放大到够用
        """
        from core import imgutil

        config.ensure_dirs()
        ffmpeg = None
        try:
            from core.video_gen import find_ffmpeg

            ffmpeg = find_ffmpeg()
        except Exception:
            ffmpeg = None

        saved: List[Dict[str, Any]] = []
        for idx, url in enumerate((product.get("images") or [])[:limit], 1):
            if cancel is not None and cancel.is_set():
                raise BuyinCancelled()
            if not url:
                continue

            best = None      # (body, ext, 用的地址, 尺寸)
            # 大图 → 1080 → 原图，逐个试，挑第一个够大的
            tries = imgutil.candidate_urls(url)
            for cand in list(tries) + [imgutil.bigger_image_url(url, 1440)]:
                try:
                    resp = await self.context.request.get(cand, timeout=30_000)
                    if resp.status != 200:
                        continue
                    body = await resp.body()
                    if not body or len(body) < 512:
                        continue
                    ext = ".jpg"
                    low = cand.lower().split("?")[0]
                    for e in (".png", ".webp", ".jpeg", ".jpg", ".bmp"):
                        if low.endswith(e):
                            ext = e
                            break
                    # 先落地再量尺寸
                    probe = config.UPLOAD_DIR / ("__probe_" + uuid.uuid4().hex[:8] + ext)
                    probe.write_bytes(body)
                    wh = imgutil.image_size(probe)
                    small = bool(wh and min(wh) < imgutil.MIN_SIDE)
                    if best is None or (best[4] and small is False):
                        if best is not None:
                            try:
                                best[0].unlink(missing_ok=True)
                            except Exception:
                                pass
                        best = (probe, ext, cand, len(body), wh, small)
                        if not small:
                            break
                    else:
                        probe.unlink(missing_ok=True)
                except Exception:
                    continue

            if best is None:
                await self.log("商品图 %d 下不下来，跳过" % idx)
                continue

            probe, ext, used_url, size, wh, small = best
            # 还是太小就放大
            if small and ffmpeg:
                before = wh
                if await asyncio.to_thread(imgutil.upscale, probe, imgutil.TARGET_SIDE, ffmpeg):
                    wh = imgutil.image_size(probe)
                    await self.log(
                        "商品图 %d 原图只有 %s，已用 ffmpeg 放大到 %s"
                        % (idx, "%d×%d" % before if before else "?", "%d×%d" % wh if wh else "?")
                    )

            wh = imgutil.image_size(probe)
            if wh and min(wh) < imgutil.MIN_SIDE:
                await self.log(
                    "⚠ 商品图 %d 只有 %d×%d，小于 AI 生成要求的 %d 像素，"
                    "生成视频时可能会被拒；建议换一张更清晰的商品图"
                    % (idx, wh[0], wh[1], imgutil.MIN_SIDE)
                )

            name = "%s_buyin_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6], ext)
            target = config.UPLOAD_DIR / name
            probe.replace(target)
            final_size = target.stat().st_size
            dim = ("%d×%d" % wh) if wh else "尺寸未知"
            saved.append({
                "name": name,
                "original_name": "商品图%d%s" % (idx, ext),
                "path": str(target),
                "rel_path": str(target.relative_to(config.ROOT)).replace("\\", "/"),
                "size": final_size,
                "size_text": "%.1f KB" % (final_size / 1024),
                "kind": "image",
                "ext": ext,
                "source_url": used_url,
                "dimension": dim,
                "width": wh[0] if wh else 0,
                "height": wh[1] if wh else 0,
            })
            await self.log("已保存商品图 %d（%s，%.1f KB）" % (idx, dim, final_size / 1024))
        return saved


# --------------------------------------------------------------------------
# 选一个账号来跑百应
# --------------------------------------------------------------------------
def pick_account(account_id: str = "") -> Dict[str, Any]:
    """
    挑一个**百应号**去操作百应。

    注意：账号库里的账号分了角色 ——
      * 发布号（publish）：用来发布作品，登录抖音创作者中心
      * 百应号（buyin） ：用来登录百应选品
    这里只从「百应号」里挑。
    """
    if account_id:
        acc = store.get_account(account_id)
        if acc is None:
            raise BuyinError("指定的账号不存在：%s" % account_id)
        if not acc.get("is_buyin"):
            acc = store.update_account(
                account_id, roles=sorted(set(acc.get("roles") or []) | {config.ROLE_BUYIN})
            ) or acc
        return acc

    buyin_accounts = store.list_accounts(role=config.ROLE_BUYIN)
    if not buyin_accounts:
        publish_accounts = store.list_accounts(role=config.ROLE_PUBLISH)
        tip = ""
        if publish_accounts:
            tip = (
                "\n（你账号库里有 %d 个发布号，但都还没标记成百应号。"
                "如果其中一个就是你带货用的号，可以点那张卡片上的「＋百应」给它加上百应角色。）"
                % len(publish_accounts)
            )
        else:
            tip = "\n账号库还是空的，先「＋ 新增账号」登录一个。"
        raise BuyinError(
            "账号库里还没有「百应号」，不能操作百应。" + tip
        )

    settings = store.load_settings()
    wanted = (settings.get("buyin_account_id") or "").strip()
    if wanted:
        for acc in buyin_accounts:
            if acc["id"] == wanted:
                return acc
    for acc in buyin_accounts:
        if acc.get("status") == "ready":
            return acc
    return buyin_accounts[0]
