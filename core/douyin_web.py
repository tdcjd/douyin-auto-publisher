# -*- coding: utf-8 -*-
"""
抖音号网页版（www.douyin.com）—— 项目里的**第四种账号角色**。

用途（用户要求）：
  「添加一种抖音账号，https://www.douyin.com/user/self 这个是打开抖音登录的地址，
    这种账号是打开抖音登录扫码登录抖音账号并把账号登录态记录在项目软件里，
    记录登录的抖音的头像和昵称还有抖音号。」

和「发布号」的区别：
  · 发布号 = 登录 creator.douyin.com（创作者中心），用来**发作品**
  · 抖音号 = 登录 www.douyin.com（抖音网页版），用来**搜索别人的抖音号、
    进他们主页、看他们的作品**（仿品功能靠它）
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

import config
from core.errors import LoginExpired


class DouyinWebError(Exception):
    """抖音网页版操作失败。"""


class DouyinWebCancelled(Exception):
    """用户点了停止。"""


async def _first_visible(page, selectors, wait: float = 0.0):
    """返回第一个可见的元素（Locator），没有就 None。"""
    deadline = time.monotonic() + max(0.0, wait)
    while True:
        for sel in selectors:
            try:
                loc = page.locator(sel).first
                if await loc.count() and await loc.is_visible(timeout=300):
                    return loc
            except Exception:
                continue
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.3)


JS_LIST_WORKS = """
(n) => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 60 || r.height < 60) return null;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return null;
    return r;
  };
  const cellOf = (a) => {
    let box = a.closest('[data-e2e="user-post-item"]');
    if (box) return box;
    box = a.parentElement;
    for (let i = 0; i < 3 && box && box.parentElement; i++) {
      const k = box.querySelectorAll('a[href*="modal_id"], a[href*="/video/"]').length;
      if (k === 1) return box;
      box = box.parentElement;
    }
    return a.parentElement;
  };
  const isPinned = (a) => {
    try {
      const cell = cellOf(a);
      if (!cell) return false;
      const cr = cell.getBoundingClientRect();
      if (cell.querySelectorAll('a[href*="modal_id"], a[href*="/video/"]').length > 1) {
        return false;
      }
      const kids = [...cell.querySelectorAll('span,div,i,em')];
      for (const b of kids) {
        if ((b.innerText || '').trim() !== '置顶') continue;
        const r = b.getBoundingClientRect();
        if (r.width < 4 || r.width > 90 || r.height < 4 || r.height > 40) continue;
        if (r.top > cr.top + 56) continue;
        if (r.left > cr.left + 90) continue;
        return true;
      }
      return /(pinned|is-top|item-top)/i.test(String(cell.className || ''));
    } catch (e) { return false; }
  };
  const items = [];
  const seen = new Set();
  for (const a of document.querySelectorAll('a[href*="modal_id"], a[href*="/video/"]')) {
    if (!vis(a) || !a.href) continue;
    if (seen.has(a.href)) continue;
    seen.add(a.href);
    items.push({href: a.href, pinned: isPinned(a)});
  }
  let keep = items.filter((x) => !x.pinned).map((x) => x.href);
  let pinnedN = items.length - keep.length;
  if (items.length > 0 && keep.length === 0) {
    keep = items.map((x) => x.href);
    pinnedN = 0;
  }
  return {total: items.length, pinned: pinnedN, hrefs: keep,
          want: (typeof n === 'number' && n > 0) ? (keep[n - 1] || '') : ''};
}
"""



class DouyinWebClient:
    """抖音网页版的一个登录态（一个账号一个浏览器上下文）。"""

    def __init__(self, page, ctx=None,
                 log: Optional[Callable[[str], None]] = None,
                 account_id: str = ""):
        self.page = page
        self.ctx = ctx
        self._log = log or (lambda *_: None)
        self.account_id = account_id

    async def log(self, msg: str) -> None:
        try:
            self._log(str(msg))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 登录
    # ------------------------------------------------------------------
    async def ensure_login(self, timeout: Optional[float] = None, cancel=None,
                           interactive: bool = True,
                           goto_self: bool = True) -> None:
        """
        打开 www.douyin.com/user/self，确认登录。

        ⚠ 登录期间**绝不关弹窗、绝不刷新** ——
          之前豆包那边就是因为"每 3 秒关一次弹窗"把手机号登录干掉了。
        """
        page = self.page
        timeout = timeout or getattr(config, "DOUYIN_WEB_LOGIN_TIMEOUT", 300)
        url = getattr(config, "DOUYIN_WEB_SELF_URL",
                      "https://www.douyin.com/user/self")

        # ★ 用户反馈：仿品每次重开窗口都会**先去一次自己的主页**再回目标主页，
        #   多绕一步（虽然不影响结果，但有瑕疵）。
        #   仿品传 goto_self=False，就直接留在当前页（随后会 goto 目标主页）。
        if goto_self:
            await self.log("打开抖音网页版：%s" % url)
            try:
                await page.goto(url, wait_until="domcontentloaded",
                                timeout=60_000)
            except Exception as exc:
                await self.log("打开抖音网页版超时（继续看登录态）：%s"
                               % str(exc)[:60])
            await asyncio.sleep(3.0)
        else:
            await asyncio.sleep(0.5)

        if await self._is_logged_in():
            await self.log("抖音网页版已登录")
            return

        if not interactive:
            raise LoginExpired("这个抖音号还没登录")

        await self.log("请用抖音 App 扫码登录（最长等 %d 秒，慢慢扫）"
                       % int(timeout))
        # ★ 白名单：登录允许显示窗口（扫完会自动回后台）
        await self._show_me("login")
        deadline = time.monotonic() + float(timeout)
        last_note = 0.0
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise DouyinWebCancelled()
            await asyncio.sleep(3.0)
            if await self._is_logged_in():
                await asyncio.sleep(1.5)
                await self.log("抖音登录成功")
                return
            now = time.monotonic()
            if now - last_note > 30:
                last_note = now
                await self.log("  还在等扫码…（已等 %d 秒）"
                               % int(deadline - now and (timeout - (deadline - now))))
        raise LoginExpired("等太久没登录上")

    async def _is_logged_in(self) -> bool:
        """
        只认**正面证据**：能看到头像/昵称/自己的主页内容，或者页面上还挂着
        「扫码登录 / 登录」这种入口就不算登录。
        """
        page = self.page
        try:
            res = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const t = (document.body ? document.body.innerText : '') || '';
                  const url = location.href || '';
                  // 还没登录的信号
                  const needLogin = /扫码登录|登录后查看|立即登录|请先登录/.test(t);
                  // 已登录的信号：页面上有自己的抖音号 / 主页 tab
                  const hasProfile = /作品\\s*\\d+|喜欢\\s*\\d+|关注\\s*\\d+/.test(t)
                                  || /抖音号[:：]/.test(t);
                  const inSelf = url.indexOf('/user/self') >= 0;
                  return { needLogin: needLogin, hasProfile: hasProfile,
                           inSelf: inSelf, url: url };
                }"""
            )
        except Exception:
            return False
        if not isinstance(res, dict):
            return False
        if res.get("needLogin"):
            return False
        return bool(res.get("hasProfile")) or bool(res.get("inSelf"))

    # ------------------------------------------------------------------
    # 抓资料：昵称 / 头像 / 抖音号
    # ------------------------------------------------------------------
    async def capture_profile(self, download_avatar: bool = True,
                              goto_self: bool = True,
                              stay: float = 0.0) -> Dict[str, Any]:
        """
        从「我的主页」抓 **昵称 / 头像 / 抖音号**。

        抖音号就是那个纯数字或字母的 ID（例如 1699187155）。
        """
        page = self.page
        info: Dict[str, Any] = {"nickname": "", "avatar": "", "douyin_id": "",
                               "url": ""}
        # ★ 只有明确要抓「我自己的号」时才跳 /user/self。
        #
        #   用户反馈（附日志）：仿品进到**目标**主页后，这里又把页面跳到
        #   /user/self，于是抓到的是**自己的**昵称/抖音号，而且跳走之后
        #   目标主页的作品全没了 —— 「主页上没找到第 1 个作品」。
        #   所以加 goto_self=False：停在当前页（目标主页）直接抓。
        if goto_self:
            try:
                await page.goto(getattr(config, "DOUYIN_WEB_SELF_URL",
                                        "https://www.douyin.com/user/self"),
                                wait_until="domcontentloaded", timeout=60_000)
                await asyncio.sleep(2.5)
            except Exception:
                pass
        if stay and stay > 0:
            # 用户要求：进主页后**停留 5 秒**再录入资料，
            # 让头像/昵称/作品格子都渲染出来。
            await asyncio.sleep(float(stay))

        try:
            got = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return null;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return null;
                    return r;
                  };
                  const out = { nickname: '', douyin_id: '', avatar: '', url: '' };
                  out.url = location.href || '';

                  // ---- 昵称：主页顶部那个大字 ----
                  //   候选：h1、[class*=nickname]、[class*=name]、data-e2e
                  const nickSels = [
                    'h1', '[data-e2e="user-title"]', '[data-e2e="user-name"]',
                    '[class*="nickname" i]', '[class*="userName" i]',
                    '[class*="user-name" i]', '[class*="name" i]'
                  ];
                  for (const sel of nickSels) {
                    for (const el of document.querySelectorAll(sel)) {
                      if (!vis(el)) continue;
                      const t = norm(el.innerText);
                      if (!t || t.length > 30) continue;
                      if (/抖音号|粉丝|关注|获赞|作品/.test(t)) continue;
                      out.nickname = t;
                      break;
                    }
                    if (out.nickname) break;
                  }

                  // ---- 抖音号：文字里「抖音号：xxxx」----
                  const body = (document.body ? document.body.innerText : '') || '';
                  const m = body.match(/抖音号\\s*[:：]\\s*([A-Za-z0-9_\\-.]{3,40})/);
                  if (m) out.douyin_id = m[1];

                  // ---- 头像：主页顶部那个圆形 img ----
                  let best = null, bestScore = -1;
                  document.querySelectorAll('img').forEach((im) => {
                    const r = vis(im);
                    if (!r) return;
                    if (r.width < 40 || r.height < 40) return;
                    const ratio = r.width / Math.max(1, r.height);
                    if (ratio < 0.7 || ratio > 1.4) return;
                    const st = getComputedStyle(im);
                    const round = parseFloat(st.borderRadius || '0') >= r.width * 0.3
                               || /avatar|head/i.test(String(im.className || ''))
                               || /avatar|head/i.test(String((im.parentElement || {}).className || ''));
                    // 越靠左上越像头像
                    const score = (round ? 1000 : 0) + (10000 - r.top) / 10;
                    if (score > bestScore) { bestScore = score; best = im; }
                  });
                  if (best) out.avatar = best.currentSrc || best.src || '';
                  return out;
                }"""
            )
        except Exception as exc:
            await self.log("抓抖音资料出错：%s" % str(exc)[:70])
            got = {}

        if isinstance(got, dict):
            info["nickname"] = str(got.get("nickname") or "").strip()
            info["douyin_id"] = str(got.get("douyin_id") or "").strip()
            info["avatar"] = str(got.get("avatar") or "").strip()
            info["url"] = str(got.get("url") or "").strip()

        # 头像下载到本地 —— 和豆包那边一样，存到 store.avatar_path(账号id)
        if download_avatar and info["avatar"] and self.account_id:
            try:
                from core import store as _store

                dst = _store.avatar_path(self.account_id)
                if dst.is_file():
                    info["avatar_saved"] = True
                else:
                    blob = await self._fetch_bytes(info["avatar"])
                    if not blob and self.ctx is not None:
                        try:
                            resp = await self.ctx.request.get(info["avatar"],
                                                             timeout=20_000)
                            if resp.ok:
                                blob = await resp.body()
                        except Exception:
                            blob = b""
                    if blob and len(blob) > 200:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(blob)
                        info["avatar_saved"] = True
            except Exception as exc:
                await self.log("  头像保存失败（不影响用）：%s" % str(exc)[:60])

        await self.log("抖音资料：昵称=%s 抖音号=%s"
                       % (info["nickname"] or "（没抓到）",
                          info["douyin_id"] or "（没抓到）"))
        return info

    async def _fetch_bytes(self, url: str) -> bytes:
        """
        取图片字节。**三路兜底**（用户反馈过「商品图抓不到」）：

          ① 页面里 fetch(credentials: include)
             —— 最快，但**跨域会被 CORS 拦**（ecombdimg.com 是另一个域名，
                所以这条在商品图上必然失败）
          ② Playwright 的 ctx.request.get()
             —— **不受 CORS 限制**，还能自动带上浏览器的 cookie
          ③ 纯 urllib + Referer 头
             —— 最后兜底，有些 CDN 只校验 Referer
        """
        u = (url or "").strip()
        if not u:
            return b""

        # ---- ① 页面内 fetch ----
        try:
            import base64

            b64 = await self.page.evaluate(
                """async (u) => {
                  try {
                    const r = await fetch(u, {credentials: 'include'});
                    if (!r.ok) return '';
                    const b = await r.blob();
                    return await new Promise((res) => {
                      const fr = new FileReader();
                      fr.onload = () => res(fr.result);
                      fr.onerror = () => res('');
                      fr.readAsDataURL(b);
                    });
                  } catch (e) { return ''; }
                }""",
                u,
            )
            if b64 and "," in str(b64):
                data = base64.b64decode(str(b64).split(",", 1)[1])
                if data and len(data) > 500:
                    return data
        except Exception:
            pass

        # ---- ② Playwright request（不受 CORS 限制）----
        try:
            if self.ctx is not None:
                resp = await self.ctx.request.get(
                    u, timeout=20_000,
                    headers={"Referer": "https://www.douyin.com/"})
                if resp.ok:
                    data = await resp.body()
                    if data and len(data) > 500:
                        return data
        except Exception:
            pass

        # ---- ③ urllib + Referer ----
        try:
            import urllib.request as _ur

            req = _ur.Request(u, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/126.0 Safari/537.36"),
                "Referer": "https://www.douyin.com/",
            })
            with _ur.urlopen(req, timeout=20) as rr:
                data = rr.read()
                if data and len(data) > 500:
                    return data
        except Exception:
            pass

        return b""

    def _attach_product_capture(self) -> None:
        """
        监听网络响应，把可能含商品信息的 JSON 存下来。

        为什么要这个：购物车商品的 product_id **不是**在页面上，而是在
        打开视频时发出的 /aweme/v1/web/aweme/detail/ 响应里
        （weme_detail.anchor_info.extra 那个被转义的 JSON 字符串）。
        用户说"购物车点不进去"，所以完全不靠点击。

        ⚠ 这个是**普通 def（不是 async）**，之前有一版编辑按
          "到下一个 async def 为止"截取代码块，把它整段吞掉了，
          导致 _run_fangpin 报 AttributeError。现在重新加回来。
        """
        page = self.page
        self._prod_payloads = []
        self._prod_seen = set()

        async def _on_resp(resp):
            try:
                url = resp.url or ""
                low = url.lower()
                if not any(k in low for k in (
                        "aweme", "detail", "video", "commerce", "shopping",
                        "product", "promotion", "anchor")):
                    return
                ctype = (resp.headers or {}).get("content-type", "")
                if "json" not in ctype and "text" not in ctype:
                    return
                if url in self._prod_seen:
                    return
                self._prod_seen.add(url)
                body = await resp.text()
                if body and len(body) < 4_000_000:
                    self._prod_payloads.append({"url": url, "body": body})
            except Exception:
                pass

        try:
            page.on("response", lambda r: asyncio.ensure_future(_on_resp(r)))
        except Exception:
            pass

    async def _extract_cart_product(self, cancel=None) -> Dict[str, Any]:
        """
        从当前作品页解析出购物车商品的 **product_id / 链接 / 标题 / 图**。

        多路兜底（按可靠性排序）：
          ① 网络响应里的 JSON（aweme/detail 自带 anchor_info / commerce_info）
          ② window.__INITIAL_STATE__ / RENDER_DATA 这类页面内嵌 JSON
          ③ 页面 HTML 里直接找 haohuo / product 的 id
          ④ 点一下「购物 / 视频同款」看能不能拿到跳转地址
        """
        import json as _json
        import re as _re

        page = self.page
        out = {"product_id": "", "link": "", "title": "", "image": "",
               "how": ""}

        def _scan_text(txt, how):
            """从一大段文本/JSON 里找 product_id。"""
            if not txt:
                return False
            # ① 直接有官方链接
            m = _re.search(
                r"haohuo\.jinritemai\.com[^\\s\"'<>]*?[?&](?:id|product_id)=(\\d{8,})",
                txt)
            if m:
                out["product_id"] = m.group(1)
                out["how"] = how + ":haohuo链接"
                return True
            # ② JSON 里的 product_id / commodity_id（优先贴近 anchor/commerce 的）
            for key in ("product_id", "commodity_id", "promotion_id"):
                for mm in _re.finditer(r'"%s"\\s*:\\s*"?(\\d{8,})' % key, txt):
                    out["product_id"] = mm.group(1)
                    out["how"] = how + ":" + key
                    return True
            # ③ 商品标题线索（只做记录，不决定成败）
            mt = _re.search(r'"title"\\s*:\\s*"([^"]{4,60})"', txt)
            if mt and not out["title"]:
                out["title"] = mt.group(1)
            return False

        # ---- ⓪ 结构化解析（最可靠，已抓包确认）----
        #
        # 真实结构（2026-10 抓包）：
        #   GET /aweme/v1/web/aweme/detail/  ->  aweme_detail.anchor_info.extra
        #   extra 是一个**被转义的 JSON 字符串**：
        #   [{"promotion_id":"3772292264810905956",
        #     "product_id":"3772291394878701710",
        #     "title":"纯色大码新款女装韩版宽松中长款毛呢外套…",
        #     "price":19900, "sales":6803,
        #     "elastic_title":"视频同款呢子大衣",
        #     "elastic_images":[{"uri":"https://…webp"}]}]
        #
        # 用户之前说"购物车点不进去" —— 根本不用点，这里就有。
        # ★ 用户反馈：仿品时"明明有购物车却解析不到"。
        #   原因是我上一版只取**最后一条**抓包 —— 作品页打开后还会陆续
        #   回来评论/推荐等接口，最后一条往往不是详情接口，于是解析落空。
        #   现在：**所有抓包都看，新的优先**；aweme_id 不匹配的留作兜底。
        _pls = list(getattr(self, "_prod_payloads", None) or [])
        _pls.reverse()
        _mismatch = None
        for item in _pls:
            body = item.get("body") or ""
            if "anchor_info" not in body and "anchor" not in body:
                continue
            try:
                doc = _json.loads(body)
            except Exception:
                continue
            aw = None
            if isinstance(doc, dict):
                aw = doc.get("aweme_detail")
                if not aw:
                    lst = doc.get("aweme_details") or []
                    aw = lst[0] if lst else None
            if not isinstance(aw, dict):
                continue
            # ★ 优先用**当前作品**的数据；id 对不上也先留着当兜底，
            #   避免"一条都不认"导致解析不到（仿品时就是这个现象）。
            try:
                _want = str(getattr(self, "_cur_aweme_id", "") or "")
                _got = str(aw.get("aweme_id") or aw.get("item_id") or "")
                if _want and _got and _got != _want:
                    _mismatch = _mismatch or aw
                    continue
            except Exception:
                pass

            def _extra_list(node):
                """anchor_info.extra 是个字符串，里面才是 JSON 数组。"""
                out = []
                if not isinstance(node, dict):
                    return out
                raw = node.get("extra")
                if isinstance(raw, str) and raw.strip():
                    try:
                        parsed = _json.loads(raw)
                        if isinstance(parsed, list):
                            out.extend([x for x in parsed if isinstance(x, dict)])
                    except Exception:
                        pass
                for key in ("extra_list", "anchors", "list"):
                    v = node.get(key)
                    if isinstance(v, list):
                        out.extend([x for x in v if isinstance(x, dict)])
                if node.get("product_id"):
                    out.append(node)
                return out

            cands = []
            for k in ("anchor_info", "anchors", "anchor"):
                cands.extend(_extra_list(aw.get(k)))
            for c in (aw.get("commerce_config_data") or []):
                if isinstance(c, dict):
                    cands.append(c)

            for c in cands:
                pid = str(c.get("product_id") or "").strip()
                if not (pid.isdigit() and len(pid) >= 8):
                    continue
                out["product_id"] = pid
                out["how"] = "aweme_detail.anchor_info.extra"
                out["title"] = (c.get("title") or c.get("elastic_title")
                                or "").strip()
                try:
                    out["price"] = round(float(c.get("price") or 0) / 100.0, 2)
                except Exception:
                    out["price"] = 0
                try:
                    out["sales"] = int(c.get("sales") or 0)
                except Exception:
                    out["sales"] = 0
                # 商品图：elastic_images[0].uri 或 url_list[0]
                imgs = c.get("elastic_images") or []
                if isinstance(imgs, list) and imgs:
                    im0 = imgs[0] if isinstance(imgs[0], dict) else {}
                    out["image"] = (im0.get("uri")
                                    or ((im0.get("url_list") or [""])[0])
                                    or "")
                if not out["image"]:
                    out["image"] = c.get("cover") or ""
                break
            if out["product_id"]:
                await self.log("  商品来源：视频详情接口 anchor_info（最可靠）")
                break

        # ★ 兜底：主循环因为 aweme_id 对不上跳过的数据，这里再解析一次。
        #   （仿品时页面可能不是用 open_work 打开的，_cur_aweme_id 是旧的）
        if not out["product_id"] and isinstance(_mismatch, dict):
            try:
                await self.log("  用兜底数据再解析一次商品…")
                _c2 = []
                for _k2 in ("anchor_info", "anchors", "anchor"):
                    _node = _mismatch.get(_k2)
                    if isinstance(_node, dict):
                        _raw = _node.get("extra")
                        if isinstance(_raw, str) and _raw.strip():
                            try:
                                _parsed = _json.loads(_raw)
                                if isinstance(_parsed, list):
                                    _c2.extend([x for x in _parsed
                                                if isinstance(x, dict)])
                            except Exception:
                                pass
                        for _kk in ("extra_list", "anchors", "list"):
                            _v = _node.get(_kk)
                            if isinstance(_v, list):
                                _c2.extend([x for x in _v if isinstance(x, dict)])
                for _c in _c2:
                    _pid = str(_c.get("product_id") or "").strip()
                    if _pid.isdigit() and len(_pid) >= 8:
                        out["product_id"] = _pid
                        out["how"] = "anchor_info(兜底)"
                        out["title"] = (_c.get("title")
                                        or _c.get("elastic_title") or "").strip()
                        try:
                            out["price"] = round(
                                float(_c.get("price") or 0) / 100.0, 2)
                        except Exception:
                            out["price"] = 0
                        _imgs = _c.get("elastic_images") or []
                        if isinstance(_imgs, list) and _imgs:
                            _im0 = _imgs[0] if isinstance(_imgs[0], dict) else {}
                            out["image"] = (_im0.get("uri")
                                            or ((_im0.get("url_list") or [""])[0])
                                            or "")
                        await self.log("  商品来源：兜底 anchor_info（%s）" % _pid)
                        break
            except Exception as _fe:
                await self.log("  兜底解析出错：%s" % str(_fe)[:60])

        # ---- ① 网络响应（扁平正则兜底）----
        for item in (getattr(self, "_prod_payloads", None) or []):
            if out["product_id"]:
                break
            if _scan_text(item.get("body") or "", "network"):
                out["link"] = (
                    "https://haohuo.jinritemai.com/ecommerce/trade/detail/"
                    "index.html?id=%s&origin_type=pc_buyin_selection_decision"
                    % out["product_id"])
                await self.log("  商品来源：网络接口（%s）" % item["url"][:80])
                break

        # ---- ② 页面内嵌 JSON ----
        if not out["product_id"]:
            try:
                blob = await page.evaluate(
                    """() => {
                      const pick = [];
                      try {
                        if (window.__INITIAL_STATE__) {
                          pick.push(JSON.stringify(window.__INITIAL_STATE__));
                        }
                      } catch (e) {}
                      try {
                        const rd = document.getElementById('RENDER_DATA');
                        if (rd && rd.textContent) pick.push(rd.textContent);
                      } catch (e) {}
                      try {
                        for (const sc of document.querySelectorAll('script[type="application/json"]')) {
                          if (sc.textContent && sc.textContent.length > 200) {
                            pick.push(sc.textContent);
                          }
                        }
                      } catch (e) {}
                      return pick.join('\n').slice(0, 3000000);
                    }"""
                )
                if _scan_text(blob or "", "page-json"):
                    out["link"] = (
                        "https://haohuo.jinritemai.com/ecommerce/trade/detail/"
                        "index.html?id=%s&origin_type=pc_buyin_selection_decision"
                        % out["product_id"])
                    await self.log("  商品来源：页面内嵌 JSON")
            except Exception:
                pass

        # ---- ③ 页面 HTML ----
        if not out["product_id"]:
            try:
                html = await page.content()
                if _scan_text(html or "", "html"):
                    out["link"] = (
                        "https://haohuo.jinritemai.com/ecommerce/trade/detail/"
                        "index.html?id=%s&origin_type=pc_buyin_selection_decision"
                        % out["product_id"])
                    await self.log("  商品来源：页面 HTML")
            except Exception:
                pass

        # ---- ④ 点一下购物车链接 ----
        if not out["product_id"]:
            try:
                href = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const hints = ['购物', '视频同款', '小黄车', '商品', '橱窗'];
                      const els = [...document.querySelectorAll('a, div, span, button')];
                      for (const el of els) {
                        const t = norm(el.innerText);
                        if (!t || t.length > 40) continue;
                        if (!hints.some((h) => t.indexOf(h) >= 0)) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width < 40 || r.height < 16) continue;
                        if (el.tagName === 'A' && el.href) return el.href;
                        // 找它里面的 a
                        const a = el.querySelector('a[href]');
                        if (a && a.href) return a.href;
                      }
                      return '';
                    }"""
                )
                href = str(href or "").strip()
                if href:
                    await self.log("  找到购物车链接：%s" % href[:100])
                    _scan_text(href, "click-href")
                    if out["product_id"]:
                        out["link"] = href
            except Exception:
                pass

        if out["product_id"] and not out["link"]:
            out["link"] = (
                "https://haohuo.jinritemai.com/ecommerce/trade/detail/"
                "index.html?id=%s&origin_type=pc_buyin_selection_decision"
                % out["product_id"])
        return out

    # ------------------------------------------------------------------
    # 搜索某个抖音号
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 滑块验证码
    # ------------------------------------------------------------------
    async def _captcha_present(self) -> bool:
        """页面上有没有滑块/验证码弹窗。"""
        try:
            return bool(await self.page.evaluate(
                """() => {
                  const t = (document.body ? document.body.innerText : '') || '';
                  if (/拖动.*滑块|滑块.*验证|请完成.*验证|安全验证|验证码/.test(t)) return true;
                  // 常见的滑块容器
                  const sel = [
                    '[class*="captcha" i]', '[id*="captcha" i]',
                    '[class*="verify" i]', '[class*="slide" i]',
                    '[class*="puzzle" i]'
                  ];
                  for (const s of sel) {
                    for (const el of document.querySelectorAll(s)) {
                      const r = el.getBoundingClientRect();
                      if (r.width > 80 && r.height > 40) return true;
                    }
                  }
                  return false;
                }"""
            ))
        except Exception:
            return False

    async def _show_me(self, reason: str) -> None:
        """按白名单把**这个账号自己的**窗口显示出来（验证码/登录用）。"""
        try:
            from core import winwin as _w

            if not _w.may_show(reason):
                return
            acc = getattr(self, "account_id", "") or ""
            prof = ""
            if acc:
                from core import store as _st

                prof = str(_st.profile_path(acc))
            hwnd = _w.hwnd_of(prof) if prof else 0
            if hwnd:
                await asyncio.to_thread(_w.show_and_focus, hwnd, reason)
        except Exception:
            pass

    async def wait_captcha(self, seconds: float = 60.0, cancel=None) -> bool:
        """
        等用户手动滑滑块。

        用户要求（原话）：
          「这期间可能会弹出滑动的验证码，提醒用户，给用户 60s 的时间来滑动，
            如果用户 60s 没有滑动就关闭该窗口的任务，如果滑动就正常允许」

        返回 True = 滑完了继续；False = 超时（调用方要把这个窗口的任务停掉）。
        """
        if not await self._captcha_present():
            return True
        await self.log("")
        await self.log("=" * 52)
        await self.log("⚠⚠ 弹出滑块验证码了，请在 %d 秒内**手动拖动滑块**完成验证！"
                       % int(seconds))
        await self.log("    窗口就在你面前，拖一下就好；不拖这个窗口的任务会被停掉。")
        await self.log("=" * 52)

        deadline = time.monotonic() + float(seconds)
        last_note = 0.0
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise DouyinWebCancelled()
            await asyncio.sleep(1.5)
            if not await self._captcha_present():
                await self.log("✅ 验证通过，继续")
                await asyncio.sleep(1.0)
                return True
            now = time.monotonic()
            if now - last_note > 15:
                last_note = now
                await self.log("  还在等滑块…剩余 %d 秒" % int(deadline - now))
        await self.log("❌ 等了 %d 秒也没滑，这个窗口的任务停掉" % int(seconds))
        return False

    # ------------------------------------------------------------------
    # 搜索某个抖音号
    # ------------------------------------------------------------------
    async def _is_error_page(self) -> bool:
        """
        当前页是不是 502 / Bad Gateway 那种错误页。

        ★ 用户反馈（2026-10-27）：第一次搜索明明成功了，程序却"返回又重搜"。
          原因是以前只要页面文字里出现 "500"/"502" 就算错误 ——
          可抖音正常页面的推荐/评论里也可能有这几个数字。
        现在只看**错误页特征**：
          · 标题以 "502"/"500" 开头，或标题含 "Bad Gateway"
          · 或正文很短（<300 字）且含 "Bad Gateway"/"nginx"
          · 或含 "ERR_" / "无法访问此网站"
        正常搜索结果页绝不会命中。
        """
        try:
            title = await self.page.title()
        except Exception:
            title = ""
        title = (title or "").strip()
        if title.startswith(("502", "500", "503", "504")) or "Bad Gateway" in title:
            return True
        try:
            txt = await self.page.evaluate(
                "() => (document.body ? document.body.innerText : '') || ''")
        except Exception:
            return False
        txt = (txt or "").strip()
        if "Bad Gateway" in txt or "nginx" in txt[:200].lower():
            return True
        if "ERR_" in txt[:200] or "无法访问此网站" in txt[:200]:
            return True
        # 正文极短 + 有错误字样
        if len(txt) < 300 and ("502" in txt or "500" in txt):
            return True
        return False

    async def _search_by_box(self, kw: str, cancel=None) -> bool:
        """
        用抖音**顶部搜索框**搜关键词。

        用户要求：搜抖音号遇到错误页时，先点左上角返回 → 回到抖音首页 →
        在「搜索你感兴趣的内容」那个框里输入抖音号 → 点「搜索」。
        """
        page = self.page
        # ① 先返回（点左上角箭头，不行就 go_back，再不行直接去首页）
        try:
            await page.go_back(wait_until="domcontentloaded", timeout=20_000)
            await asyncio.sleep(1.5)
            await self.log("  点了返回箭头回到上一页")
        except Exception:
            pass
        if await self._is_error_page():
            try:
                await page.goto("https://www.douyin.com/",
                                wait_until="domcontentloaded", timeout=45_000)
                await asyncio.sleep(2.5)
                await self.log("  直接回抖音首页")
            except Exception as exc:
                await self.log("  回首页失败：%s" % str(exc)[:60])
                return False
        if not await self.wait_captcha(60, cancel=cancel):
            raise DouyinWebCancelled()

        # ② 找搜索框（placeholder 含「搜索」）
        box = None
        try:
            for sel in ("input[placeholder*='搜索']",
                        "input[placeholder*='感兴趣']",
                        "input[type='search']",
                        "input[data-e2e='searchbar-input']"):
                loc = page.locator(sel)
                if await loc.count():
                    box = loc.first
                    await box.scroll_into_view_if_needed(timeout=3000)
                    break
        except Exception:
            box = None
        if box is None:
            await self.log("  ⚠ 没找到抖音搜索框")
            return False
        try:
            await box.click(timeout=4000)
            await box.fill("")
            await box.type(kw, delay=60)
            await self.log("  在搜索框输入了：%s" % kw)
        except Exception as exc:
            await self.log("  输入搜索词失败：%s" % str(exc)[:50])
            return False
        await asyncio.sleep(0.6)

        # ③ 点「搜索」按钮（不行就回车）
        ok = False
        try:
            btn = page.get_by_text("搜索", exact=True)
            n = await btn.count()
            for k in range(min(n, 4)):
                try:
                    await btn.nth(k).click(timeout=3000)
                    ok = True
                    break
                except Exception:
                    continue
        except Exception:
            ok = False
        if not ok:
            try:
                await box.press("Enter")
                ok = True
            except Exception:
                ok = False
        if ok:
            await self.log("  已点搜索 / 回车")
            await asyncio.sleep(3.0)
        return ok

    async def search_user(self, douyin_id: str, cancel=None) -> bool:
        """
        在抖音搜索页搜一个抖音号。

        用户要求（原话）：
          「在搜索抖音号时可能会遇到需要滑块验证码或者搜索时在综合那里找不到，
            如果在综合那里 20s 找不到就点击用户，用户找不到就 20s 后再点击综合，
            之后再点击用户」

        所以流程是：
          打开搜索页（默认「综合」tab）
            ↓ 等 20 秒找目标
          找不到 -> 点「用户」tab
            ↓ 再等 20 秒
          找不到 -> 再点「综合」，然后再点「用户」
            ↓ 再等 20 秒
          全过程随时检查滑块验证码，出现就提醒用户滑，给 60 秒
        """
        kw = (douyin_id or "").strip()
        if not kw:
            return False
        page = self.page

        url = "https://www.douyin.com/search/%s" % quote(kw)
        await self.log("打开抖音搜索：%s" % kw)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            await self.log("搜索页打不开：%s" % str(exc)[:60])
            return False
        await asyncio.sleep(3.0)

        # ★ 直接拼 /search/xxx 有时会返回 502（用户截图）
        #   → 点返回 + 用顶部搜索框重新搜
        if await self._is_error_page():
            await self.log("  ⚠ 搜索页返回了 502 错误页 —— "
                           "点返回箭头，改用「搜索框」重新搜")
            await self._search_by_box(kw, cancel=cancel)

        # 一进来就可能弹滑块
        if not await self.wait_captcha(60, cancel=cancel):
            raise DouyinWebCancelled()

        # 标签页循环：综合 -> 用户 -> 综合 -> 用户
        plan = ["综合", "用户", "综合", "用户"]
        for round_i, tab in enumerate(plan, 1):
            if cancel is not None and cancel.is_set():
                raise DouyinWebCancelled()
            if round_i > 1 or tab == "综合":
                try:
                    await self._click_tab(tab)
                except Exception:
                    pass
            await self.log("第 %d 轮：在「%s」里找目标（最多 20 秒）"
                           % (round_i, tab))
            deadline = time.monotonic() + 20.0
            found = ""
            while time.monotonic() < deadline:
                if cancel is not None and cancel.is_set():
                    raise DouyinWebCancelled()
                # 每轮都看一眼滑块
                if await self._captcha_present():
                    if not await self.wait_captcha(60, cancel=cancel):
                        raise DouyinWebCancelled()
                found = await self._find_user_link(kw)
                if found:
                    break
                await asyncio.sleep(1.5)
            if found:
                await self.log("✅ 在「%s」里找到目标：%s" % (tab, found[:90]))
                self._found_user_url = found
                return True

        await self.log("⚠ 综合/用户来回找了两轮都没找到「%s」" % kw)
        return False

    async def _click_tab(self, name: str) -> bool:
        """点搜索页顶部的「综合 / 用户」标签。"""
        try:
            ok = await self.page.evaluate(
                """(name) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const els = [...document.querySelectorAll(
                    '[role="tab"], div, span, a, button')];
                  for (const el of els) {
                    if (norm(el.innerText) !== name) continue;
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) continue;
                    if (r.top > 320) continue;      // 只点顶部那排
                    el.click();
                    return true;
                  }
                  return false;
                }""",
                name,
            )
        except Exception:
            ok = False
        if ok:
            await self.log("  已点「%s」" % name)
            await asyncio.sleep(2.0)
        return bool(ok)

    async def _find_user_link(self, kw: str) -> str:
        """
        在搜索结果里找**目标用户**的链接。

        ⚠ 用户反馈（附日志）：搜目标号，结果进了 `/user/self` —— 那是
          **自己的主页**！原因是这里原来有"找不到就退回第一个用户链接"的兜底，
          而抖音搜索页**顶部导航栏**里就挂着「我」的 `/user/self` 链接，
          于是永远选中自己。

        现在的规则：
          · **绝对排除** `/user/self`（自己）
          · 排除导航栏/头部里的链接
          · 必须有**文字匹配**（抖音号或昵称出现在卡片里）才算找到
          · **去掉"拿第一个"的兜底** —— 宁可返回空（继续换 tab 找），
            也不能抓错人
        """
        try:
            return str(await self.page.evaluate(
                """(kw) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const target = norm(kw);
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 60 || r.height < 40) return null;
                    if (r.top < 60) return null;          // 顶部导航区，跳过
                    return r;
                  };
                  const bad = (href) => {
                    if (!href) return true;
                    if (href.indexOf('/user/self') >= 0) return true;   // 自己
                    if (href.indexOf('/user/') < 0) return true;
                    return false;
                  };

                  const as = [...document.querySelectorAll('a[href*="/user/"]')]
                              .filter((a) => !bad(a.href) && vis(a));

                  // ① 链接自身文字里有目标（抖音号/昵称）
                  for (const a of as) {
                    const t = norm(a.innerText) + norm(a.getAttribute('title') || '');
                    if (t && t.indexOf(target) >= 0) return a.href;
                  }
                  // ② 它所在的卡片里有目标文字
                  for (const a of as) {
                    let box = a.closest('li') || a.parentElement;
                    for (let up = 0; up < 3 && box; up++) {
                      const t = norm(box.innerText);
                      if (t && t.indexOf(target) >= 0) return a.href;
                      box = box.parentElement;
                    }
                  }
                  // ③ 搜索结果卡片（data-e2e）里匹配
                  for (const card of document.querySelectorAll(
                        '[data-e2e*="user"] li, [data-e2e*="search"] li')) {
                    if (!vis(card)) continue;
                    const t = norm(card.innerText);
                    if (!t || t.indexOf(target) < 0) continue;
                    const a = card.querySelector('a[href*="/user/"]');
                    if (a && !bad(a.href)) return a.href;
                  }
                  // ④ 没有就不返回 —— 宁可继续找，也不抓错人
                  return '';
                }""",
                kw,
            ) or "").strip()
        except Exception:
            return ""

    async def open_user_home(self, douyin_id: str, cancel=None) -> bool:
        """直接按抖音号打开主页（比搜索稳）。"""
        kw = (douyin_id or "").strip()
        if not kw:
            return False
        page = self.page
        try:
            # 先用搜索页拿到真正的用户链接（抖音号不能直接拼 URL）
            ok = await self.search_user(kw, cancel=cancel)
            if not ok:
                return False
            for _ in range(12):
                if cancel is not None and cancel.is_set():
                    raise DouyinWebCancelled()
                href = await page.evaluate(
                    """(kw) => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const as = [...document.querySelectorAll('a[href*="/user/"]')];
                      for (const a of as) {
                        const t = norm(a.innerText);
                        if (t && t.indexOf(norm(kw)) >= 0) return a.href;
                      }
                      // 退一步：只要第一个用户链接
                      for (const a of as) {
                        if (a.href && a.href.indexOf('/user/') >= 0) return a.href;
                      }
                      return '';
                    }""",
                    kw,
                )
                href = str(href or "").strip()
                if href:
                    await self.log("进入目标主页：%s" % href[:90])
                    await page.goto(href, wait_until="domcontentloaded",
                                    timeout=60_000)
                    await asyncio.sleep(2.5)
                    return True
                await asyncio.sleep(1.5)
        except DouyinWebCancelled:
            raise
        except Exception as exc:
            await self.log("进目标主页失败：%s" % str(exc)[:70])
        return False

    async def is_image_work(self) -> bool:
        """
        当前打开的作品是不是**图文**（没有视频）。

        用户要求：「当碰到目标抖音号的作品都是图片的时候，
        就停止该分组的任务」—— 因为图文作品没法走"生成视频"那套。

        判定：页面上找不到"大尺寸"的 <video>（抖音视频页一定有个大播放器；
        图文是图片轮播，只有 <img>）。
        """
        try:
            r = await self.page.evaluate(
                """() => {
                  let big = 0;
                  for (const v of document.querySelectorAll('video')) {
                    const b = v.getBoundingClientRect();
                    if (b.width > 240 && b.height > 160) big++;
                  }
                  return big;
                }"""
            )
            return int(r or 0) == 0
        except Exception:
            return False

    async def read_work_caption(self) -> str:
        """
        读当前作品页的**文案**，并去掉 #标签。

        用户要求：
          「截取该作品的文案不含标签也就是 # 带 # 的句子的文案，
            放到作品简介的素材库中」

        做法：
          ① 从作品页里挑最像"文案"的那段文字（desc/title 类节点）
          ② 去掉所有 #xxx（连同前面的空格）
          ③ 去掉多余空行/空白，返回干净的一句话
        """
        page = self.page
        cast = []
        try:
            cast = await page.evaluate(
                """() => {
                  const out = [];
                  const sels = [
                    '[data-e2e="video-desc"]',
                    '[data-e2e="detail-video-desc"]',
                    'h1',
                    '[class*="desc" i]',
                    '[class*="title" i]',
                    '[class*="caption" i]',
                  ];
                  for (const sel of sels) {
                    document.querySelectorAll(sel).forEach((el) => {
                      const t = (el.innerText || '').trim();
                      if (t.length >= 6 && t.length <= 600) out.push(t);
                    });
                  }
                  return out;
                }"""
            ) or []
        except Exception as exc:
            await self.log("  读文案出错：%s" % str(exc)[:60])
            return ""

        best = ""
        for t in cast:
            t = " ".join(str(t).split())
            if not t:
                continue
            # 有明显的 UI 文本就跳过
            if any(w in t for w in ("关注", "点赞", "评论", "分享", "推荐",
                                    "搜索", "登录", "抖音", "粉丝")):
                if len(t) < 30:
                    continue
            if len(t) > len(best):
                best = t

        if not best:
            return ""

        import re as _re

        txt = _re.sub(r"#\S+", "", best)          # 去掉 #标签
        txt = _re.sub(r"@\S+", "", txt)           # 去掉 @某人
        txt = _re.sub(r"\s+", " ", txt).strip()
        txt = txt.strip(" 。，,、")
        return txt

    async def open_work(self, index: int = 1, cancel=None) -> str:
        """
        打开主页上第 index 个作品（1 开始），返回**视频页**地址。

        ⚠ 用户反馈（附日志）：原来这里是"点格子 -> 等 URL 变"，结果点不动，
          URL 还停在主页（`/user/MS4w...?from_tab_name=main`），
          代码却**照样返回主页地址**，于是后面解析商品全落空。

        现在改成：
          ① 先把作品格子的 **href 取出来**（通常就带 modal_id）
          ② **直接 page.goto(href)** —— 不依赖点击，稳得多
          ③ 拿不到 href 才退回点击
          ④ 最后校验 URL 里有没有 modal_id / /video/，
             **没有就返回空**（宁可跳过，也不拿主页地址去解析）
        """
        # ★ 用户反馈（2026-10-27）：选品 10 个作品，抓到的是**同一个商品**。
        #   根因：抓包缓存 _prod_payloads 一直累加，解析时取了**第一条**（第一个作品）。
        #   现在：每打开一个作品就清空缓存，只解析这一个作品的数据。
        try:
            self._prod_payloads = []
        except Exception:
            pass
        page = self.page
        try:
            n = max(1, int(index))

            # ★ 用户反馈：作品还没加载出来就判定"没有作品"。
            #   这里先**等作品格子出现**（最多 15 秒），边等边往下滚，
            #   抖音主页是懒加载，不滚它不出。
            _found = 0
            _pinned = 0
            for _w in range(15):
                if cancel is not None and cancel.is_set():
                    raise DouyinWebCancelled()
                try:
                    _info = await page.evaluate(JS_LIST_WORKS, 0) or {}
                    _found = int(_info.get("total") or 0)
                    _pinned = int(_info.get("pinned") or 0)
                except Exception:
                    _found, _pinned = 0, 0
                if (_found - _pinned) >= n:
                    break
                if _w in (2, 5, 8, 11):
                    try:
                        await page.mouse.wheel(0, 900)
                    except Exception:
                        pass
                await asyncio.sleep(1.0)
            if _found:
                await self.log("  主页上看到 %d 个作品" % _found)
            else:
                await self.log("  ⚠ 等了 15 秒主页还是没出作品格子")

            _pick = await page.evaluate(JS_LIST_WORKS, n) or {}
            href = str(_pick.get("want") or "").strip()
            _pn = int(_pick.get("pinned") or 0)
            if _pn:
                await self.log("  已跳过 %d 个置顶作品（从置顶后的第一条开始算）" % _pn)
            href = str(href or "").strip()
            if href:
                await self.log("  第 %d 个作品的链接：%s" % (n, href[:110]))
                try:
                    await page.goto(href, wait_until="domcontentloaded",
                                    timeout=60_000)
                    await asyncio.sleep(3.5)
                except Exception as exc:
                    await self.log("  打开作品页有点慢（继续）：%s" % str(exc)[:60])
            else:
                # 退一步：点格子
                await self.log("  没取到作品链接，试着点格子…")
                clicked = bool(await page.evaluate(
                    """(n) => {
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 60 || r.height < 60) return null;
                        return r;
                      };
                      // ★ 跳过置顶：格子里有「置顶」小角标的不要
                      const isPinned = (cell) => {
                        const bs = [...cell.querySelectorAll('span,div,i,em')];
                        for (const b of bs) {
                          if ((b.innerText || '').trim() !== '置顶') continue;
                          const br = b.getBoundingClientRect();
                          if (br.width > 4 && br.width < 80
                              && br.height > 4 && br.height < 36) return true;
                        }
                        return /(pinned|is-top|item-top)/i.test(
                          String(cell.className || ''));
                      };
                      let cells = [...document.querySelectorAll(
                        '[data-e2e="user-post-item"], li[class*="item"]')]
                        .filter((e) => vis(e))
                        .filter((e) => !isPinned(e));
                      if (!cells.length) return false;
                      const el = cells[Math.min(n - 1, cells.length - 1)];
                      if (!el) return false;
                      el.scrollIntoView({block: 'center'});
                      el.click();
                      return true;
                    }""",
                    n,
                ))
                if not clicked:
                    await self.log("  主页上没找到第 %d 个作品" % n)
                    return ""
                await asyncio.sleep(3.5)

            # 校验：URL 里必须有 modal_id 或 /video/
            url = ""
            for _ in range(10):
                if cancel is not None and cancel.is_set():
                    raise DouyinWebCancelled()
                try:
                    url = str(await page.evaluate(
                        "() => (location.href || '')") or "")
                except Exception:
                    url = ""
                if "modal_id" in url or "/video/" in url:
                    break
                await asyncio.sleep(1.0)

            if not ("modal_id" in url or "/video/" in url):
                await self.log("  ⚠ 打开的不是视频页（%s），跳过" % url[:80])
                return ""
            await self.log("  第 %d 个作品已打开：%s" % (n, url[:110]))
            # ★ 记下当前作品 id —— 解析商品时用它排除别的作品的数据
            try:
                import re as _re2
                _m2 = _re2.search(r"(?:modal_id=|/video/)(\d{8,})", url or "")
                self._cur_aweme_id = _m2.group(1) if _m2 else ""
            except Exception:
                self._cur_aweme_id = ""
            return url
        except DouyinWebCancelled:
            raise
        except Exception as exc:
            await self.log("打开作品失败：%s" % str(exc)[:70])
            return ""

    async def _fetch_product_image(self, link: str, cancel=None) -> str:
        """
        打开商品页，把主图下载到本地，返回文件路径。

        为什么要自己抓：仿品的第 2 张图 = 作品里购物车的商品图，
        必须从商品页取；`_pipeline_core` 那套"按链接截图"在这里不适用
        （haohuo 是抖音 C 端页面，百应账号打开会跳扫码页）。
        """
        import config as _cfg

        if not link:
            return ""
        page = self.page
        await self.log("  打开商品页抓主图…")
        try:
            await page.goto(link, wait_until="domcontentloaded", timeout=45_000)
        except Exception as exc:
            await self.log("  商品页打不开：%s" % str(exc)[:70])
            return ""
        await asyncio.sleep(3.0)

        # 弹滑块也要处理
        if await self._captcha_present():
            if not await self.wait_captcha(60, cancel=cancel):
                raise DouyinWebCancelled()

        img = ""
        try:
            img = str(await page.evaluate(
                """() => {
                  // ① og:image
                  const og = document.querySelector('meta[property="og:image"]');
                  if (og && og.content) return og.content;
                  // ② 大图 img（商品主图通常在左侧，尺寸最大）
                  let best = '', bestA = 0;
                  document.querySelectorAll('img').forEach((im) => {
                    const r = im.getBoundingClientRect();
                    if (r.width < 120 || r.height < 120) return;
                    const s = im.currentSrc || im.src || '';
                    if (!s || !/^https?:/.test(s)) return;
                    const a = r.width * r.height;
                    if (a > bestA) { bestA = a; best = s; }
                  });
                  return best;
                }"""
            ) or "").strip()
        except Exception:
            img = ""

        if not img:
            await self.log("  商品页没找到主图")
            # 用户要求：抓完就把这个页面关掉/退回，别占着窗口
            try:
                await page.go_back(wait_until="domcontentloaded", timeout=15_000)
                await asyncio.sleep(1.2)
            except Exception:
                pass
            return ""

        try:
            import time as _t
            blob = await self._fetch_bytes(img)
            if not blob or len(blob) < 500:
                return ""
            dst = _cfg.UPLOAD_DIR / ("fangpin_%s_%d.jpg"
                                     % (self.account_id[-4:] or "x", int(_t.time())))
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(blob)
            await self.log("  商品图已保存：%s（%.0f KB）"
                           % (dst.name, len(blob) / 1024.0))
            # ★ 用户要求：抓完商品图就把这个页面关掉，别留着占窗口
            try:
                await page.go_back(wait_until="domcontentloaded", timeout=15_000)
                await asyncio.sleep(1.2)
                await self.log("  已退回作品页")
            except Exception:
                try:
                    await page.goto(self._last_work_url or "about:blank",
                                    wait_until="domcontentloaded", timeout=15_000)
                except Exception:
                    pass
            return str(dst)
        except Exception as exc:
            await self.log("  商品图下载失败：%s" % str(exc)[:70])
            return ""

def pick_account(account_id: str) -> Dict[str, Any]:
    """取一个抖音号账号（不存在就报错，和豆包那边一致）。"""
    from core import store

    aid = (account_id or "").strip()
    if not aid:
        raise DouyinWebError("没选抖音号")
    acc = None
    try:
        acc = store.get_account(aid) if hasattr(store, "get_account") else None
    except Exception:
        acc = None
    if acc is None:
        for a in (store.list_accounts() or []):
            if a.get("id") == aid:
                acc = a
                break
    if acc is None:
        raise DouyinWebError("找不到这个抖音号（可能已经被删了）")
    if config.ROLE_DOUYIN not in (acc.get("roles") or []):
        # 不强制，但提醒一句
        pass
    return acc
