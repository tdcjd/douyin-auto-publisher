# -*- coding: utf-8 -*-
"""
抖音创作者中心自动化。

流程（发布一个作品）：
  1. 打开 https://creator.douyin.com/creator-micro/content/upload
  2. 检查登录态（未登录直接报错，提示重新登录该账号）
  3. 把视频塞进 <input type=file>
  4. 等抖音上传 + 解析完成，出现"作品描述"编辑器
  5. 填作品描述 / 作品标题
  6. 逐个输入话题标签 #xxx 并选择下拉建议
  7. 点击「发布」
  8. 等待跳转到作品管理页 / 出现"发布成功"

注意：抖音前端会改版，选择器都在 config.py 里，改版后改那里即可。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

import config
from core.errors import CartLimitExceeded, LoginExpired, CartRejected


class _PointClick:
    """一个假的"可点击元素"：按坐标点下去。用来统一 .click() 调用。"""

    def __init__(self, page, x, y):
        self._page = page
        self._x = x
        self._y = y

    async def click(self):
        await self._page.mouse.click(self._x, self._y)


class DouyinError(Exception):
    """业务错误（可以直接展示给用户）。"""


class Stopped(Exception):
    """用户点了「停止运行」。"""


# --------------------------------------------------------------------------
# 通用小工具
# --------------------------------------------------------------------------
async def _first_visible(page, selectors: Sequence[str], timeout: float = 0.8):
    """按顺序找第一个可见元素，找不到返回 None。"""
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


async def _wait_first(
    page,
    selectors: Sequence[str],
    timeout: float = 30.0,
    interval: float = 0.6,
    cancel=None,
):
    """轮询等待，直到某个选择器可见（或超时 / 被停止）。"""
    deadline = time.monotonic() + timeout
    while True:
        if cancel is not None and cancel.is_set():
            raise Stopped()
        loc = await _first_visible(page, selectors)
        if loc is not None:
            return loc
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(interval)


async def _has_any(page, selectors: Sequence[str], timeout: float = 0.6) -> bool:
    return (await _first_visible(page, selectors, timeout)) is not None


def _deep_find_key(data: Any, keys: Sequence[str]) -> str:
    """在任意层级的 JSON 里递归找第一个匹配 key 的字符串值。"""
    keyset = {k.lower() for k in keys}
    stack = [data]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            for k, v in cur.items():
                if isinstance(v, str) and v.strip() and k.lower() in keyset:
                    return v.strip()
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return ""


# --------------------------------------------------------------------------
# 客户端
# --------------------------------------------------------------------------
class DouyinClient:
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
    # 登录态 / 昵称
    # ------------------------------------------------------------------
    async def goto(self, url: str, wait: float = 2.5) -> None:
        await self.page.goto(url, wait_until="domcontentloaded", timeout=config.PAGE_TIMEOUT_MS)
        await asyncio.sleep(wait)

    async def is_login_page(self) -> bool:
        url = (self.page.url or "").lower()
        if any(h in url for h in config.LOGIN_URL_HINTS):
            return True
        # 直接停在 creator.douyin.com 首页 = 登录页
        if url.rstrip("/") in ("https://creator.douyin.com", "http://creator.douyin.com"):
            return True
        return await _has_any(self.page, config.LOGIN_PAGE_MARKERS)

    async def probe_nickname(self) -> str:
        """先试接口，再试 DOM。"""
        # 1) 接口
        for api in config.NICKNAME_APIS:
            try:
                resp = await self.context.request.get(api, timeout=15000)
                if resp.status != 200:
                    continue
                data = await resp.json()
                name = _deep_find_key(data, config.NICKNAME_JSON_KEYS)
                if name and 0 < len(name) <= 40:
                    return name
            except Exception:
                continue

        # 2) DOM
        for sel in config.NICKNAME_SELECTORS:
            try:
                loc = self.page.locator(sel).first
                if await loc.count() == 0:
                    continue
                if not await loc.is_visible(timeout=800):
                    continue
                text = (await loc.inner_text()).strip().replace("\n", " ")
                text = " ".join(text.split())
                if 0 < len(text) <= 32 and text not in ("抖音", "创作者中心", "首页"):
                    return text
            except Exception:
                continue
        return ""

    async def status(self, settle: float = 25.0, cancel=None) -> Dict[str, Any]:
        """
        打开创作者中心首页，判断登录态并抓昵称/头像。

        注意：抖音创作者中心是 SPA，实测要 **十几秒** 才渲染完，
        加载过程中页面上会短暂出现登录弹窗的标记。所以这里：
          * 只认"正面证据" —— 只要能拿到昵称/头像，就一定是登录状态；
          * 不因为早期看到登录标记就下结论，而是等到页面稳定或超时；
          * 纯登录页（只有登录标志、没有创作者中心菜单）会提前结束，不用干等。
        """
        started = time.monotonic()
        # ★ 2026-11-04：已经在创作者中心（不在登录页）就别重复加载，省十几秒
        _fast = False
        try:
            _u = str(self.page.url or "")
            if ("creator.douyin.com" in _u
                    and not any(h in _u for h in ("login", "passport", "sso", "signin"))):
                _fast = True
                await self.log("页面已在创作者中心，直接检查登录态（不做重复加载）")
        except Exception:
            _fast = False
        if not _fast:
            await self.goto(config.CREATOR_HOME, wait=1.2)
        deadline = started + settle
        saw_logged = False

        while True:
            if cancel is not None and cancel.is_set():
                raise Stopped()

            nickname = await self.probe_nickname()
            if nickname:
                return {
                    "logged_in": True,
                    "login_page": False,
                    "nickname": nickname,
                    "avatar_url": await self.probe_avatar(),
                    "url": self.page.url,
                }

            login_markers = await _has_any(self.page, config.LOGIN_PAGE_MARKERS, 0.5)
            logged_markers = await _has_any(self.page, config.LOGGED_IN_MARKERS, 0.5)
            if logged_markers and not login_markers:
                saw_logged = True
                # 已经在创作者中心里了，只是昵称接口还没返回，再给几秒
                if time.monotonic() - started > 8:
                    return {
                        "logged_in": True,
                        "login_page": False,
                        "nickname": "",
                        "avatar_url": await self.probe_avatar(),
                        "url": self.page.url,
                    }

            # 干干净净的登录页：早点结束，别让新增账号白等
            if login_markers and not logged_markers and time.monotonic() - started > 6:
                break

            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(1.2)

        return {
            "logged_in": saw_logged,
            "login_page": not saw_logged,
            "nickname": "",
            "avatar_url": "",
            "url": self.page.url,
        }

    # ------------------------------------------------------------------
    # 头像
    # ------------------------------------------------------------------
    async def probe_avatar(self) -> str:
        """从页面上抓头像图片地址。"""
        for sel in config.AVATAR_SELECTORS:
            try:
                loc = self.page.locator(sel).first
                if await loc.count() == 0:
                    continue
                if not await loc.is_visible(timeout=600):
                    continue
                src = await loc.get_attribute("src")
                if src and src.startswith("http"):
                    return src
            except Exception:
                continue
        return ""

    async def download_avatar(self, url: str, account_id: str = "") -> bool:
        """带着登录 Cookie 把头像下载下来落盘（抖音的图片 URL 会过期）。"""
        from core import store  # 局部导入，避免循环引用

        account_id = account_id or self.account_id
        if not url or not account_id:
            return False
        for attempt_url in (url, url.split("~")[0] if "~" in url else url):
            try:
                resp = await self.context.request.get(attempt_url, timeout=20000)
                if resp.status != 200:
                    continue
                body = await resp.body()
                if body and len(body) > 200:
                    if store.save_avatar(account_id, body):
                        return True
            except Exception:
                continue
        return False

    async def capture_profile(self, download_avatar: bool = True) -> Dict[str, Any]:
        """抓昵称 + 头像；首次抓到时把头像存到本地。返回抓到的信息。"""
        from core import store

        nickname = await self.probe_nickname()
        avatar_url = await self.probe_avatar()
        saved = False
        if download_avatar and avatar_url and self.account_id:
            if not store.avatar_path(self.account_id).is_file():
                saved = await self.download_avatar(avatar_url, self.account_id)
                if saved:
                    await self.log("已保存账号头像")
        return {"nickname": nickname, "avatar_url": avatar_url, "avatar_saved": saved}

    async def wait_for_login(self, timeout: Optional[float] = None, cancel=None,
                            interactive: bool = True) -> str:
        """等用户在弹出的窗口里扫码登录，返回识别到的昵称。"""

        if not interactive:
            raise LoginExpired(
                "抖音创作者中心（发布号）登录态已失效，需要重新登录。\n"
                "（任务已立即停止，没有在这里干等扫码。）",
                service="publish",
            )
        timeout = timeout or config.LOGIN_TIMEOUT
        deadline = time.monotonic() + timeout
        last_note = 0.0
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise Stopped()
            await asyncio.sleep(2.0)
            try:
                if await self.is_login_page():
                    now = time.monotonic()
                    if now - last_note > 30:
                        last_note = now
                        await self.log("仍在等待扫码登录…（剩余 %d 秒）" % int(deadline - now))
                    continue
                nickname = await self.probe_nickname()
                if nickname:
                    return nickname
                if await _has_any(self.page, config.LOGGED_IN_MARKERS, 1.0):
                    await self.log("已进入创作者中心，但昵称没抓到，稍后可在账号卡片上手动改名")
                    return ""
            except Stopped:
                raise
            except Exception:
                # 页面跳转过程中报错很正常
                continue
        raise DouyinError("等待扫码登录超时（%d 秒），请重新点击「新增账号」" % int(timeout))

    # ------------------------------------------------------------------
    # 发布（统一入口，按作品类型分发）
    # ------------------------------------------------------------------
    async def _dump_cover_area(self) -> str:
        """
        把「设置封面」区域的真实结构抓下来（找不到封面按钮时打进日志）。

        为什么需要：这套 DOM 一直是靠截图猜的，猜一次错一次。
        与其继续猜，不如失败时把**真实页面结构**打出来 —— 一段日志就能改准，
        不用用户再去导诊断包。
        """
        try:
            info = await self.page.evaluate(
                """() => {
                  const norm = (s) => String(s == null ? '' : s).replace(/\\s+/g, ' ').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 2 || r.height < 2) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const desc = (el) => {
                    const r = el.getBoundingClientRect();
                    return {
                      tag: el.tagName.toLowerCase(),
                      cls: (el.className && typeof el.className === 'string')
                             ? el.className.slice(0, 60) : '',
                      role: el.getAttribute('role') || '',
                      text: norm(el.innerText).slice(0, 24),
                      x: Math.round(r.left), y: Math.round(r.top),
                      w: Math.round(r.width), h: Math.round(r.height),
                    };
                  };

                  // ① 所有含「选择封面」字样的可见元素
                  const picks = [];
                  for (const el of document.querySelectorAll('button,div,span,a,[role="button"]')) {
                    if (!vis(el)) continue;
                    const t = norm(el.innerText);
                    if (t && t.length <= 24 && t.indexOf('选择封面') >= 0) picks.push(desc(el));
                  }

                  // ② 找到「设置封面」这个小标题，把它的父容器整块结构列出来
                  let area = null;
                  for (const el of document.querySelectorAll('div,span,label,section')) {
                    if (!vis(el)) continue;
                    if (norm(el.innerText) === '设置封面') { area = el.parentElement; break; }
                  }
                  const inArea = [];
                  if (area) {
                    for (const el of area.querySelectorAll('button,div,span,a,[role="button"],input')) {
                      if (!vis(el)) continue;
                      const t = norm(el.innerText);
                      if (!t && el.tagName.toLowerCase() !== 'input') continue;
                      if (t.length > 24) continue;
                      inArea.push(desc(el));
                    }
                  }
                  return {
                    url: location.href,
                    pickCount: picks.length,
                    picks: picks.slice(0, 12),
                    areaFound: !!area,
                    areaText: area ? norm(area.innerText).slice(0, 200) : '',
                    inArea: inArea.slice(0, 30),
                  };
                }"""
            )
        except Exception as exc:
            return "探测封面区域失败：%s" % exc

        lines = ["【封面区域探测】URL=%s" % info.get("url", "")[:100]]
        lines.append("  含「选择封面」的可见元素：%d 个" % info.get("pickCount", 0))
        for d in info.get("picks", []):
            lines.append("    <%s class=%r role=%r> 文字=%r  位置=(%d,%d) 尺寸=%dx%d"
                         % (d["tag"], d["cls"], d["role"], d["text"],
                            d["x"], d["y"], d["w"], d["h"]))
        if not info.get("areaFound"):
            lines.append("  没找到「设置封面」这个标题 —— 这块可能还没渲染出来")
        else:
            lines.append("  「设置封面」区域文字：%s" % info.get("areaText", ""))
            lines.append("  区域内的元素（可用来定位）：")
            for d in info.get("inArea", []):
                lines.append("    <%s class=%r> %r  (%d,%d) %dx%d"
                             % (d["tag"], d["cls"], d["text"],
                                d["x"], d["y"], d["w"], d["h"]))
        return "\n".join(lines)

    async def _cover_slots(self) -> List[Dict[str, Any]]:
        """
        找出发布页「设置封面」区域里的封面槽位。

        从用户截图看，这一块的布局是：

            设置封面 ⓘ
            [ 选择封面 ]  [ 选择封面 ]   [AI智能推荐封面生成中…]
             竖封面3:4     横封面4:3      好封面会吸引更多人浏览作品

        **标签文字是在按钮下面的**（不是左边），所以"找同一行的标签"根本匹配不上
        —— 这也是以前封面设不上去的原因。
        正确做法：把页面上所有「选择封面」按钮按 **x 坐标从左到右** 排，
        第 1 个就是竖封面，第 2 个就是横封面。
        """
        page = self.page
        found: List[Dict[str, Any]] = []
        seen = set()
        for sel in config.COVER_PICK_SELECTORS:
            try:
                loc = page.locator(sel)
                n = await loc.count()
            except Exception:
                continue
            for i in range(min(n, 12)):
                it = loc.nth(i)
                try:
                    if not await it.is_visible(timeout=400):
                        continue
                    box = await it.bounding_box()
                except Exception:
                    continue
                # 尺寸两头都要卡：
                #   太小 -> 不是可点的东西
                #   太大 -> 是外层容器！`div:has-text("选择封面")` 会匹配到
                #           把整个「设置封面」区域甚至整个表单都包住的大 div，
                #           点它等于没点。封面按钮本身大概 100~180 宽、80~140 高。
                if not box:
                    continue
                if box["width"] < 20 or box["height"] < 10:
                    continue
                if box["width"] > 420 or box["height"] > 240:
                    continue
                key = (round(box["x"] / 5), round(box["y"] / 5))
                area = box["width"] * box["height"]
                if key in seen:
                    # 同一位置已经有候选了：留**面积小的那个**（更可能是真按钮）
                    prev = seen[key]
                    if area < prev["area"]:
                        found = [f for f in found if f.get("key") != key]
                        seen[key] = {"area": area}
                    else:
                        continue
                else:
                    seen[key] = {"area": area}
                try:
                    text = " ".join((await it.inner_text() or "").split())[:16]
                except Exception:
                    text = ""
                found.append({"loc": it, "box": box, "key": key,
                              "area": area, "text": text or "选择封面"})

        # 只保留"连在一起的几个"（同一片区域），别把页面别处的按钮也算进来
        if len(found) > 1:
            found.sort(key=lambda x: (x["box"]["y"], x["box"]["x"]))
            base_y = found[0]["box"]["y"]
            found = [f for f in found if abs(f["box"]["y"] - base_y) < 160]
        found.sort(key=lambda x: x["box"]["x"])       # 按左右排
        return found

    async def _wait_until(self, cond, timeout: float, step: float = 0.6,
                          cancel=None) -> bool:
        """
        轮询等一个条件成立（异步函数返回真），超时返回 False。

        为什么不用 sleep(固定秒数)：抖音这些弹窗/上传是异步渲染的，
        机器快慢不一样，睡死 2 秒在慢机器上就来不及 ——
        用户反馈封面老失败，很可能就是这个原因。
        改成轮询后，快机器立刻过、慢机器也能等到。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                return False
            try:
                if await cond():
                    return True
            except Exception:
                pass
            await asyncio.sleep(step)
        return False

    async def _cover_slot_ready(self, index: int) -> bool:
        """槽位里已经出现图片了吗（不再显示「选择封面」）。"""
        try:
            slots = await self._cover_slots()
            if index >= len(slots):
                return False
            return "选择封面" not in (slots[index].get("text") or "")
        except Exception:
            return False

    async def _set_one_cover(self, index: int, label: str, image: Path,
                             cancel=None) -> bool:
        """
        设置第 index 个封面槽位（用户截图确认的完整流程）：

          ① 点槽位上的「选择封面」
          ② **等封面编辑器弹出来**（顶部有「设置竖封面 / 设置横封面」）
          ③ 在编辑器里点「＋ 上传封面」
          ④ **等文件选择框出现**，把图片交进去
          ⑤ **等图片在编辑器里加载好**（预览/完成按钮变可用）
          ⑥ 点右下角「完成」
          ⑦ **回查槽位里是不是真的出现了图片**

        每一步都是"轮询等条件成立"，不是睡固定秒数 —— 慢机器上也能等到。
        """
        page = self.page
        if not image or not Path(image).is_file():
            await self.log("封面文件不存在，跳过%s" % label)
            return False

        slots = await self._cover_slots()
        if not slots:
            await self.log("⚠ %s：页面上没找到「选择封面」按钮" % label)
            await self.log("———— 下面是这块的真实结构，麻烦把这几行发我，一次就能改准 ————")
            await self.log(await self._dump_cover_area())
            await self.log("———— 探测结束 ————")
            return False
        if index >= len(slots):
            await self.log("⚠ %s：只找到 %d 个封面槽位，没有第 %d 个"
                           % (label, len(slots), index + 1))
            return False

        slot = slots[index]
        await self.log("正在设置%s：%s（第 %d 个槽位，x=%d）"
                       % (label, Path(image).name, index + 1, int(slot["box"]["x"])))

        # ---------- ① 点「选择封面」 ----------
        try:
            await slot["loc"].scroll_into_view_if_needed(timeout=8000)
            await asyncio.sleep(0.5)
            await slot["loc"].click()
        except Exception as exc:
            await self.log("⚠ %s：点「选择封面」失败：%s" % (label, exc))
            return False

        # ---------- ② 等编辑器弹出来 ----------
        async def _modal_open() -> bool:
            return await _has_any(page, config.COVER_MODAL_MARKERS, 1.0)

        if not await self._wait_until(_modal_open, config.COVER_WAIT_MODAL, cancel=cancel):
            await self.log("⚠ %s：等了 %d 秒封面编辑器还没弹出来"
                           % (label, int(config.COVER_WAIT_MODAL)))
            return False
        await self.log("  封面编辑器已弹出")

        # ---------- ③ 点「上传封面」 ----------
        up = None
        async def _find_upload() -> bool:
            nonlocal up
            up = await _first_visible(page, config.COVER_MODAL_UPLOAD_SELECTORS, 1.0)
            return up is not None

        if not await self._wait_until(_find_upload, config.COVER_WAIT_MODAL, cancel=cancel):
            await self.log("⚠ %s：编辑器里一直没出现「上传封面」按钮" % label)
            await self.log("———— 编辑器里的真实结构（麻烦发我）————")
            await self.log(await self._dump_cover_area())
            await self.log("———— 探测结束 ————")
            await self._close_cover_modal()
            return False

        # ---------- ④ 等文件选择框，把图交进去 ----------
        got_file = False
        try:
            async with page.expect_file_chooser(
                    timeout=int(config.COVER_WAIT_CHOOSER * 1000)) as fc:
                await up.click()
            chooser = await fc.value
            await chooser.set_files(str(image))
            got_file = True
            await self.log("  已通过「上传封面」把图片交给选择框")
        except Exception:
            # 退一步：点完之后轮询页面上的 file input
            try:
                await up.click()
            except Exception:
                pass

            async def _try_input() -> bool:
                try:
                    inputs = page.locator('input[type="file"]')
                    cnt = await inputs.count()
                    for i in range(cnt):
                        try:
                            await inputs.nth(i).set_input_files(str(image))
                            return True
                        except Exception:
                            continue
                except Exception:
                    pass
                return False

            if await self._wait_until(_try_input, config.COVER_WAIT_CHOOSER, step=1.0,
                                      cancel=cancel):
                got_file = True
                await self.log("  已通过文件输入框上传图片")

        if not got_file:
            await self.log("⚠ %s：没能把图片交给上传框" % label)
            await self._close_cover_modal()
            return False

        # ---------- ⑤ 等图片加载好（完成按钮可点 / 预览出现） ----------
        async def _image_loaded() -> bool:
            # 有「完成」按钮并且可点，就认为图已经进去了
            btn = await _first_visible(page, config.COVER_MODAL_DONE_SELECTORS, 0.8)
            if btn is None:
                return False
            try:
                if not await btn.is_enabled():
                    return False
            except Exception:
                pass
            return True

        ok_img = await self._wait_until(_image_loaded, config.COVER_WAIT_IMAGE,
                                        step=1.0, cancel=cancel)
        await self.log("  图片%s" % ("已进入编辑器" if ok_img else "可能还没加载完（继续试）"))

        # ---------- ⑥ 点「完成」 ----------
        done = await _first_visible(page, config.COVER_MODAL_DONE_SELECTORS, 3.0)
        if done is None:
            await self.log("⚠ %s：没找到「完成」按钮" % label)
            await self._close_cover_modal()
            return False
        try:
            for attempt in range(3):
                try:
                    if await done.is_enabled():
                        break
                except Exception:
                    break
                await asyncio.sleep(1.5)
            await done.click()
            await self.log("  已点「完成」")
        except Exception as exc:
            await self.log("⚠ %s：点「完成」失败：%s" % (label, exc))
            return False

        # ---------- ⑦ 回查槽位里出现图片了吗 ----------
        if await self._wait_until(lambda: self._cover_slot_ready(index),
                                  config.COVER_WAIT_DONE, step=1.0, cancel=cancel):
            await self.log("  ✅ %s 已生效" % label)
            return True

        await self.log("  ⚠ %s 槽位仍显示「选择封面」，这一步没成功" % label)
        await self.log("———— 失败时的页面结构（麻烦发我）————")
        await self.log(await self._dump_cover_area())
        await self.log("———— 探测结束 ————")
        return False

    async def _close_cover_modal(self) -> None:
        """关掉封面编辑器（点右上角的 × 或按 Esc），免得挡住后面的步骤。"""
        try:
            for sel in ('[class*="close"]', '[aria-label*="关闭"]', 'button:has-text("×")'):
                loc = self.page.locator(sel).first
                if await loc.count() and await loc.is_visible(timeout=500):
                    await loc.click()
                    await asyncio.sleep(1.0)
                    return
        except Exception:
            pass
        try:
            await self.page.keyboard.press("Escape")
            await asyncio.sleep(1.0)
        except Exception:
            pass

    async def set_music(self, music: str = "", music_file: str = "",
                        prefer_hot: bool = False) -> Dict[str, Any]:
        """
        给作品配背景音乐。

        三种方式：
          · music_file 给了     -> 上传这个本地音频文件
          · music 给了          -> 在发布页搜索这个名字，用第一首
          · prefer_hot=True     -> 直接用发布页「推荐/热门」里的第一首
        都不给就是"不配音乐"，直接返回。

        返回 {"added": bool, "how": str, "message": str}
        """
        if not music_file and not music and not prefer_hot:
            return {"added": False, "how": "none", "message": "没要求配音乐"}

        page = self.page
        await self.log("开始配背景音乐…")

        # ---- ① 打开音乐面板 ----
        opened = False
        for sel in config.MUSIC_ENTRY_SELECTORS:
            try:
                loc = page.locator(sel).first
                if not await loc.count():
                    continue
                if not await loc.is_visible(timeout=800):
                    continue
                await loc.click()
                await asyncio.sleep(1.5)
                opened = True
                break
            except Exception:
                continue
        if not opened:
            await self.log("⚠ 没找到「添加音乐」入口 —— 这个页面可能不支持配音乐，"
                           "或者抖音改版了。跳过配音乐。")
            return {"added": False, "how": "none",
                    "message": "没找到音乐入口（发布页可能改版了）"}

        # 等面板出来
        try:
            await page.wait_for_selector(
                ", ".join(config.MUSIC_PANEL_SELECTORS), timeout=config.MUSIC_WAIT_PANEL * 1000)
        except Exception:
            # 面板选择器不一定准，用文字特征兜一下
            hit = await _first_visible(page, [f"text={m}" for m in config.MUSIC_PANEL_MARKERS],
                                       config.MUSIC_WAIT_PANEL)
            if hit is None:
                await self.log("⚠ 点了「添加音乐」但面板没出来，跳过配音乐")
                return {"added": False, "how": "none", "message": "音乐面板没打开"}

        # ---- ② 上传自己的文件 ----
        if music_file:
            ok = await self._upload_music(music_file)
            if ok:
                await self._close_music_panel()
                await self.log("✅ 已用你上传的音乐：%s" % Path(music_file).name)
                return {"added": True, "how": "upload",
                        "message": "已使用上传的音乐"}
            await self.log("⚠ 上传音乐没成功，退回用发布页的音乐")

        # ---- ③ 搜索指定音乐 ----
        used_name = ""
        if music:
            box = await _first_visible(page, config.MUSIC_SEARCH_INPUT_SELECTORS, 5.0)
            if box is not None:
                try:
                    await box.click()
                    await box.fill("")
                    await box.type(music, delay=40)
                    await page.keyboard.press("Enter")
                    await asyncio.sleep(2.0)
                    used_name = music
                except Exception as exc:
                    await self.log("  搜索音乐失败：%s" % exc)
            else:
                # 没有搜索框就退回"推荐/热门"标签
                await self._click_hot_tab()
        else:
            await self._click_hot_tab()

        # ---- ④ 点第一首的「使用」 ----
        picked = ""
        for sel in config.MUSIC_USE_BUTTON_SELECTORS:
            try:
                loc = page.locator(sel)
                n = await loc.count()
            except Exception:
                continue
            for i in range(min(n, 10)):
                it = loc.nth(i)
                try:
                    if not await it.is_visible(timeout=500):
                        continue
                    picked = " ".join((await it.inner_text() or "").split())
                    await it.click()
                    await asyncio.sleep(1.5)
                    break
                except Exception:
                    continue
            if picked:
                break

        if not picked:
            await self.log("⚠ 音乐面板里没找到可用的「使用」按钮，跳过配音乐")
            await self._close_music_panel()
            return {"added": False, "how": "none", "message": "音乐列表里没找到可点的"}

        # ---- ⑤ 有确认按钮就点掉 ----
        confirm = await _first_visible(page, config.MUSIC_CONFIRM_SELECTORS, 2.5)
        if confirm is not None:
            try:
                await confirm.click()
                await asyncio.sleep(1.0)
            except Exception:
                pass

        await self._close_music_panel()
        how = "search" if used_name else "hot"
        word = ("按「%s」搜的" % used_name) if used_name else "用的是发布页推荐的那首"
        await self.log("✅ 已配好背景音乐（%s）" % word)
        return {"added": True, "how": how, "message": "已配好背景音乐（%s）" % word}

    async def _dump_media_failure(self, tag: str) -> None:
        """
        音乐/封面失败时把现场存下来。

        用户反馈"配置背景音乐失败、封面上传失败"，但这类页面元素
        没法离线验证 —— 存一份现场（截图 + 可见按钮文字）就能直接定位。
        """
        try:
            d = config.TMP_DIR / "publish_dbg"
            d.mkdir(parents=True, exist_ok=True)
            shot = d / ("%s.png" % tag)
            await self.page.screenshot(path=str(shot), full_page=False)
            await self.log("  【诊断】现场截图：%s" % shot)
        except Exception:
            pass
        try:
            info = await self.page.evaluate(
                """() => {
                  const btns = [];
                  document.querySelectorAll('button, [role="button"], a, span, div')
                    .forEach((el) => {
                      const t = (el.innerText || '').trim();
                      if (!t || t.length > 14) return;
                      const r = el.getBoundingClientRect();
                      if (r.width < 6 || r.height < 6) return;
                      if (btns.indexOf(t) < 0 && btns.length < 45) btns.push(t);
                    });
                  const fi = document.querySelectorAll('input[type=file]').length;
                  return {url: location.href, buttons: btns, fileInputs: fi,
                          title: document.title};
                }"""
            )
            await self.log("  【诊断】地址：%s" % (info.get("url") or "")[:110])
            await self.log("  【诊断】文件输入框个数：%s" % info.get("fileInputs"))
            await self.log("  【诊断】可见按钮文字：%s"
                           % " | ".join((info.get("buttons") or [])[:26]))
        except Exception as exc:
            await self.log("  【诊断】取现场失败：%s" % str(exc)[:70])

    async def _upload_music(self, music_file: str) -> bool:
        """在音乐面板里上传本地音频文件。"""
        page = self.page
        path = Path(music_file)
        if not path.is_file():
            await self.log("⚠ 音乐文件不存在：%s" % music_file)
            return False
        # 先点「上传音乐」入口（没有也往下试，可能直接就有 file input）
        entry = await _first_visible(page, config.MUSIC_UPLOAD_ENTRY_SELECTORS, 3.0)
        if entry is not None:
            try:
                await entry.click()
                await asyncio.sleep(1.2)
            except Exception:
                pass
        for sel in config.MUSIC_UPLOAD_INPUT_SELECTORS:
            try:
                loc = page.locator(sel)
                n = await loc.count()
            except Exception:
                continue
            for i in range(n):
                it = loc.nth(i)
                try:
                    await it.set_input_files(str(path))
                    await asyncio.sleep(3.5)
                    await self.log("  已提交音乐文件：%s" % path.name)
                    # 有确定就点
                    btn = await _first_visible(page, config.MUSIC_CONFIRM_SELECTORS, 2.5)
                    if btn is not None:
                        try:
                            await btn.click()
                            await asyncio.sleep(1.5)
                        except Exception:
                            pass
                    return True
                except Exception:
                    continue
        # 走到这里说明一个文件输入框都没吃下去 -> 留现场
        await self.log("⚠ 音乐上传失败：没找到能吃文件的输入框")
        await self._dump_media_failure("music_fail")
        return False

    async def _click_hot_tab(self) -> bool:
        """点音乐面板里的「推荐/热门」标签。"""
        tab = await _first_visible(self.page, config.MUSIC_HOT_TAB_SELECTORS, 3.0)
        if tab is None:
            return False
        try:
            await tab.click()
            await asyncio.sleep(1.5)
            return True
        except Exception:
            return False

    async def _close_music_panel(self) -> None:
        """把音乐面板收起来，别挡住后面点发布。"""
        try:
            await self.page.keyboard.press("Escape")
            await asyncio.sleep(0.8)
        except Exception:
            pass

    async def set_covers(self, vertical: str = "", horizontal: str = "",
                         cancel=None) -> Dict[str, Any]:
        """
        设置竖版 + 横版封面。

        抖音发文助手会警告「横/竖封面缺失，为增加作品的流量，建议同时设置横版和
        竖版封面」—— 设了封面能明显提升播放量。

        从用户截图确认：左边第一个「选择封面」是竖封面3:4，第二个是横封面4:3。
        """
        out: Dict[str, Any] = {"vertical": False, "horizontal": False, "messages": []}
        if not vertical and not horizontal:
            return out

        slots = await self._cover_slots()
        await self.log("发布页上找到 %d 个封面槽位" % len(slots))

        # ⚠ 槽位顺序按用户截图：第 1 个是横封面4:3，第 2 个才是竖封面3:4
        order = list(getattr(config, "COVER_SLOT_ORDER", ("horizontal", "vertical")))
        plan = []
        if vertical:
            plan.append((order.index("vertical"), config.COVER_VERTICAL_LABEL, vertical))
        if horizontal:
            plan.append((order.index("horizontal"), config.COVER_HORIZONTAL_LABEL, horizontal))
        plan.sort()

        for idx, label, path in plan:
            try:
                # 慢机器上一次可能来不及，整槽最多试 COVER_SLOT_RETRIES 次
                ok = False
                tries = max(1, int(getattr(config, "COVER_SLOT_RETRIES", 2)))
                for attempt in range(tries):
                    if attempt:
                        await self.log("  第 %d 次重试设置%s…" % (attempt + 1, label))
                        await asyncio.sleep(2.0)
                    ok = await self._set_one_cover(idx, label, Path(path), cancel=cancel)
                    if ok:
                        break
                if label == config.COVER_VERTICAL_LABEL:
                    out["vertical"] = ok
                else:
                    out["horizontal"] = ok
                out["messages"].append("%s：%s" % (label, "已设置" if ok else "没设上（见日志）"))
            except Exception as exc:
                out["messages"].append("%s：失败 %s" % (label, exc))
                await self.log("设置%s出错：%s" % (label, exc))
        return out

    async def publish_post(
        self,
        post_type: str = config.POST_VIDEO,
        files: Optional[Sequence[str]] = None,
        title: str = "",
        caption: str = "",
        tags: Optional[Iterable[str]] = None,
        cancel=None,
        cart: str = "",
        cover: str = "",
        cover_h: str = "",
        music: str = "",
        music_file: str = "",
        music_hot: bool = False,
        progress: Optional[Callable[[int], None]] = None,
        short_title: str = "", declare_ai: bool = True,
        schedule_at: str = "") -> Dict[str, Any]:
        files = [f for f in (files or []) if f]
        if post_type == config.POST_VIDEO:
            if not files:
                raise DouyinError("视频作品需要 1 个视频文件")
            return await self.publish_video(
                video_path=files[0],
                title=title,
                caption=caption,
                tags=tags,
                cancel=cancel,
                cart=cart,
                cover=cover,
                cover_h=cover_h,
                music=music,
                music_file=music_file,
                music_hot=music_hot,
                progress=progress,
            
            short_title=short_title, declare_ai=declare_ai, schedule_at=schedule_at)
        # 图文 / 文字 走同一套页面（抖音的"长图文"就是图文页）
        return await self.publish_images(
            image_paths=files,
            title=title,
            caption=caption,
            tags=tags,
            text_only=(post_type == config.POST_TEXT),
            cancel=cancel,
            cart=cart,
            cover=cover,
            cover_h=cover_h,
            music=music,
            music_file=music_file,
            music_hot=music_hot,
            progress=progress,
        
            short_title=short_title, declare_ai=declare_ai, schedule_at=schedule_at)

    # ------------------------------------------------------------------
    # 视频作品
    # ------------------------------------------------------------------
    async def publish_video(
        self,
        video_path: str,
        cover: str = "",
        cover_h: str = "",
        title: str = "",
        caption: str = "",
        tags: Optional[Iterable[str]] = None,
        cancel=None,
        cart: str = "",
        music: str = "",
        music_file: str = "",
        music_hot: bool = False,
        progress: Optional[Callable[[int], None]] = None,
        short_title: str = "", declare_ai: bool = True,
        schedule_at: str = "") -> Dict[str, Any]:
        tags = [t.strip().lstrip("#") for t in (tags or []) if t and t.strip()]
        page = self.page

        def check() -> None:
            if cancel is not None and cancel.is_set():
                raise Stopped()

        async def step(pct: int, msg: str) -> None:
            check()
            if progress:
                progress(pct)
            await self.log(msg)

        # 1. 打开发布页 -------------------------------------------------
        await step(5, "打开发布页…")
        await self._open_upload_page(cancel)

        # 2. 上传文件 ---------------------------------------------------
        file_input = await _wait_first(page, config.FILE_INPUT_SELECTORS, timeout=40, cancel=cancel)
        if file_input is None:
            raise DouyinError("没找到上传输入框，抖音页面可能已改版（改 config.FILE_INPUT_SELECTORS）")
        await file_input.set_input_files(video_path)
        await step(15, "视频已提交，等待上传和解析（大文件会比较慢）…")

        # 3. 等编辑表单出现 ---------------------------------------------
        caption_loc = await _wait_first(
            page, config.CAPTION_SELECTORS, timeout=config.UPLOAD_WAIT_SECONDS, cancel=cancel
        )
        if caption_loc is None:
            raise DouyinError(
                "等待作品编辑页超时（%d 秒）。可能是文件太大/网络太慢，或抖音改版。"
                % config.UPLOAD_WAIT_SECONDS
            )
        await asyncio.sleep(1.5)
        check()
        await self._close_common_popups()

        # ★ 每一步都记用时 —— 用户反馈「填完标签等好一会才做声明」，
        #   有了这个日志就能一眼看出到底慢在哪一步。
        _t_step = {"t": time.time()}

        async def _mark(name: str) -> None:
            _now = time.time()
            await self.log("  ⏱ %-10s 用时 %.1f 秒" % (name, _now - _t_step["t"]))
            _t_step["t"] = _now

        # 4. 填描述 -----------------------------------------------------
        if caption:
            await step(50, "填写作品描述…")
            await self._fill_caption(caption_loc, caption)
            await _mark("描述")
        check()

        if title:
            await self._fill_title(title)
            await _mark("标题")
        check()

        # 5. 话题标签 ---------------------------------------------------
        if tags:
            await step(70, "添加话题标签 %s…" % ("、".join("#" + t for t in tags)))
            await self._fill_tags(tags, cancel)
            await _mark("标签")

        # 5.4 自主声明：内容由 AI 生成（用户要求：**先声明，再挂购物车**）
        #   ★ 需求4：后台每组可以勾选要不要这一步；不勾就整个跳过
        if declare_ai:
            try:
                await step(76, "加自主声明（内容由 AI 生成）…")
                await self._declare_ai_generated(cancel)
                await _mark("自主声明")
            except Exception as exc:
                await self.log("⚠ 自主声明失败（不影响发布）：%s" % str(exc)[:70])
        else:
            await self.log("按你的设置：**跳过自主声明**（这一组没勾）")

        # 5.45 封面 / 背景音乐
        #   用户反馈：一键发布/批量发布到了「填完标签」这一步还在慢慢弄封面，
        #   自主声明迟迟不做；而仿品没有封面/音乐所以很快。
        #   把封面/音乐挪到**标签和声明之后**，三条路就都很快了。
        if cover or cover_h:
            await step(77, "设置封面…")
            try:
                await self.set_covers(vertical=cover, horizontal=cover_h,
                                      cancel=cancel)
            except Exception as exc:
                await self.log("⚠ 设置封面失败（不影响发布）：%s" % exc)
            check()

        if music or music_file or music_hot:
            await step(77, "配置背景音乐…")
            try:
                _mres = await self.set_music(music=music, music_file=music_file,
                                             prefer_hot=music_hot)
                if _mres.get("added"):
                    await self.log("背景音乐已生效（%s）" % _mres.get("how"))
                else:
                    await self.log("⚠ 背景音乐没配上：%s" % _mres.get("message"))
            except Exception as exc:
                await self.log("⚠ 配置背景音乐失败（不影响发布）：%s" % exc)
            check()

        # 5.5 购物车（挂商品）-------------------------------------------
        cart_result = {"added": False, "has_feature": True, "message": ""}
        if cart:
            await step(78, "先检查这个账号能不能添加商品…")
            # ★ 2026-10-30：先关掉挡路的「共创/帮助」提示（用户截图那种黑框）
            try:
                if await self._dismiss_hover_tips(log_quiet=False):
                    await asyncio.sleep(0.8)
            except Exception:
                pass
            # 商品短标题（用户在前台填的，空 = 让 AI 生成）
            cart_result = await self._attach_cart(
                cart, cancel, short_title=short_title)
        # ★ 平台拒绝了这条商品链接 -> **中止发布**（用户要求）
        # ★ 先看是不是「购物车上限」（这跟"商品不可推广"不是一回事）
        _lim = ""
        try:
            _lim = await self._cart_limit_hit()
        except Exception:
            _lim = ""
        if _lim:
            # ★ 先给这个账号打上「购物车上限」标识，再抛出去停组
            try:
                from core import store as _st
                import time as _t
                _st.update_account(self.account_id, cart_limit=True,
                                   cart_limit_at=_t.time(),
                                   cart_limit_text=_lim[:80])
            except Exception:
                pass
            await self.log("  ⛔ 购物车商品数量已达上限：%s" % _lim[:70])
            raise CartLimitExceeded(_lim[:120])
        if cart_result.get("reject"):
            raise CartRejected(cart_result["reject"])


        # 6. 发布 -------------------------------------------------------
        # ★ 新需求2：定时发布（有 schedule_at 才走）
        if schedule_at:
            try:
                await self.log("  这条作品设为定时发布：%s" % schedule_at)
                _ok = await self._set_scheduled_publish(schedule_at)
                if not _ok:
                    await self.log("  ⚠ 定时没设成，按立即发布处理")
            except Exception as _se:
                await self.log("  ⚠ 定时发布出错（立即发布）：%s"
                               % str(_se)[:70])

        await step(85, "点击「发布」…")
        await self._click_publish(cancel)
        await step(95, "等待抖音返回发布结果…")
        result = await self._wait_result(cancel)
        result["cart"] = cart_result
        await step(100, "发布成功")
        return result

    # ------------------------------------------------------------------
    # 图文 / 文字作品
    # ------------------------------------------------------------------
    async def publish_images(
        self,
        cover: str = "",
        cover_h: str = "",
        music: str = "",
        music_file: str = "",
        music_hot: bool = False,
        image_paths: Optional[Sequence[str]] = None,
        title: str = "",
        caption: str = "",
        tags: Optional[Iterable[str]] = None,
        text_only: bool = False,
        cancel=None,
        cart: str = "",
        progress: Optional[Callable[[int], None]] = None,
        short_title: str = "", declare_ai: bool = True,
        schedule_at: str = "") -> Dict[str, Any]:
        image_paths = [p for p in (image_paths or []) if p]
        tags = [t.strip().lstrip("#") for t in (tags or []) if t and t.strip()]
        page = self.page

        if len(image_paths) > config.IMAGE_MAX:
            raise DouyinError("图文最多 %d 张图片，当前选了 %d 张" % (config.IMAGE_MAX, len(image_paths)))
        if not text_only and len(image_paths) < config.IMAGE_MIN:
            raise DouyinError("图文作品至少需要 %d 张图片" % config.IMAGE_MIN)

        def check() -> None:
            if cancel is not None and cancel.is_set():
                raise Stopped()

        async def step(pct: int, msg: str) -> None:
            check()
            if progress:
                progress(pct)
            await self.log(msg)

        # 1. 打开发布页 + 切到「发布图文」 -------------------------------
        await step(5, "打开发布页…")
        await self._open_upload_page(cancel)
        await step(8, "切换到「发布图文」…")
        switched = await self._open_image_tab(cancel)
        if not switched:
            await self.log("没有找到「发布图文」标签，直接按当前页面继续尝试")

        # 2. 上传图片（一次性全部塞进去，抖音会自己排好序） --------------
        if image_paths:
            await step(15, "上传 %d 张图片…" % len(image_paths))
            file_input = await _wait_first(page, config.IMAGE_INPUT_SELECTORS, timeout=30, cancel=cancel)
            if file_input is None:
                # 有的版本要先点「上传图文」按钮才出现 input
                btn = await _first_visible(page, config.IMAGE_UPLOAD_BUTTON_SELECTORS, 1.5)
                if btn is not None:
                    try:
                        await btn.click()
                        await asyncio.sleep(1.0)
                    except Exception:
                        pass
                file_input = await _wait_first(page, config.IMAGE_INPUT_SELECTORS, timeout=15, cancel=cancel)
            if file_input is None:
                raise DouyinError("没找到图文上传输入框（改 config.IMAGE_INPUT_SELECTORS）")
            await file_input.set_input_files(list(image_paths))
            await step(35, "图片已提交，等待上传完成…")

        # 3. 等编辑器出现 -----------------------------------------------
        caption_loc = await _wait_first(
            page, config.IMAGE_CAPTION_SELECTORS, timeout=config.UPLOAD_WAIT_SECONDS, cancel=cancel
        )
        if caption_loc is None:
            raise DouyinError(
                "等待图文编辑页超时（%d 秒）。可能图片还在上传，或抖音改版。"
                % config.UPLOAD_WAIT_SECONDS
            )
        await asyncio.sleep(1.5)
        check()
        await self._close_common_popups()

        # 4. 封面 + 标题 + 正文 -------------------------------------------
        if cover or cover_h:
            await step(45, "设置封面…")
            try:
                await self.set_covers(vertical=cover, horizontal=cover_h, cancel=cancel)
            except Exception as exc:
                await self.log("⚠ 设置封面失败（不影响发布）：%s" % exc)

                # 4.5 背景音乐（可以上传自己的，也可以用发布页的热门）
                if music or music_file or music_hot:
                    await step(48, "配置背景音乐…")
                    try:
                        _mres = await self.set_music(music=music, music_file=music_file,
                                                    prefer_hot=music_hot)
                        if _mres.get("added"):
                            await self.log("背景音乐已生效（%s）" % _mres.get("how"))
                        else:
                            await self.log("⚠ 背景音乐没配上：%s" % _mres.get("message"))
                    except Exception as exc:
                        await self.log("⚠ 配置背景音乐失败（不影响发布）：%s" % exc)
                check()
        check()

        if title:
            await step(50, "填写作品标题…")
            await self._fill_title(title)
        check()

        if caption:
            await step(60, "填写正文…")
            if len(caption) > config.TEXT_MAX_CHARS:
                raise DouyinError("正文 %d 字，超过抖音长图文上限 %d 字" % (len(caption), config.TEXT_MAX_CHARS))
            await self._fill_caption(caption_loc, caption)
        check()

        # 5. 话题标签 ---------------------------------------------------
        if tags:
            await step(75, "添加话题标签 %s…" % ("、".join("#" + t for t in tags)))
            await self._fill_tags(tags, cancel)
            mentions = await self._count_mentions()
            await self.log("已生效的话题数：%d / %d" % (mentions, len(tags)))
            if mentions == 0:
                await self.log("⚠ 话题可能没生效，正文里的 # 只是普通文字，抖音不会当话题")

        # 5.4 自主声明：内容由 AI 生成（用户要求：**先声明，再挂购物车**）
        #   ★ 需求4：后台每组可以勾选要不要做这一步；不勾就整个跳过。
        if declare_ai:
            try:
                await step(76, "加自主声明（内容由 AI 生成）…")
                await self._declare_ai_generated(cancel)
            except Exception as exc:
                await self.log("⚠ 自主声明失败（不影响发布）：%s" % str(exc)[:70])
        else:
            await self.log("按你的设置：**跳过自主声明**（这一组没勾）")

        # 5.5 购物车（挂商品）-------------------------------------------
        cart_result = {"added": False, "has_feature": True, "message": ""}
        if cart:
            await step(78, "先检查这个账号能不能添加商品…")
            # 商品短标题（用户在前台填的，空 = 让 AI 生成）
            cart_result = await self._attach_cart(
                cart, cancel, short_title=short_title)
        # ★ 平台拒绝了这条商品链接 -> **中止发布**（用户要求）
        # ★ 先看是不是「购物车上限」（这跟"商品不可推广"不是一回事）
        _lim = ""
        try:
            _lim = await self._cart_limit_hit()
        except Exception:
            _lim = ""
        if _lim:
            # ★ 先给这个账号打上「购物车上限」标识，再抛出去停组
            try:
                from core import store as _st
                import time as _t
                _st.update_account(self.account_id, cart_limit=True,
                                   cart_limit_at=_t.time(),
                                   cart_limit_text=_lim[:80])
            except Exception:
                pass
            await self.log("  ⛔ 购物车商品数量已达上限：%s" % _lim[:70])
            raise CartLimitExceeded(_lim[:120])
        if cart_result.get("reject"):
            raise CartRejected(cart_result["reject"])


        # 6. 发布 -------------------------------------------------------
        # ★ 新需求2：定时发布（有 schedule_at 才走）
        if schedule_at:
            try:
                await self.log("  这条作品设为定时发布：%s" % schedule_at)
                _ok = await self._set_scheduled_publish(schedule_at)
                if not _ok:
                    await self.log("  ⚠ 定时没设成，按立即发布处理")
            except Exception as _se:
                await self.log("  ⚠ 定时发布出错（立即发布）：%s"
                               % str(_se)[:70])

        await step(85, "点击「发布」…")
        await self._click_publish(cancel)
        await step(95, "等待抖音返回发布结果…")
        result = await self._wait_result(cancel)
        result["cart"] = cart_result
        await step(100, "发布成功")
        return result

    # ------------------------------------------------------------------
    # 购物车（给作品挂商品）
    # ------------------------------------------------------------------
    async def _dismiss_hover_tips(self, log_quiet: bool = True) -> bool:
        """
        关掉发布页上挡路的提示框（「添加共创 / 邀请多人共同完成作品 / 共创者小助手 …」）。

        ★ 用户要求（2026-10-30，第二次）：
           **不要点那个问号** —— 只要把鼠标**放上去（悬停）**，提示就消失；
           或者在这片区域"挥舞"一下鼠标也能让它消失。
        所以这里只做 mouse.move，不做 click。
        """
        page = self.page
        try:
            info = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden'
                           && parseFloat(st.opacity || '1') > 0.1;
                  };
                  const MARK = ['邀请多人共同完成作品', '共创者小助手', '添加共创',
                                '共创身份', '共創'];
                  // ① 找那个提示气泡（文字命中、尺寸像气泡）
                  let tip = null;
                  document.querySelectorAll('div,section,aside,ul,span').forEach((el) => {
                    if (tip || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (!t || t.length < 15) return;
                    if (!MARK.some((k) => t.indexOf(norm(k)) >= 0)) return;
                    const r = el.getBoundingClientRect();
                    if (r.width > 760 || r.height > 900) return;
                    tip = {left: r.left, top: r.top, right: r.right, bottom: r.bottom,
                           cx: Math.round(r.left + r.width / 2),
                           cy: Math.round(r.top + r.height / 2)};
                  });
                  if (!tip) return null;

                  // ② 找「添加共创」旁边那个小问号（悬停用的锚点）
                  let anchor = null;
                  document.querySelectorAll('div,span,i,em,svg,label,button,a').forEach((el) => {
                    if (anchor || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (t !== '添加共创' && t !== '共创身份') return;
                    const r = el.getBoundingClientRect();
                    if (r.width > 260) return;
                    anchor = {x: Math.round(r.right + 6),      // 文字右边就是问号
                              y: Math.round(r.top + r.height / 2)};
                  });
                  return {tip: tip, anchor: anchor};
                }""" )
        except Exception:
            info = None
        if not info:
            return False

        tip = info.get("tip") or {}
        anchor = info.get("anchor") or {}
        # 悬停点：优先「问号附近」，否则气泡正下方/正中
        pts = []
        if anchor:
            pts.append((anchor["x"], anchor["y"]))
            pts.append((anchor["x"] + 14, anchor["y"]))
        if tip:
            pts.append((tip["cx"], tip["cy"]))
            pts.append((tip["left"] + 40, tip["cy"]))
            pts.append((tip["right"] - 20, tip["cy"]))

        if not log_quiet:
            await self.log("  提示框挡住了 —— 把鼠标移上去让它自己消失（不点击）")

        # ③ 只移动鼠标，多点"挥舞"几次
        for (x, y) in pts:
            try:
                await page.mouse.move(int(x), int(y), steps=6)
                await asyncio.sleep(0.45)
            except Exception:
                continue
        # ④ 再在区域里划两下（有些提示要"离开再进入"才收）
        if tip:
            try:
                await page.mouse.move(int(tip["left"]) + 30, int(tip["cy"]), steps=8)
                await asyncio.sleep(0.3)
                await page.mouse.move(int(tip["right"]) - 30, int(tip["cy"]), steps=8)
                await asyncio.sleep(0.3)
                await page.mouse.move(int(tip["cx"]), int(tip["cy"]) + 60, steps=8)
            except Exception:
                pass

        # ⑤ 检查提示还在不在
        try:
            still = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const MARK = ['邀请多人共同完成作品', '共创者小助手', '共创身份'];
                  const t = norm(document.body ? document.body.innerText : '');
                  return MARK.some((k) => t.indexOf(norm(k)) >= 0);
                }""" )
        except Exception:
            still = False
        if still:
            if not log_quiet:
                await self.log("  悬停后提示还在 —— 换成整体鼠标划一圈")
            try:
                await page.mouse.move(200, 200, steps=10)
                await asyncio.sleep(0.3)
            except Exception:
                pass
        else:
            if not log_quiet:
                await self.log("  ✅ 提示已被鼠标移走（没点问号）")
        return True

    async def _cart_row(self) -> Optional[Dict[str, Any]]:
        """
        定位「扩展信息」里**「添加标签」那一行**，返回行内控件的坐标。

        为什么要这么绕：发布页上「添加合集」「自主声明」也是下拉框，而且 DOM 里排在
        前面。只按 class 找"第一个下拉"必然点到「添加合集」（用户反馈过）。
        所以先用文字「添加标签」锁定那一行，再在行内找控件。

        三重保险（任何一层成功就行）：
          ① 行内按 class 找下拉（semi/arco/select/dropdown/combobox 都收）
          ② 按**标签右边的固定偏移**点（标签后面就是下拉，布局很稳定）
          ③ 行内找输入框 /「添加链接」按钮
        """
        try:
            return await self.page.evaluate(
                """(cfg) => {
                  const labelText = cfg.labelText;
                  const siblings = cfg.siblings;
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const rect = (el) => {
                    const r = el.getBoundingClientRect();
                    return { x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2,
                             w: r.width, h: r.height, top: r.top, left: r.left,
                             right: r.right };
                  };
                  const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };

                  // ① 找「添加标签」这几个字。
                  //    注意：后面跟了个 ⓘ 帮助图标，innerText 可能不是纯文字，
                  //    所以用 startsWith / includes 而不是严格相等。
                  let label = null, exact = null;
                  const cands = [...document.querySelectorAll('div,span,label,p,td,th,a')];
                  for (const el of cands) {
                    if (!visible(el)) continue;
                    const t = norm(el.innerText);
                    if (!t || t.length > 12) continue;
                    if (t === labelText) { exact = el; break; }
                    if (!label && t.indexOf(labelText) === 0) label = el;
                  }
                  label = exact || label;
                  if (!label) return { error: 'no-label' };

                  // ② 往上找"那一行"：行内应能同时看到 关联热点 / 添加共创 之类
                  let row = label;
                  for (let i = 0; i < 8 && row && row.parentElement; i++) {
                    row = row.parentElement;
                    const t = norm(row.innerText);
                    const hits = siblings.filter((x) => t.indexOf(x) >= 0).length;
                    if (hits >= 2) break;
                  }
                  if (!row) return { error: 'no-row' };

                  // ③ 行内下拉：把常见的组件类名都收进来
                  const SEL = '[class*="select"],[class*="Select"],[class*="dropdown"],'
                            + '[class*="Dropdown"],[role="combobox"],[class*="combobox"],'
                            + '[class*="picker"],[class*="Picker"],[class*="trigger"],'
                            + '[class*="cascader"]';
                  const lr = label.getBoundingClientRect();
                  const sel = [...row.querySelectorAll(SEL)]
                      .filter(visible)
                      // 只要在标签右边、同一水平线附近的
                      .filter((e) => {
                        const r = e.getBoundingClientRect();
                        return r.left >= lr.right - 8 &&
                               Math.abs((r.top + r.bottom) / 2 - (lr.top + lr.bottom) / 2) < 40;
                      })
                      .sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);

                  const inputs = [...row.querySelectorAll('input')]
                      .filter((e) => visible(e) && e.getBoundingClientRect().width > 60)
                      .sort((a, b) => a.getBoundingClientRect().left - b.getBoundingClientRect().left);
                  const addLink = [...row.querySelectorAll('button,div[role="button"],span,a')]
                      .filter((e) => norm(e.innerText) === '添加链接' && visible(e));

                  const lb = rect(label);
                  return {
                    rowText: norm(row.innerText).slice(0, 90),
                    label: lb,
                    // 兜底：标签右边大约 70px 就是那个下拉（截图确认的布局）
                    selectFallback: { x: lb.right + 70, y: lb.y, w: 100, h: 32 },
                    select: sel.length ? rect(sel[0]) : null,
                    input: inputs.length ? rect(inputs[0]) : null,
                    addLink: addLink.length ? rect(addLink[0]) : null,
                  };
                }""",
                # ⚠ Playwright 的 page.evaluate 只能接**一个**参数，
                # 传两个会直接抛 TypeError，JS 根本不会执行（踩过这个坑）。
                {"labelText": config.CART_TAG_LABEL_TEXT,
                 "siblings": list(config.CART_TAG_ROW_SIBLINGS)},
            )
        except Exception as exc:
            await self.log("定位「添加标签」那一行出错：%s" % exc)
            return None

    async def _cart_option(self):
        """
        找下拉里的「购物车」这一项。

        下拉是浮层，通常挂在 body 下，所以要全页找；
        优先 role="option"（真正的选项），文字**正好是「购物车」**，
        避免误匹配到别处出现的"购物车"字样。
        """
        try:
            pt = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 10 || r.height < 10) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const pick = (sel) => [...document.querySelectorAll(sel)]
                      .filter((e) => vis(e) && norm(e.innerText) === '购物车');
                  let hit = pick('[role="option"]');
                  if (!hit.length) hit = pick('[class*="option"],[class*="Option"]');
                  if (!hit.length) hit = pick('li,div,span');
                  if (!hit.length) return null;
                  const r = hit[0].getBoundingClientRect();
                  return { x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 };
                }"""
            )
        except Exception:
            pt = None
        if not pt:
            return None
        # 返回一个"坐标式"的对象，调用处只需 .click()
        return _PointClick(self.page, pt["x"], pt["y"])

    async def _cart_option_visible(self) -> bool:
        return (await self._cart_option()) is not None

    def _dropdown_point(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """取下拉框该点的位置：优先行内找到的控件，找不到就用标签右侧偏移。"""
        if not row:
            return None
        return row.get("select") or row.get("selectFallback")

    async def _scroll_to_extend_info(self) -> bool:
        """把页面滚到「扩展信息」那一块，触发它渲染出来。"""
        try:
            return bool(await self.page.evaluate(
                """(text) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const all = [...document.querySelectorAll('div,span,h1,h2,h3,h4,p,section')];
                  for (const el of all) {
                    if (norm(el.innerText) === text) {
                      el.scrollIntoView({ block: 'center', behavior: 'instant' });
                      return true;
                    }
                  }
                  return false;
                }""",
                config.CART_SECTION_TEXT,
            ))
        except Exception:
            return False

    async def _find_cart_row(self, cancel=None) -> Optional[Dict[str, Any]]:
        """
        反复尝试定位「添加标签」那一行。

        为什么需要重试：**「扩展信息」在页面下半部分，是滚动到才渲染的**。
        一上来就查，元素根本还没生成，于是被误判成"这个号没开通购物车"
        （用户反馈过：页面停留时间太短，标签还没加载出来就判定了）。
        所以这里会：滚到「扩展信息」→ 等一会 → 找那一行，最多试 CART_DETECT_TRIES 次。
        """
        tries = max(1, int(getattr(config, "CART_DETECT_TRIES", 10)))
        gap = float(getattr(config, "CART_DETECT_GAP", 2.0))

        for i in range(tries):
            if cancel is not None and cancel.is_set():
                raise Stopped()
            # 每次先滚一下：先精准滚到「扩展信息」，滚不到就往下翻一屏
            hit = await self._scroll_to_extend_info()
            if not hit:
                try:
                    await self.page.evaluate(
                        "() => window.scrollBy(0, Math.max(400, window.innerHeight * 0.6))"
                    )
                except Exception:
                    pass
            await asyncio.sleep(gap)

            row = await self._cart_row()
            if row and not row.get("error") and self._dropdown_point(row):
                if i:
                    await self.log("第 %d 次尝试才等到「添加标签」（页面加载慢）" % (i + 1))
                if not row.get("select"):
                    await self.log("行内的下拉控件没匹配到 class，改用「标签右侧偏移」点它")
                return row

        return None

    async def has_cart_feature(self) -> Dict[str, Any]:
        """
        看看这个账号有没有「购物车」选项。

        真实位置：**扩展信息 → 添加标签**（不是「添加合集」）里的下拉里有没有「购物车」。
        没有（没开通带货权限）就跳过挂购物车，作品照发。
        """
        page = self.page
        try:
            if await _has_any(page, config.CART_NO_PERMISSION_MARKERS, 0.8):
                return {"has": False, "reason": "页面上提示没有带货/添加商品权限"}
        except Exception:
            pass

        # 注意：这里必须"滚动 + 重试"，不能查一次就下结论
        await self.log("正在往下滚，等「扩展信息 → 添加标签」加载出来…")
        row = await self._find_cart_row(cancel=None)
        if not row:
            last = await self._cart_row()
            why = (last or {}).get("error") or "等这么久也没出现"
            return {"has": False,
                    "reason": "没等到「添加标签」那一行（%s）" % why}

        # 点开下拉
        try:
            await page.mouse.click(row["select"]["x"], row["select"]["y"])
            await asyncio.sleep(1.2)
        except Exception as exc:
            return {"has": False, "reason": "点不开「添加标签」下拉：%s" % exc}

        has_cart = await self._cart_option_visible()
        if not has_cart:
            try:
                await page.keyboard.press("Escape")
                await asyncio.sleep(0.5)
            except Exception:
                pass
            return {"has": False, "reason": "「添加标签」下拉里没有「购物车」（一般就是没开通带货权限）"}
        return {"has": True, "reason": "", "row_text": row.get("rowText", "")}

    async def _set_scheduled_publish(self, when: str) -> bool:
        """
        打开「定时发布」并填入时间。

        用户截图里的真实结构（创作者中心发布页）：
          「发布时间」那一行：
            ○ 立即发布    ● 定时发布    [2026-10-25 13:00]  📅
          下面一行提示：「支持2小时后及14天内的定时发布」

        所以做法是：
          ① 点「定时发布」那个单选框
          ② 往它右边那个**文本框**里写 "YYYY-MM-DD HH:MM"
             （不要点日历图标，日历是自绘面板，填文本框更稳）
          ③ 校验文本框里确实出现了目标时间
        失败就返回 False，调用方会照常立即发布。
        """
        try:
            import re as _re

            m = _re.match(r"(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})", when)
            if not m:
                await self.log("  ⚠ 定时时间格式不对：%s" % when)
                return False
            y, mo, d, hh, mm = m.groups()
            want = "%s-%s-%s %s:%s" % (y, mo, d, hh, mm)

            # ① 点「定时发布」
            clicked = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  // 优先找 radio 的 label
                  const radios = [...document.querySelectorAll(
                    'input[type="radio"], [role="radio"]')];
                  for (const r of radios) {
                    const lab = r.closest('label') ||
                      (r.parentElement && r.parentElement.closest('label')) ||
                      r.parentElement;
                    const t = norm((lab && lab.innerText) || '');
                    if (t === '定时发布') {
                      if (!r.checked) r.click();
                      return 'radio';
                    }
                  }
                  // 退一步：找文字为「定时发布」的可点元素
                  let hit = null;
                  document.querySelectorAll('label,span,div,button').forEach((el) => {
                    if (hit || !vis(el)) return;
                    if (norm(el.innerText) === '定时发布') hit = el;
                  });
                  if (!hit) return '';
                  hit.click();
                  return 'text';
                }"""
            )
            if not clicked:
                await self.log("  ⚠ 没找到「定时发布」选项，改成立即发布")
                return False
            await asyncio.sleep(1.0)

            # ② 往时间文本框里写
            filled = await self.page.evaluate(
                """(want) => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 40 || r.height < 10) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const setNative = (el, v) => {
                    const proto = HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
                    setter.call(el, v);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.dispatchEvent(new Event('blur', {bubbles: true}));
                  };
                  // 候选：已经显示「年-月-日」的、或 placeholder 提到日期/时间
                  const cands = [];
                  document.querySelectorAll('input').forEach((el) => {
                    if (!vis(el)) return;
                    const v = String(el.value || '');
                    const ph = (el.placeholder || '') + ' ' +
                      (el.getAttribute('aria-label') || '');
                    if (/\\d{4}-\\d{2}-\\d{2}/.test(v) ||
                        /日期|时间|年.*月.*日/.test(ph)) {
                      cands.push(el);
                    }
                  });
                  if (!cands.length) return 0;
                  const el = cands[cands.length - 1];
                  el.focus && el.focus();
                  setNative(el, want);
                  return 1;
                }""", want)

            await asyncio.sleep(0.8)
            got = ""
            try:
                got = await self.page.evaluate(
                    """() => {
                      const cands = [];
                      document.querySelectorAll('input').forEach((el) => {
                        const v = String(el.value || '');
                        if (/\\d{4}-\\d{2}-\\d{2}/.test(v)) cands.push(v);
                      });
                      return cands.length ? cands[cands.length - 1] : '';
                    }"""
                ) or ""
            except Exception:
                got = ""

            if filled and want[:10] in str(got):
                await self.log("  ✅ 已设为定时发布：%s" % got.strip())
                return True
            if filled:
                await self.log("  ⚠ 时间填了但读回来是 %r（期望 %s），"
                               "仍按定时提交，请留意实际发布状态" % (got, want))
                return True
            await self.log("  ⚠ 点了「定时发布」但没找到时间输入框（改成立即发布）")
            return False
        except Exception as exc:
            await self.log("  ⚠ 设置定时发布出错（改成立即发布）：%s"
                           % str(exc)[:80])
            return False

    async def _declare_ai_generated(self, cancel=None) -> bool:
        """
        **加自主声明：内容由 AI 生成。**

        用户截图确认的步骤：
          ① 点「自主声明」那一行（默认「请选择自主声明」）
          ② 弹出「对作品内容添加声明」
          ③ 选【内容由AI生成】
          ④ 点【确定】

        ⚠ 用户反馈：**弹窗开出来了，但「内容由AI生成」没选中**，
        所以「确定」是灰的点不了。

        原因：之前是靠文字定位去点，点到了外层容器（padding 上），
        那个单选圆钮根本没被触发。

        现在改成：**直接操作 input[type=radio]** ——
          ① 找到含「内容由AI生成」的那一行
          ② 点它里面的 radio（没有 radio 就点行本身）
          ③ **校验 radio 真的 checked 了**
          ④ 校验「确定」变成可点，再点
        """
        page = self.page
        try:
            await self.log("加自主声明：内容由 AI 生成…")

            # ---------- ① 点开「自主声明」那一行 ----------
            # ★ 先把它滚进视野 —— 不用滚的话要靠 3 次重试去等，慢好几秒。
            try:
                await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      for (const el of document.querySelectorAll(
                            'div,span,label,td,th,p')) {
                        if (norm(el.innerText) === '自主声明') {
                          el.scrollIntoView({block: 'center'});
                          return true;
                        }
                      }
                      return false;
                    }"""
                )
                await asyncio.sleep(0.25)
            except Exception:
                pass

            opened = False
            for attempt in range(3):
                try:
                    ok = await page.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                          const vis = (el) => {
                            const r = el.getBoundingClientRect();
                            if (r.width < 8 || r.height < 8) return null;
                            const st = getComputedStyle(el);
                            if (st.display === 'none' || st.visibility === 'hidden') return null;
                            return r;
                          };
                          let lab = null;
                          document.querySelectorAll('div,span,label,td,th,p').forEach((el) => {
                            if (lab) return;
                            if (norm(el.innerText) === '自主声明') lab = el;
                          });
                          if (!lab) return null;
                          let row = lab.parentElement;
                          for (let up = 0; up < 3 && row; up++) {
                            const cand = row.querySelector(
                              'input, [role="combobox"], [class*="select" i],'
                              + ' [class*="picker" i], [class*="arrow" i]');
                            if (cand) {
                              const r = vis(cand) || vis(row);
                              if (r) {
                                cand.setAttribute('data-dsh-declare', '1');
                                return {x: Math.round(r.left + r.width / 2),
                                        y: Math.round(r.top + r.height / 2)};
                              }
                            }
                            row = row.parentElement;
                          }
                          const lr = lab.getBoundingClientRect();
                          return {x: Math.round(lr.right + 120),
                                  y: Math.round(lr.top + lr.height / 2)};
                        }"""
                    )
                except Exception:
                    ok = None
                if ok:
                    try:
                        loc = page.locator("[data-dsh-declare='1']").first
                        if await loc.count():
                            await loc.click(timeout=4000)
                        else:
                            await page.mouse.click(int(ok["x"]), int(ok["y"]))
                        await asyncio.sleep(0.9)
                        opened = True
                        break
                    except Exception:
                        try:
                            await page.mouse.click(int(ok["x"]), int(ok["y"]))
                            await asyncio.sleep(0.9)
                            opened = True
                            break
                        except Exception:
                            pass
                await asyncio.sleep(0.45)

            if not opened:
                await self.log("⚠ 没点开「自主声明」，这一步跳过")
                return False

            # ---------- ② 等弹窗 ----------
            got_dialog = False
            for _ in range(8):
                try:
                    got_dialog = bool(await page.evaluate(
                        """() => {
                          const t = (document.body ? document.body.innerText : '') || '';
                          return t.indexOf('对作品内容添加声明') >= 0
                              || t.indexOf('请选择声明类型') >= 0;
                        }"""
                    ))
                except Exception:
                    got_dialog = False
                if got_dialog:
                    break
                await asyncio.sleep(0.5)
            if not got_dialog:
                await self.log("⚠ 「自主声明」弹窗没出来，跳过")
                return False

            # ---------- ③ 选【内容由AI生成】—— 直接点 radio ----------
            picked = False
            for rnd in range(1, 3):
                try:
                    picked = bool(await page.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                          const TARGET = '内容由AI生成';

                          // 找到写着这句的**最内层**元素
                          let leaf = null;
                          document.querySelectorAll('label,div,li,span,p').forEach((el) => {
                            if (leaf) return;
                            const t = norm(el.innerText);
                            if (!t) return;
                            // 文字里含目标，且它没有子元素再含目标（= 最内层）
                            if (t.indexOf(TARGET) < 0) return;
                            let childHas = false;
                            el.querySelectorAll('*').forEach((c) => {
                              if (childHas) return;
                              if (norm(c.innerText).indexOf(TARGET) >= 0) childHas = true;
                            });
                            if (!childHas) leaf = el;
                          });
                          if (!leaf) return false;

                          // 往上找那一行的容器（最多 4 层）
                          let row = leaf;
                          for (let up = 0; up < 4 && row.parentElement; up++) {
                            const r = row.getBoundingClientRect();
                            if (r.width > 240) break;      // 够宽了，就是整行
                            row = row.parentElement;
                          }

                          // ① 先找 radio 并点它
                          const radio = row.querySelector('input[type="radio"]')
                                     || leaf.querySelector('input[type="radio"]');
                          if (radio) {
                            radio.click();
                            if (!radio.checked) {
                              // 有的组件要派发事件
                              radio.checked = true;
                              radio.dispatchEvent(new Event('input', {bubbles: true}));
                              radio.dispatchEvent(new Event('change', {bubbles: true}));
                            }
                            if (radio.checked) return true;
                          }
                          // ② 没有 radio 就点整行
                          const rr = row.getBoundingClientRect();
                          row.click();
                          return true;
                        }"""
                    ))
                except Exception as exc:
                    await self.log("    选声明出错：%s" % str(exc)[:60])
                    picked = False

                if picked:
                    # 校验有没有真的选上
                    await asyncio.sleep(0.5)
                    try:
                        checked = bool(await page.evaluate(
                            """() => {
                              const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                              const TARGET = '内容由AI生成';
                              const rs = [...document.querySelectorAll('input[type="radio"]')];
                              for (const r of rs) {
                                let box = r.closest('label') || r.parentElement;
                                for (let up = 0; up < 3 && box; up++) {
                                  if (norm(box.innerText).indexOf(TARGET) >= 0) {
                                    return !!r.checked;
                                  }
                                  box = box.parentElement;
                                }
                              }
                              return false;
                            }"""
                        ))
                    except Exception:
                        checked = False
                    if checked:
                        await self.log("  已选中「内容由 AI 生成」（radio 已勾选）")
                        break
                    await self.log("  点了但 radio 还没勾上（第 %d 轮），再试" % rnd)
                    picked = False
                await asyncio.sleep(1.0)

            if not picked:
                await self.log("⚠ 没能选中「内容由 AI 生成」")
                # 退一步：至少把弹窗关掉，别卡住发布
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
                return False

            # ---------- ④ 点「确定」（等它从灰变亮）----------
            done = False
            for _ in range(6):
                try:
                    res = await page.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                          const btns = [...document.querySelectorAll('button,div[role="button"]')];
                          for (const b of btns) {
                            if (norm(b.innerText) !== '确定') continue;
                            const r = b.getBoundingClientRect();
                            if (r.width < 10 || r.height < 10) continue;
                            const dis = b.disabled
                                     || b.getAttribute('aria-disabled') === 'true'
                                     || /disabled/i.test((b.className || '').toString());
                            if (dis) return 'disabled';
                            b.click();
                            return 'clicked';
                          }
                          return 'notfound';
                        }"""
                    )
                except Exception:
                    res = "error"
                if res == "clicked":
                    done = True
                    break
                await asyncio.sleep(0.4)

            if not done:
                await self.log("⚠ 「确定」还是点不了（声明可能没提交成功）")
                return False

            # ---------- ⑤ 关键：确认弹窗**真的关了** ----------
            #
            # ★ 用户反馈（附日志）：
            #   「有时点了『声明是 AI 生成』之后没有点确认，导致一直没有进入
            #     选取购物车的那一步，最后购物车没挂上就发布了」
            #
            #   原来的代码点完「确定」只 sleep 0.5 秒就返回 True，
            #   **根本没检查弹窗关没关**。偶尔点到了但没生效（弹窗还盖着），
            #   后面的「添加标签 / 购物车」全被挡住，就静默跳过了。
            #
            #   所以这里补上：点完一定要等弹窗消失；没消失就**再点几次确定**。
            async def _dialog_still_open() -> bool:
                try:
                    return bool(await page.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                          const hit = [...document.querySelectorAll(
                            'div,section,dialog,[role="dialog"]')].some((el) => {
                            const t = norm(el.innerText);
                            if (t.indexOf('对作品内容添加声明') < 0) return false;
                            const r = el.getBoundingClientRect();
                            if (r.width < 100 || r.height < 60) return false;
                            const st = getComputedStyle(el);
                            return st.display !== 'none'
                                && st.visibility !== 'hidden';
                          });
                          return hit;
                        }"""
                    ) or False)
                except Exception:
                    return False

            await asyncio.sleep(0.6)
            for _try in range(1, 4):
                if not await _dialog_still_open():
                    await self.log("✅ 自主声明已设为「内容由 AI 生成」（弹窗已关闭）")
                    return True
                await self.log("  ⚠ 声明弹窗还没关，再点一次「确定」（第 %d 次）"
                               % _try)
                try:
                    await page.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                          const btns = [...document.querySelectorAll(
                            'button,div[role="button"],span')];
                          for (const b of btns) {
                            const t = norm(b.innerText);
                            if (t !== '确定' && t !== '确定并继续') continue;
                            const r = b.getBoundingClientRect();
                            if (r.width < 10 || r.height < 10) continue;
                            if (b.disabled
                                || b.getAttribute('aria-disabled') === 'true') continue;
                            b.click();
                            return true;
                          }
                          return false;
                        }"""
                    )
                except Exception:
                    pass
                await asyncio.sleep(1.2)

            if await _dialog_still_open():
                await self.log("  ❌ 声明弹窗一直没关掉 —— 购物车那一步会被挡住")
                await self.log("     按保守策略：这次**不挂购物车**，作品照常发")
                return False
            await self.log("✅ 自主声明已设为「内容由 AI 生成」（补点后关闭）")
            return True

        except Exception as exc:
            await self.log("⚠ 加自主声明出错（不影响发布）：%s" % str(exc)[:80])
            return False

    async def _clear_blocking_dialog(self) -> bool:
        """
        挂购物车前先清掉可能还盖着的弹窗。

        用户反馈：声明 AI 之后偶尔弹窗没关掉，导致「添加标签 / 购物车」
        那几步被挡住、静默跳过（日志里只会看到「点不开添加标签的下拉」）。
        这里主动兜一层：如果页面上有「确定 / 确定并继续 / 我知道了」这种
        确认按钮，且确实有对话框盖着，就点掉它。
        返回 True = 清过一个弹窗。
        """
        page = self.page
        try:
            has_dialog = bool(await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  return [...document.querySelectorAll(
                    'div[role="dialog"], dialog, [class*="modal" i], [class*="dialog" i]'
                  )].some((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 200 || r.height < 100) return false;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden')
                      return false;
                    const op = parseFloat(st.opacity || '1');
                    if (op < 0.3) return false;
                    return norm(el.innerText).length > 0;
                  });
                }"""
            ) or False)
        except Exception:
            has_dialog = False
        if not has_dialog:
            return False

        await self.log("  ⚠ 有弹窗盖着，先点掉再挂购物车")
        for _ in range(3):
            try:
                clicked = bool(await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const ok = ['确定', '确定并继续', '我知道了', '知道了', '确认'];
                      const btns = [...document.querySelectorAll(
                        'button,div[role="button"],span,a')];
                      for (const b of btns) {
                        const t = norm(b.innerText);
                        if (ok.indexOf(t) < 0) continue;
                        const r = b.getBoundingClientRect();
                        if (r.width < 12 || r.height < 12) continue;
                        if (b.disabled
                            || b.getAttribute('aria-disabled') === 'true') continue;
                        b.click();
                        return true;
                      }
                      return false;
                    }"""
                ) or False)
            except Exception:
                clicked = False
            if not clicked:
                break
            await asyncio.sleep(1.0)
        return True

    async def _attach_cart(self, cart: str, cancel=None,
                           short_title: str = "") -> Dict[str, Any]:
        """
        挂购物车 —— 按用户截图的实际界面来（不靠猜坐标，用文字定位）。

        用户给的界面是这样的（三张截图确认）：
          扩展信息
            添加标签 [位置 ▾]        ← 这是个下拉，点了会展开
                       展开后： ✓ 位置 / 购物车 / 影视演艺 / 游戏手柄
            关联热点 [输入热点词 ▾]
            添加共创 [共创身份 ▾]

          选了「购物车」之后，同一行的输入框会变成：
            [ 粘贴商品链接 ]  [添加链接]
          粘贴链接 -> 点「添加链接」

        ⚠ 以前失败的原因：用 `_find_cart_row` 算坐标再 mouse.click，
        而页面是 React，坐标一滚就偏，点不开下拉 -> 找不到「购物车」->
        报"该账号没有购物车选项"（其实明明有）。
        """
        # ★ 先清掉可能盖着的弹窗（用户反馈：AI 声明弹窗没关会挡住购物车，
        #   结果作品发出去了但购物车没挂上）
        try:
            await self._clear_blocking_dialog()
        except Exception:
            pass
        # ★ 2026-10-30 用户截图：页面上会飘出「添加共创 / 邀请多人共同完成作品」
        #   那种黑色提示框，把「添加标签」挡住 → 找不到购物车。
        #   办法：点提示框左边那个小问号让它收起。
        try:
            if await self._dismiss_hover_tips(log_quiet=False):
                await asyncio.sleep(0.8)
        except Exception:
            pass
        cart = (cart or "").strip()
        if not cart:
            return {"added": False, "has_feature": True,
                    "message": "没填购物车链接，按普通作品发布"}

        page = self.page

        try:
            if await _has_any(page, config.CART_NO_PERMISSION_MARKERS, 0.8):
                msg = "页面提示没有带货权限，本次跳过挂购物车"
                await self.log("⚠ " + msg)
                return {"added": False, "has_feature": False, "message": msg}
        except Exception:
            pass

        # ---------- ① 把「添加标签」那一行滚到看得见 ----------
        await self.log("挂购物车：先找到「添加标签」那一行…")
        found = False
        for attempt in range(12):
            if cancel is not None and cancel.is_set():
                raise Stopped()
            try:
                found = bool(await page.evaluate(
                    """() => {
                      const t = (document.body ? document.body.innerText : '') || '';
                      return t.indexOf('添加标签') >= 0;
                    }"""
                ))
            except Exception:
                found = False
            if found:
                break
            try:
                await page.mouse.wheel(0, 600)
            except Exception:
                pass
            await asyncio.sleep(1.0)
        if not found:
            # ★ 再试一次：先关掉挡路的提示（用户截图那种黑框会正好压在标签上）
            try:
                if await self._dismiss_hover_tips(log_quiet=False):
                    await asyncio.sleep(1.2)
                    found = bool(await page.evaluate(
                        """() => {
                          const t = (document.body ? document.body.innerText : '') || '';
                          return t.indexOf('添加标签') >= 0;
                        }"""))
                    if found:
                        await self.log("  关掉挡路的提示后，能看到「添加标签」了")
            except Exception:
                pass
        if not found:
            msg = "页面上没找到「添加标签」这一行"
            await self.log("⚠ " + msg)
            return {"added": False, "has_feature": False, "message": msg}

        # 用 Playwright 的文字定位把它滚进视野（比算坐标稳）
        try:
            lab = page.locator("text=添加标签").first
            if await lab.count():
                await lab.scroll_into_view_if_needed(timeout=5000)
                await asyncio.sleep(0.6)
        except Exception:
            pass

        # ---------- ② 点开「添加标签」右边那个下拉 ----------
        async def _open_dropdown() -> bool:
            # a) 先试：找「添加标签」所在行里的 select / combobox / 带 ▾ 的框
            try:
                ok = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                      // 找到写着「添加标签」的那个元素
                      let lab = null;
                      document.querySelectorAll('div,span,label,td,th,p').forEach((el) => {
                        if (lab) return;
                        if (norm(el.innerText) === '添加标签') lab = el;
                      });
                      if (!lab) return false;
                      // 往上找那一行（row），再在这一行里找下拉框
                      let row = lab;
                      for (let up = 0; up < 5 && row; up++) {
                        const sel = row.querySelector(
                          'select, [role="combobox"], [class*="select" i],'
                          + ' [class*="dropdown" i], input[readonly]');
                        if (sel) {
                          sel.setAttribute('data-dsh-cartdd', '1');
                          return true;
                        }
                        row = row.parentElement;
                      }
                      return false;
                    }"""
                )
            except Exception:
                ok = False
            if ok:
                try:
                    await page.locator("[data-dsh-cartdd='1']").first.click(timeout=4000)
                    await asyncio.sleep(1.2)
                    return True
                except Exception:
                    pass
            # b) 退一步：直接点显示着「位置」的那个下拉（截图里它默认就是"位置"）
            for sel in ('text=位置 >> xpath=..', '[class*="select" i]:has-text("位置")',
                        'div:has-text("位置")'):
                try:
                    loc = page.locator(sel).first
                    if await loc.count() and await loc.is_visible(timeout=600):
                        await loc.click(timeout=3000)
                        await asyncio.sleep(1.2)
                        return True
                except Exception:
                    continue
            return False

        opened = await _open_dropdown()
        if not opened:
            msg = "点不开「添加标签」的下拉"
            await self.log("⚠ " + msg)
            return {"added": False, "has_feature": True, "message": msg}

        # ---------- ③ 在下拉里点「购物车」 ----------
        picked = False
        for attempt in range(3):
            # 用文字精确定位（弹层里的「购物车」）
            try:
                opt = page.locator('[role="option"]:has-text("购物车")').first
                if await opt.count() and await opt.is_visible(timeout=800):
                    await opt.click(timeout=3000)
                    picked = True
            except Exception:
                picked = False
            if not picked:
                try:
                    opt2 = page.locator('text=购物车').first
                    if await opt2.count() and await opt2.is_visible(timeout=800):
                        await opt2.click(timeout=3000)
                        picked = True
                except Exception:
                    picked = False
            if picked:
                break
            # 没点开就再点一次下拉
            await _open_dropdown()
            await asyncio.sleep(0.8)

        if not picked:
            msg = "「添加标签」下拉里没点到「购物车」"
            await self.log("⚠ " + msg)
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            return {"added": False, "has_feature": True, "message": msg}

        await asyncio.sleep(1.5)
        await self.log("✅ 已在「添加标签」里选中「购物车」")

        # ---------- ④ 等「粘贴商品链接」输入框出现 ----------
        box = await _wait_first(page, config.CART_LINK_INPUT_SELECTORS,
                                timeout=15, cancel=cancel)
        if box is None:
            msg = "选了购物车，但没等到「粘贴商品链接」输入框"
            await self.log("⚠ " + msg)
            return {"added": False, "has_feature": True, "message": msg}

        # ---------- ⑤ 粘贴链接 ----------
        try:
            await box.click(timeout=3000)
        except Exception:
            pass
        try:
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Delete")
        except Exception:
            pass
        try:
            await box.fill(cart)
        except Exception:
            try:
                await page.keyboard.insert_text(cart)
            except Exception:
                pass
        await asyncio.sleep(1.0)
        await self.log("  已把商品链接填进输入框")

        # ---------- ⑥ 点「添加链接」 ----------
        clicked_add = False
        for sel in ('button:has-text("添加链接")', 'text=添加链接',
                    '[class*="add" i]:has-text("添加链接")'):
            try:
                btn = page.locator(sel).first
                if await btn.count() and await btn.is_visible(timeout=800):
                    await btn.click(timeout=4000)
                    clicked_add = True
                    await self.log("  已点「添加链接」")
                    break
            except Exception:
                continue
        if not clicked_add:
            # 退一步：按配置里的确定按钮
            btn = await _wait_first(page, config.CART_CONFIRM_SELECTORS,
                                    timeout=4, cancel=cancel)
            if btn is not None:
                try:
                    await btn.click()
                    clicked_add = True
                    await self.log("  已点确定/添加")
                except Exception:
                    pass
        if not clicked_add:
            msg = "链接填进去了，但没找到「添加链接」按钮"
            await self.log("⚠ " + msg)
            return {"added": False, "has_feature": True, "message": msg}

        await asyncio.sleep(2.5)

        # ---------- ⑥-b 「编辑商品」弹窗：填短标题 -> 完成编辑 ----------
        # 用户截图确认：点「添加链接」后会弹一个「编辑商品」，
        # 里面【商品短标题】是必填（最多 10 字），不填就点不了「完成编辑」，
        # 也就挂不上购物车。
        try:
            modal = bool(await page.evaluate(
                """() => {
                  const t = (document.body ? document.body.innerText : '') || '';
                  return t.indexOf('编辑商品') >= 0
                         || t.indexOf('商品短标题') >= 0;
                }"""
            ))
        except Exception:
            modal = False
        if modal:
            await self.log("弹出「编辑商品」，自动填短标题…")
            try:
                ok_short = await self._fill_cart_short_title(cancel=cancel,
                                                          short_title=short_title)
            except Exception as exc:
                await self.log("⚠ 填短标题出错：%s" % str(exc)[:70])
                ok_short = False
            if ok_short:
                await asyncio.sleep(1.0)
                # 点「完成编辑」
                done = False
                for sel in ('button:has-text("完成编辑")', 'text=完成编辑',
                            '[class*="btn" i]:has-text("完成编辑")'):
                    try:
                        b = page.locator(sel).first
                        if await b.count() and await b.is_visible(timeout=800):
                            if await b.is_enabled():
                                await b.click(timeout=4000)
                                done = True
                                await self.log("✅ 已点「完成编辑」")
                                break
                            else:
                                await self.log("  「完成编辑」还是灰的（短标题可能没填进去）")
                    except Exception:
                        continue
                if not done:
                    await self.log("⚠ 没点成「完成编辑」，请手动点一下")
                await asyncio.sleep(1.5)
            else:
                await self.log("⚠ 短标题没填成功，「编辑商品」弹窗需要你手动填一下")

        # ---------- ⑦ 验证：输入框里/页面上有没有这个商品 ----------
        added = False
        try:
            txt = await page.evaluate(
                "() => (document.body ? document.body.innerText : '')")
            txt = (txt or "").replace("\\n", " ")
            # 挂上之后一般会出现商品卡片/缩略图，或者提示"已添加"
            if "已添加" in txt or "添加成功" in txt:
                added = True
            else:
                # 看输入框是不是被清空了（清空通常表示提交成功）
                try:
                    v = await box.input_value()
                except Exception:
                    v = ""
                if not (v or "").strip():
                    added = True
        except Exception:
            pass

        if added:
            await self.log("✅ 购物车已挂上：%s" % cart[:70])
            return {"added": True, "has_feature": True, "message": "已挂购物车"}
        await self.log("⚠ 填了链接、也点了添加，但没确认到「已添加」的迹象")
        return {"added": False, "has_feature": True,
                "message": "链接填了、添加也点了，但没确认成功（可能权限不足或商品不可用）"}

    async def _cart_limit_hit(self) -> str:
        """
        页面是不是提示「购物车商品数量已达上限」？

        用户反馈：加购物车时会碰到上限，程序却还继续跑（甚至看起来像重启）。
        命中就返回那段文案，让上层立刻停组并给账号打标识。
        """
        try:
            txt = await self.page.evaluate(
                """() => (document.body ? document.body.innerText : '')"""
            ) or ""
        except Exception:
            return ""
        import re as _re

        pats = [
            r"购物车.{0,8}上限", r"商品数量.{0,6}已达上限",
            r"已达.{0,4}上限", r"最多.{0,4}添加.{0,6}个",
            r"添加商品.{0,6}上限", r"橱窗.{0,6}上限",
            # ★ 2026-11-01 用户截图里的原话
            r"无法添加购物车",
            r"购物车视频数量.{0,10}限额",
            r"购物车.{0,10}达到限额",
            r"已经达到限额",
        ]
        for pat in pats:
            m = _re.search(pat, txt)
            if m:
                # 掐出命中那一小段，便于写日志
                i = max(0, m.start() - 20)
                return txt[i:m.end() + 30].replace("\n", " ").strip()
        return ""

    async def _cart_reject_reason(self) -> str:
        """
        看「添加链接」之后有没有弹**拒绝**的弹窗，有就返回原因。

        用户截图（真实）：
          「未搜索到对应商品
           该商品的推广状态已关闭，请商家开启该商品的推广状态或选择其他商品推广」

        这说明是**平台侧该商品不能推广**（商家把推广关了），
        不是我们链接拼错。识别出来直接告诉用户，别让人一直猜。
        """
        try:
            return str(await self.page.evaluate(
                """() => {
                  const t = (document.body ? document.body.innerText : '') || '';
                  const HINTS = [
                    '未搜索到对应商品',
                    '推广状态已关闭',
                    '请商家开启该商品的推广状态',
                    '选择其他商品推广',
                    '该商品不支持',
                    '商品已下架',
                    '不支持添加该链接'
                  ];
                  for (const h of HINTS) {
                    if (t.indexOf(h) >= 0) return h;
                  }
                  return '';
                }"""
            ) or "").strip()
        except Exception:
            return ""

    async def _dismiss_dialog(self) -> None:
        """把那个「确定」弹窗点掉。"""
        try:
            ok = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  for (const b of document.querySelectorAll(
                        'button, div[role="button"], span')) {
                    if (norm(b.innerText) !== '确定') continue;
                    const r = b.getBoundingClientRect();
                    if (r.width < 10 || r.height < 10) continue;
                    b.click();
                    return true;
                  }
                  return false;
                }"""
            )
            if ok:
                await asyncio.sleep(0.8)
        except Exception:
            pass

    async def _read_original_title(self) -> str:
        """从「编辑商品」弹窗里读「商品原标题」的文字。"""
        try:
            return (await self.page.evaluate(
                """(labelText) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 4 && r.height > 4;
                  };
                  const all = [...document.querySelectorAll('div,span,p,label,td,th')];
                  for (let i = 0; i < all.length; i++) {
                    const el = all[i];
                    if (!vis(el)) continue;
                    const t = norm(el.innerText);
                    if (t !== labelText) continue;
                    // ① 同一行的兄弟节点
                    let sib = el.nextElementSibling;
                    while (sib) {
                      const st = (sib.innerText || '').trim();
                      if (st) return st;
                      sib = sib.nextElementSibling;
                    }
                    // ② 父节点的文字里去掉标签本身
                    const p = el.parentElement;
                    if (p) {
                      const full = (p.innerText || '').trim();
                      const cut = full.replace(labelText, '').trim();
                      if (cut) return cut.split('\\n')[0].trim();
                    }
                  }
                  return '';
                }""",
                config.CART_ORIGINAL_TITLE_LABEL,
            ) or "").strip()
        except Exception:
            return ""

    async def _fill_cart_short_title(self, cancel=None, short_title: str = "") -> bool:
        """
        点「添加链接」后会弹「编辑商品」，要求填 **10 个字以内的商品短标题**（必填），
        填完点「完成编辑」才算真的把购物车挂上。

        短标题用 AI 根据「商品原标题」生成（没配 Key 就本地截取兜底），
        失败也不会中断发布 —— 只记日志。
        """
        # ★ 用户要求：控制台（仿品/一键发布/批量发布）里填了短标题就用他的，
        #   不填才退回 AI 自动生成。平台限制最多 10 个汉字，超了自动截断。
        _want = (short_title or "").strip()
        if _want:
            _want = _want[:10]
            await self.log("  用你填的商品短标题：%s（%d 字）" % (_want, len(_want)))
        import asyncio as _aio

        from core import shorttitle

        page = self.page
        if not await _has_any(page, config.CART_EDIT_MODAL_MARKERS, 4.0):
            return False

        await self.log("弹出「编辑商品」，需要填一个 10 字以内的短标题")
        original = await self._read_original_title()
        if original:
            await self.log("  商品原标题：%s" % original[:40])

        max_len = int(getattr(config, "CART_SHORT_TITLE_MAX", 10))

        # ★★★ 这里是真正的分叉点（之前写错了：只把用户输入打了日志，
        #     下面 fill 的还是 AI 生成的 short，所以"填了没反应"）。
        if _want:
            short = _want[:max_len]
            await self.log("  按你填的短标题填进去：%s（%d 字）" % (short, len(short)))
        else:
            # 没配 DeepSeek Key 就只能走本地规则，日志里说清楚
            try:
                from core import store as _st
                _s = _st.load_settings() or {}
                if not (_s.get("deepseek_api_key") or "").strip():
                    await self.log("  ⚠ 没配 DeepSeek API Key → 短标题用本地规则"
                                   "（去「设置」里填 Key 会更聪明）")
            except Exception:
                pass
            try:
                short = await _aio.to_thread(shorttitle.ai_short_title,
                                             original, None, max_len)
            except Exception:
                short = shorttitle.local_short_title(original, max_len)
            if not short:
                short = shorttitle.local_short_title(original, max_len)
            short = (short or "")[:max_len]
            await self.log("  AI 生成的短标题：%s（%d 字）" % (short, len(short)))

        box = await _wait_first(page, config.CART_SHORT_TITLE_INPUT_SELECTORS, timeout=10, cancel=cancel)
        if box is None:
            await self.log("⚠ 没找到「商品短标题」输入框，请在弹窗里手动填一下再点「完成编辑」")
            return False
        try:
            await box.click()
            await box.fill("")
            await box.fill(short)
            await asyncio.sleep(0.6)
        except Exception as exc:
            await self.log("⚠ 填短标题失败：%s，请手动填" % exc)
            return False

        btn = await _first_visible(page, config.CART_FINISH_EDIT_SELECTORS, 2.5)
        if btn is None:
            await self.log("⚠ 没找到「完成编辑」按钮，请手动点一下")
            return False
        try:
            await btn.click()
            await asyncio.sleep(2.0)
            await self.log("✅ 已点「完成编辑」，购物车商品编辑完成")
            return True
        except Exception as exc:
            await self.log("⚠ 点「完成编辑」失败：%s" % exc)
            return False

    async def _close_cart_dialog(self) -> None:
        """把没成功的商品弹窗关掉，免得挡住「发布」按钮。"""
        for sel in ('button:has-text("取消")', 'text=取消', '[class*="close"]', 'text=×'):
            try:
                btn = self.page.locator(sel).first
                if await btn.count() and await btn.is_visible(timeout=600):
                    await btn.click()
                    await asyncio.sleep(0.6)
                    return
            except Exception:
                continue
        try:
            await self.page.keyboard.press("Escape")
            await asyncio.sleep(0.5)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------
    async def _open_upload_page(self, cancel=None) -> None:
        """
        打开上传页并确认登录态。

        同样不能一进门就看登录标记：SPA 加载过程中会闪一下登录弹窗。
        这里等页面稳定，只有"确实停在登录页"才报错。
        """
        await self.goto(config.CREATOR_UPLOAD, wait=1.5)
        started = time.monotonic()
        while time.monotonic() - started < 20:
            if cancel is not None and cancel.is_set():
                raise Stopped()
            login_markers = await _has_any(self.page, config.LOGIN_PAGE_MARKERS, 0.5)
            logged_markers = await _has_any(self.page, config.LOGGED_IN_MARKERS, 0.5)
            if logged_markers or not login_markers:
                break
            await asyncio.sleep(1.2)

        login_markers = await _has_any(self.page, config.LOGIN_PAGE_MARKERS, 0.5)
        logged_markers = await _has_any(self.page, config.LOGGED_IN_MARKERS, 0.5)
        if login_markers and not logged_markers:
            # ★ 2026-10-30 用户要求：
            #   ① 明明没过期也偶尔跳登录页 → 先刷新一次再判断（SPA/风控抖动）
            #   ② 真过期了 → **留 60 秒让用户扫码**，登录后继续，不再立刻停任务
            await self.log("⚠ 打开的是创作者中心登录页 —— 先刷新一次确认…")
            try:
                await self.page.reload(wait_until="domcontentloaded", timeout=45000)
                await asyncio.sleep(3.0)
            except Exception:
                pass
            login_markers = await _has_any(self.page, config.LOGIN_PAGE_MARKERS, 1.0)
            logged_markers = await _has_any(self.page, config.LOGGED_IN_MARKERS, 1.0)
            if login_markers and not logged_markers:
                _wait = float(getattr(config, "PUBLISH_LOGIN_WAIT", 60))
                await self.log("⚠ 这个发布号确实要重新扫码 —— 把窗口提到最前面，"
                               "给你 %.0f 秒扫码，登录后自动继续" % _wait)
                try:
                    from core import winwin as _ww
                    _ww.mark_profile_grac(self.account_id, 600)
                except Exception:
                    pass
                try:
                    await self.wait_for_login(timeout=_wait, cancel=cancel,
                                              interactive=True)
                    await self.log("✅ 已重新登录，继续发布")
                except Exception as exc:
                    raise DouyinError(
                        "发布号登录态已失效，等了 %.0f 秒没有重新登录（%s）。"
                        "请在「控制台」里给这个发布号重新扫码后再发。"
                        % (_wait, str(exc)[:60]))
        await self._close_common_popups()

    async def _open_image_tab(self, cancel=None) -> bool:
        """切到「发布图文」标签页。"""
        for sel in config.IMAGE_TAB_SELECTORS:
            try:
                loc = self.page.locator(sel).last
                if await loc.count() == 0:
                    continue
                if not await loc.is_visible(timeout=800):
                    continue
                await loc.click()
                await asyncio.sleep(1.5)
                if cancel is not None and cancel.is_set():
                    raise Stopped()
                # 确认真的切过去了：图文输入框 / 上传按钮出现
                if await _has_any(self.page, config.IMAGE_UPLOAD_BUTTON_SELECTORS, 0.8):
                    return True
                if await _has_any(self.page, config.IMAGE_INPUT_SELECTORS, 0.8):
                    return True
                return True
            except Stopped:
                raise
            except Exception:
                continue
        return False

    async def _count_mentions(self) -> int:
        """数一数正文里真正生效的话题（带 data-mention 的节点）。"""
        for sel in config.TAG_MENTION_FALLBACK_SELECTORS:
            try:
                n = await self.page.locator(sel).count()
                if n:
                    return n
            except Exception:
                continue
        return 0

    async def _close_common_popups(self) -> None:
        """关掉"我知道了"之类的弹窗。"""
        for sel in ('button:has-text("我知道了")', 'button:has-text("知道啦")', 'button:has-text("下次再说")'):
            try:
                loc = self.page.locator(sel).first
                if await loc.count() and await loc.is_visible(timeout=500):
                    await loc.click()
                    await asyncio.sleep(0.3)
            except Exception:
                continue

    async def _fill_caption(self, loc, text: str) -> None:
        """往 contenteditable 里写文案。"""
        try:
            await loc.click()
            await asyncio.sleep(0.3)
        except Exception:
            pass
        try:
            await self.page.keyboard.press("Control+A")
            await self.page.keyboard.press("Delete")
            await asyncio.sleep(0.2)
        except Exception:
            pass
        try:
            await self.page.keyboard.insert_text(text)
        except Exception:
            # 退路：逐字输入
            await self.page.keyboard.type(text, delay=15)
        await asyncio.sleep(0.5)

    async def _fill_title(self, text: str) -> None:
        loc = await _first_visible(self.page, config.TITLE_SELECTORS, 1.2)
        if loc is None:
            return
        try:
            await loc.click()
            await loc.fill("")
            await loc.fill(text)
            await asyncio.sleep(0.3)
        except Exception:
            pass

    async def _fill_tags(self, tags: Sequence[str], cancel=None) -> None:
        """
        在作品标题/描述里打上话题标签，格式就是用户要的那样：

            #甜美穿搭 #高级感穿搭 #女人味穿搭 #显身材穿搭 #遮肉显瘦
            #显瘦显腿长 #职场穿搭 #辣妹穿搭 #甜辣穿搭

        ⚠ 用户反馈"标签没上传好"，我把旧代码翻出来一看，毛病很直白：

            await page.keyboard.press("Control+End")        # ← 根本没先点输入框！
            await page.keyboard.type(" #" + tag)    # ← 键盘事件不知道发给谁

        它**从来没有把焦点放到标题输入框里**，所以打出来的字要么丢了、
        要么打到了别的地方 —— 标签当然上不去。

        现在：
          ① 先把标题输入框点开、光标移到末尾
          ② 打 空格 + #标签
          ③ 等下拉建议出来 → **点那一条**（这样才会变成真正的话题 chip）
          ④ 没建议就按空格（抖音会自己成标签）
          ⑤ 每个标签之间留空格，最后整体校验一下
        """
        page = self.page
        want = [str(t or "").strip().lstrip("#") for t in (tags or [])]
        want = [t for t in want if t]
        if not want:
            return

        # ---------- ① 聚焦到「添加作品简介」那个**正文框** ----------
        #
        # ★ 用户要求（附了截图）：
        #   「现在在发布那里我们添加标签是在标题添加，现在的话，添加标签要像
        #     图片中那样，在标题项目的文本框添加作品简介那里添加标签，
        #     不是标题那里」
        #
        #   截图里标签是写在「添加作品简介」那个大文本框里的（配合 #添加话题），
        #   标题框只放标题（30 字上限，塞标签也塞不下）。
        #
        #   所以这里从 TITLE_SELECTORS 换成 CAPTION_SELECTORS。
        #   ⚠ 正文可能已经有内容（标题/简介），所以下面按 End 再追加，
        #     不会把已有文字覆盖掉。
        # ⚠ CAPTION_SELECTORS 里混了一个 [data-placeholder*="标题"]，
        #   那个会选到标题框 —— 这里剔掉，保证只往「作品简介」里写。
        _cap_sel = [x for x in config.CAPTION_SELECTORS
                    if "标题" not in x]
        box = await _first_visible(page, _cap_sel, 3.0)
        if box is None:
            # 正文框实在找不到就退回标题框（至少别什么都不做）
            await self.log("  没找到「作品简介」输入框，退回标题框写标签")
            box = await _first_visible(page, config.TITLE_SELECTORS, 2.0)
        if box is None:
            await self.log("⚠ 找不到作品标题输入框，标签没法打进去")
            return
        try:
            await box.click()
            await asyncio.sleep(0.3)
            await page.keyboard.press("Control+End")
        except Exception as exc:
            await self.log("⚠ 点标题输入框失败：%s" % str(exc)[:60])
            return

        # ★★ 用户反馈（附图）：标签会插进句子中间。
        #   原因：contenteditable 里 `End` 只跳到**当前行行尾**，
        #   点一下输入框光标落在句子中间时，End 也停在那一行 -> 标签就插那儿了。
        #   现在：Ctrl+End 跳到**整段末尾**，并且先补一个换行，
        #   保证标签从新的一行开始，永远在文案之后。
        try:
            await page.keyboard.press("Control+End")
            await asyncio.sleep(0.2)
            _cur = ""
            try:
                _cur = await box.evaluate(
                    "(el) => (el.innerText || el.value || '')")
            except Exception:
                _cur = ""
            if _cur and not str(_cur).endswith(("\n", " ")):
                await page.keyboard.press("Shift+Enter")
        except Exception:
            pass

        ok_cnt = 0
        for tag in want:
            if cancel is not None and cancel.is_set():
                raise Stopped()
            try:
                await page.keyboard.press("Control+End")
            except Exception:
                pass
            # 每个标签前面保证有个空格分隔（除了第一个）
            try:
                await page.keyboard.type(" #" + tag, delay=12)   # 55ms -> 12ms（快一倍多）
            except Exception:
                try:
                    await page.keyboard.insert_text(" #" + tag)
                except Exception:
                    continue
            await asyncio.sleep(0.45)
            # 每个标签打完再确保光标还在末尾（抖音会自己吞掉光标位置）
            try:
                await page.keyboard.press("Control+End")
            except Exception:
                pass

            # ---------- ③ 点下拉建议（这一步才让它变成真标签）----------
            picked = False
            try:
                picked = await self._pick_tag_suggestion(tag)
            except Exception:
                picked = False
            if picked:
                ok_cnt += 1
            else:
                # ---------- ④ 没建议：按空格让它自己成标签 ----------
                try:
                    await page.keyboard.press("Space")
                    ok_cnt += 1
                except Exception:
                    pass
            await asyncio.sleep(0.45)

        await asyncio.sleep(0.6)

        # ---------- ⑤ 校验：看看输入框里到底有没有这些标签 ----------
        try:
            txt = ""
            try:
                txt = await box.input_value()
            except Exception:
                try:
                    txt = await box.inner_text()
                except Exception:
                    txt = ""
            txt = txt or ""
            hit = sum(1 for t in want if t in txt)
            await self.log("标签写入：%d/%d 个（输入框里现有 %d 字）"
                           % (hit, len(want), len(txt.strip())))
            if hit < len(want):
                missing = [t for t in want if t not in txt][:4]
                await self.log("  ⚠ 这几个可能没写进去：%s" % "、".join(missing))
            try:
                await self.log("  标题栏内容：%s" % txt.strip()[:110])
            except Exception:
                pass
        except Exception:
            await self.log("标签写完了（没法校验）")

    async def _pick_tag_suggestion(self, tag: str) -> bool:
        """
        从话题下拉建议里挑一个。
        优先选和标签**完全一致**的（例如 #旅行 而不是 #旅行日记），
        找不到才退而求其次选以该标签开头的。
        """
        target = "#" + tag
        for sel in config.TAG_SUGGEST_SELECTORS:
            try:
                locs = self.page.locator(sel)
                count = await locs.count()
            except Exception:
                continue
            if count == 0:
                continue

            exact = None
            prefix = None
            for i in range(min(count, 20)):
                item = locs.nth(i)
                try:
                    if not await item.is_visible(timeout=400):
                        continue
                    text = " ".join((await item.inner_text()).split())
                except Exception:
                    continue
                if not text:
                    continue
                if text == target or text.startswith(target + " "):
                    exact = item
                    break
                if prefix is None and text.startswith(target):
                    prefix = item

            chosen = exact or prefix
            if chosen is not None:
                try:
                    await chosen.click()
                    return True
                except Exception:
                    continue
        return False

    async def _find_publish_button(self):
        for sel in config.PUBLISH_BUTTON_SELECTORS:
            try:
                locs = self.page.locator(sel)
                count = await locs.count()
            except Exception:
                continue
            for i in range(count):
                l = locs.nth(i)
                try:
                    if not await l.is_visible():
                        continue
                    if not await l.is_enabled():
                        continue
                    text = " ".join((await l.inner_text()).split())
                except Exception:
                    continue
                if text in ("发布", "立即发布", "发布作品"):
                    return l
        return None

    async def _dismiss_block_dialog(self) -> str:
        """
        关掉挡在「发布」按钮前面的弹窗（发布页常见两种）：

          · 「无法添加购物车 / 购物车视频数量已经达到限额」  -> 限额
          · 「未搜索到对应商品 / 商品为平台测试商品，暂不支持添加推广」 -> 商品不可推广

        返回命中的文案（空串 = 没有这类弹窗）。关掉后调用方可以继续点发布。
        """
        page = self.page
        try:
            txt = await page.evaluate(
                """() => (document.body ? document.body.innerText : '')""") or ""
        except Exception:
            return ""
        import re as _re

        hit = ""
        for pat in (r"无法添加购物车", r"购物车视频数量[^\n]{0,20}限额",
                    r"未搜索到对应商品", r"暂不支持添加推广",
                    r"平台测试商品"):
            m = _re.search(pat, txt)
            if m:
                hit = txt[max(0, m.start() - 10):m.end() + 40].replace("\n", " ").strip()
                break
        if not hit:
            return ""

        # 点弹窗里的「确定 / 知道了 / 关闭 / ×」
        for t in ("确定", "知道了", "我知道了", "关闭", "取消"):
            try:
                loc = page.get_by_text(t, exact=True)
                if await loc.count():
                    await loc.first.click(timeout=2500)
                    await asyncio.sleep(0.8)
                    await self.log("  已点掉挡路弹窗里的「%s」" % t)
                    return hit
            except Exception:
                continue
        try:
            loc = page.locator("div[role=dialog] button, .semi-modal-close, .douyin-modal-close")
            if await loc.count():
                await loc.first.click(timeout=2500)
                await asyncio.sleep(0.8)
                await self.log("  已点掉挡路弹窗的关闭按钮")
        except Exception:
            pass
        return hit

    async def _click_publish(self, cancel=None) -> None:
        deadline = time.monotonic() + 40
        _dismissed = 0
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise Stopped()
            # ★ 挡住发布按钮的弹窗（购物车限额 / 商品不可推广）先处理
            try:
                _hit = await self._dismiss_block_dialog()
                if _hit:
                    _dismissed += 1
                    if ("未搜索到对应商品" in _hit or "暂不支持添加推广" in _hit
                            or "平台测试商品" in _hit):
                        await self.log("  ⛔ 这个商品不支持推广：%s" % _hit[:70])
                        raise CartRejected(
                            "商品不可推广（%s）—— 这条作品跳过" % _hit[:60])
                    await self.log("  ⚠ 页面提示购物车问题：%s" % _hit[:70])
                    if _dismissed >= 2:
                        raise CartLimitExceeded(_hit[:120])
            except (CartRejected, CartLimitExceeded):
                raise
            except Exception:
                pass
            button = await self._find_publish_button()
            if button is not None:
                try:
                    await button.click()
                    await asyncio.sleep(1.5)
                    return
                except Exception:
                    pass
            await asyncio.sleep(0.8)
        raise DouyinError("没找到「发布」按钮（可能还在上传中，或页面已改版）")

    async def _read_error_toast(self) -> str:
        for sel in config.ERROR_TOAST_SELECTORS:
            try:
                loc = self.page.locator(sel).first
                if await loc.count() and await loc.is_visible(timeout=400):
                    text = " ".join((await loc.inner_text()).split())
                    if any(k in text for k in ("失败", "不能", "请选择", "请上传", "错误", "违规", "不支持")):
                        return "抖音提示：%s" % text
            except Exception:
                continue
        return ""

    async def _wait_result(self, cancel=None) -> Dict[str, Any]:
        page = self.page
        deadline = time.monotonic() + config.PUBLISH_RESULT_TIMEOUT
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise Stopped()
            await asyncio.sleep(1.5)
            url = page.url or ""
            if "content/manage" in url:
                return {"ok": True, "url": url, "by": "url"}

            for sel in config.PUBLISH_SUCCESS_MARKERS:
                try:
                    loc = page.locator(sel).first
                    if await loc.count() and await loc.is_visible(timeout=500):
                        text = ""
                        try:
                            text = " ".join((await loc.inner_text()).split())
                        except Exception:
                            pass
                        if any(w in text for w in config.PUBLISH_SUCCESS_WORDS):
                            await self._close_common_popups()
                            return {"ok": True, "url": url, "by": "marker", "text": text}
                except Exception:
                    continue

            err = await self._read_error_toast()
            if err:
                raise DouyinError(err)

        raise DouyinError(
            "等待发布结果超时，请到抖音创作者中心「作品管理」确认是否已经发布成功"
        )
