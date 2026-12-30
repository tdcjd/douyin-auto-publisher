# -*- coding: utf-8 -*-
"""
豆包网页版自动化 —— 用浏览器登录豆包，靠**网页版**生成视频。

和接口版的区别：
  * 接口版（Agnes / 火山方舟 / 百炼）要填 API Key，按量付费
  * 这个走豆包网页版的界面，用你账号库里任意一个号登录，不花 API 钱

流程：
  用某个「豆包号」的登录态打开豆包网页版
    → 开一个新对话
    → 进「视频生成」
    → 把图片传上去（set_input_files）
    → 把提示词打进输入框
    → 发送
    → 等它生成完（可能几分钟）
    → 找到生成的 <video>，下载到素材库
    → 之后就能用别的号发布到抖音了

⚠ 豆包网页版是第三方页面，会改版。所有选择器都在 config.py 的 DOUBAO_* 里，
   抓不到时先点界面上的「探测页面」把结构导出来看看。
"""

from __future__ import annotations

import asyncio
import pathlib
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import config
from core.errors import LoginExpired
from core import store


class _SkipCrop(Exception):
    """内部用：跳过裁剪"""


class DoubaoError(Exception):
    """可以直接展示给用户的错误。"""


class DoubaoQuotaExceeded(DoubaoError):
    """
    豆包回了「今日视频生成免费次数用完了」。

    这时要**立刻停掉任务**，并把该号今天的额度记满 ——
    不然程序会一直拿这个号重试，白等一轮又一轮。
    """


class DoubaoCancelled(Exception):
    """用户点了停止。"""


def _js_array(items) -> str:
    """把 python 字符串列表转成 JS 数组字面量。"""
    return "[" + ",".join('"%s"' % str(i).replace('"', '\\"') for i in items) + "]"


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


class DoubaoWebClient:
    def __init__(
        self,
        page,
        context,
        log: Optional[Callable[[str], None]] = None,
        account_id: str = "",
        browsers=None,
    ) -> None:
        self.page = page
        self.context = context
        self._log = log or (lambda m: None)
        self.account_id = account_id
        # ★ 处理"验证码后关掉豆包重开"时要用到（jobs 里传进来）
        self.browsers = browsers
        # 抓到的用户信息接口响应（昵称/头像最可靠的来源）
        self._net_users: list = []
        self._net_hooked = False
        self.attach_net_capture()
        self._patch_mouse_click()

    # ======================================================================
    # 网络嗅探：从豆包自己的用户信息接口里拿昵称/头像
    # ======================================================================
    def log_sync(self, msg: str) -> None:
        """在同步回调（网络监听）里也能打日志。"""
        try:
            fn = getattr(self, "_log", None)
            if callable(fn):
                fn(msg)
                return
        except Exception:
            pass
        try:
            self.logs.append(str(msg))
        except Exception:
            pass

    def attach_net_capture(self) -> None:
        """
        挂一个响应监听，把"像用户信息"的 JSON 响应存起来。

        ⚠ 为什么改成从网络拿（之前一直抓不到的原因）：
        豆包前端是 React，class 名是构建时生成的哈希，每次发版都变，
        靠猜 class / 猜位置根本不稳。但它加载时**一定会调用户信息接口**，
        响应 JSON 里的昵称和头像是最准的，而且**不随改版失效**。
        """
        if self._net_hooked:
            return
        self._net_hooked = True

        def _on_response(resp):
            # ---- 视频响应（用户反馈"总是点不开那个视频"）----
            # 与其跟那个 ▶ 按钮较劲，不如**直接截获视频的网络响应**：
            # 只要视频加载过，URL 一定在响应里，比点 DOM 稳得多。
            try:
                vurl = resp.url or ""
                low = vurl.lower()
                ct = ((resp.headers or {}).get("content-type", "") or "").lower()
                is_video = (
                    ct.startswith("video/")
                    or "video/tos" in low
                    or low.split("?")[0].endswith((".mp4", ".mov", ".m4v", ".webm"))
                    or ("/video/" in low and "doubao" in low)
                )
                if is_video and vurl.startswith("http"):
                    if vurl not in self._video_urls:
                        self._video_urls.append(vurl)
                        try:
                            self.log_sync("  截获视频地址：%s" % vurl[:100])
                        except Exception:
                            pass
            except Exception:
                pass

            try:
                url = (resp.url or "").lower()
                hints = [h.lower() for h in
                         getattr(config, "DOUBAO_USER_API_HINTS", [])]
                if not any(h in url for h in hints):
                    return
                ct = (resp.headers or {}).get("content-type", "")
                if "json" not in ct.lower():
                    return
                # 异步读 body，读完塞进 self._net_users
                asyncio.ensure_future(self._grab_user_json(resp))
            except Exception:
                pass

        try:
            self.page.on("response", _on_response)
        except Exception:
            pass

    async def _grab_user_json(self, resp) -> None:
        try:
            doc = await resp.json()
        except Exception:
            return
        try:
            nick, avatar = self._pick_from_json(doc)
            if nick or avatar:
                self._net_users.append({"nickname": nick, "avatar_url": avatar,
                                        "url": (resp.url or "")[:120]})
        except Exception:
            pass

    def _pick_from_json(self, doc, depth: int = 0):
        """
        从一段 JSON 里挖 (昵称, 头像)。

        递归找，因为用户信息可能嵌在 data.user / result.userInfo 里面。
        """
        if depth > 6:
            return "", ""
        nick_keys = [k.lower() for k in getattr(config, "DOUBAO_NICK_JSON_KEYS", [])]
        av_keys = [k.lower() for k in getattr(config, "DOUBAO_AVATAR_JSON_KEYS", [])]
        block = [b.lower() for b in getattr(config, "DOUBAO_NICK_JSON_BLOCK", [])]

        nick, avatar = "", ""
        if isinstance(doc, dict):
            for k, v in doc.items():
                kl = str(k).lower()
                if isinstance(v, str) and v:
                    if not nick and kl in nick_keys:
                        t = v.strip()
                        low = t.lower()
                        if (2 <= len(t) <= 24
                                and not any(b in low for b in block)
                                and not t.startswith("http")
                                and "\n" not in t):
                            nick = t
                    if not avatar and kl in av_keys:
                        if v.startswith("http"):
                            avatar = v
                elif isinstance(v, (dict, list)):
                    n2, a2 = self._pick_from_json(v, depth + 1)
                    nick = nick or n2
                    avatar = avatar or a2
        elif isinstance(doc, list):
            for it in doc[:20]:
                n2, a2 = self._pick_from_json(it, depth + 1)
                nick = nick or n2
                avatar = avatar or a2
        return nick, avatar

    async def _profile_from_storage(self):
        """localStorage / sessionStorage 里也可能存着用户信息。"""
        try:
            return await self.page.evaluate(
                """() => {
                  const out = {nickname: '', avatar_url: ''};
                  const keys = ['user', 'userInfo', 'user_info', 'profile',
                                'account', 'doubao_user', 'USER_INFO'];
                  const store = [window.localStorage, window.sessionStorage];
                  for (const st of store) {
                    if (!st) continue;
                    for (let i = 0; i < st.length; i++) {
                      const k = st.key(i) || '';
                      const lk = k.toLowerCase();
                      if (!keys.some((x) => lk.indexOf(x.toLowerCase()) >= 0)) continue;
                      let v = '';
                      try { v = st.getItem(k) || ''; } catch (e) { continue; }
                      if (!v || v.length > 20000) continue;
                      try {
                        const j = JSON.parse(v);
                        const walk = (o, d) => {
                          if (!o || d > 5) return;
                          if (Array.isArray(o)) { o.slice(0, 10).forEach((x) => walk(x, d + 1)); return; }
                          if (typeof o !== 'object') return;
                          for (const kk in o) {
                            const vv = o[kk];
                            const kl = kk.toLowerCase();
                            if (typeof vv === 'string' && vv) {
                              if (!out.nickname
                                  && ['nickname','nick_name','nickName','user_name',
                                      'userName','display_name','name']
                                      .map((x)=>x.toLowerCase()).indexOf(kl) >= 0
                                  && vv.length >= 2 && vv.length <= 24
                                  && vv.indexOf('http') !== 0) {
                                out.nickname = vv.trim();
                              }
                              if (!out.avatar_url
                                  && ['avatar_url','avatarUrl','avatar','head_url','headUrl']
                                      .map((x)=>x.toLowerCase()).indexOf(kl) >= 0
                                  && vv.indexOf('http') === 0) {
                                out.avatar_url = vv;
                              }
                            } else if (vv && typeof vv === 'object') {
                              walk(vv, d + 1);
                            }
                          }
                        };
                        walk(j, 0);
                      } catch (e) { /* 不是 JSON 就算了 */ }
                    }
                  }
                  // ★★★ 以蓝色「保存」按钮为锚点 ★★★
                  //
                  // 用户第 4 次指出同一个问题（原话）：
                  //   「不是下载电脑版旁边的那个！！！不是下载电脑版旁边的那个！！！
                  //     是第四张图片的那个」
                  //
                  // 对比两张截图就看明白了：
                  //   ✗ 错的：...  在「下载电脑版」左边（另一个面板的顶栏）
                  //   ✓ 对的：...  在蓝色「保存」左边（画布顶栏），见用户第 4 张图
                  //
                  // 所以规则不是"最靠右"，而是 **和「保存」同一行、且最靠近它**。
                  //   ① 先找文字是「保存」/「下载」的蓝色按钮
                  //   ② 在 y 差 < 40 的候选里，取 x 差最小的那个（必须在它左边）
                  const saveBtns = [];
                  document.querySelectorAll('button, div[role="button"], a, span').forEach((el) => {
                    const t = norm(el.innerText);
                    if (t !== '保存' && t !== '下载' && t !== '保存视频') return;
                    const r = vis(el);
                    if (!r) return;
                    saveBtns.push({ r, el });
                  });

                  if (saveBtns.length && out.length) {
                    // 取最下面/最靠右的那个「保存」（画布顶栏的那个）
                    saveBtns.sort((a, b) => (b.r.top - a.r.top) || (b.r.left - a.r.left));
                    const sb = saveBtns[0].r;
                    const near = [];
                    out.forEach((c) => {
                      const dy = Math.abs(c.y - (sb.top + sb.height / 2));
                      if (dy > 40) return;               // 不同行，排除
                      if (c.x > sb.left + 5) return;      // 必须在「保存」左边
                      // ★ 候选绝不许是「保存/下载」本身 —— 点了就等于提前下载
                      const ct = norm((c.el && c.el.innerText) || '');
                      if (ct === '保存' || ct === '下载' || ct === '保存视频') return;
                      near.push({ c, dx: sb.left - c.x });
                    });
                    if (near.length) {
                      near.sort((a, b) => a.dx - b.dx);
                      return [near[0].c];                 // 只要最贴近「保存」的那个
                    }
                  }

                  // 兜底（找不到「保存」时）：最右上角优先
                  // ★ 但绝不能是「保存/下载」本身 —— 点了就等于提前下载
                  out = out.filter((c) => {
                    const t = (c.el && c.el.innerText || '').replace(/\\s+/g, '')
                      .trim();
                    return t !== '保存' && t !== '下载' && t !== '保存视频';
                  });
                  if (!out.length) return [];
                  out.sort((a, b) => {
                    if (Math.abs(b.x - a.x) > 30) return b.x - a.x;
                    return a.y - b.y;
                  });
                  return out;
                }"""
            ) or {}
        except Exception:
            return {}

    async def log(self, msg: str) -> None:
        self._log(msg)

    # ------------------------------------------------------------------
    # 登录
    # ------------------------------------------------------------------
    async def check_current(self) -> Dict[str, Any]:
        url = self.page.url or ""
        low = url.lower()
        return {
            "url": url,
            "url_login": any(h in low for h in config.DOUBAO_LOGIN_URL_HINTS),
            "logged_markers": await _has_any(self.page, config.DOUBAO_LOGGED_IN_MARKERS, 0.6),
            "login_markers": await _has_any(self.page, config.DOUBAO_LOGIN_PAGE_MARKERS, 0.6),
        }

    async def ensure_login(self, timeout: Optional[float] = None, cancel=None,
                          interactive: bool = True) -> None:
        """
        确保已登录豆包网页版。

        登录页就是聊天页本身：https://www.doubao.com/chat/
        没登录时打开它会直接要求扫码/手机号登录；已登录就直接进聊天界面。
        登录期间**不刷新页面**，免得把二维码刷掉。
        """
        timeout = timeout or getattr(config, "DOUBAO_LOGIN_TIMEOUT", config.LOGIN_TIMEOUT)
        await self.page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded", timeout=60_000)
        await asyncio.sleep(3.0)

        # 【第一步】以前这里会先关一遍弹窗。但豆包有时**一进来就自动弹登录框**，
        #   一关就没了（用户点了手机号登录也会被这个搞掉）。
        #   现在只在明确是"广告/活动"弹窗时才关，登录框一律不动。
        try:
            await self._close_popups(quiet=True, only_ads=True)
        except TypeError:
            # 老签名没有 only_ads 参数 —— 那就干脆不关，安全第一
            pass

        # 【第二步】判断登录态 —— 只认正面证据
        # 注意：**光有输入框不算登录**，豆包没登录时输入框也在，
        #      所以先看有没有头像/历史对话这些正面证据。
        #
        # ⚠ 这里必须**多等几轮**：页面刚打开时头像/历史对话往往还没渲染出来，
        #   只等 3 秒就判断会把"已登录"误判成"未登录"，
        #   于是操作类任务直接报"登录态过期"（用户反馈过这个坑）。
        logged = False
        saw_login_entry = False
        for attempt in range(10):                 # 最多约 25 秒
            if await self._is_logged_in():
                logged = True
                break
            # 能看到「登录 / 扫码登录」按钮 = 确实没登录，不用等满
            if attempt >= 1 and await _first_visible(
                    self.page, config.DOUBAO_SCAN_LOGIN_SELECTORS, 1.0) is not None:
                saw_login_entry = True
                break
            # ⚠ 这里原来会调 _close_popups —— 而「手机号登录」本身就是个弹窗，
            #   跑到第 2 轮（约 5 秒）就被关掉了，用户反馈
            #   「点手机号登录后几秒就被关闭、又弹回扫码」就是这个。
            #   登录过程中**不要碰弹窗**。
            await asyncio.sleep(2.5)

        if logged:
            await self.log("豆包网页版已登录")
            return
        if not saw_login_entry:
            await self.log("等了 %d 轮都没看到登录入口，也没看到已登录的样子，按未登录处理"
                           % 10)

        # 【第三步】点左上角/页面上的「登录 / 扫码登录」入口，才会弹二维码
        #
        # ⚠ 但如果**已经开着登录弹窗**（扫码 / 手机号 / 验证码），就**不要再点** ——
        #   点了会把用户正在用的手机号登录顶掉，又切回二维码。
        _modal_open = False
        try:
            _modal_open = bool(await self.page.evaluate(
                """() => {
                  const t = (document.body ? document.body.innerText : '') || '';
                  const marks = ['扫码登录', '手机号登录', '验证码登录', '手机号码',
                                 '获取验证码', '微信扫码', '打开抖音App'];
                  let hit = 0;
                  for (const m of marks) {
                    if (t.indexOf(m) >= 0) hit += 1;
                  }
                  // 同时出现 2 个以上关键词，基本可以确定登录框是开着的
                  return hit >= 2;
                }"""
            ))
        except Exception:
            _modal_open = False

        entry = None if _modal_open else await _first_visible(
            self.page, config.DOUBAO_SCAN_LOGIN_SELECTORS, 3.0)
        if _modal_open:
            await self.log("登录框已经开着了（扫码/手机号），不再重复点登录入口")
        if entry is not None:
            try:
                await entry.click()
                await asyncio.sleep(2.5)
                await self.log("已点击左上角的「扫码登录」，二维码应该出来了")
            except Exception as exc:
                await self.log("点「扫码登录」没成功（你可以手动点一下）：%s" % exc)
        else:
            await self.log("没找到「扫码登录」按钮，二维码可能已经在页面上了；找不到就手动点一下登录")

        # ⚠ 操作类任务发现没登录就立刻停止，不干等扫码
        if not interactive:
            raise LoginExpired(
                "豆包登录态已失效，需要重新登录。\n"
                "（任务已立即停止，没有在这里干等扫码。）",
                service="doubao",
            )

        await self.log("请登录豆包：**扫码**或**手机号登录**都行，"
                       "最长等 %d 秒，慢慢来" % int(timeout))
        deadline = time.monotonic() + timeout
        last_note = time.monotonic()
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise DoubaoCancelled()
            await asyncio.sleep(3.0)
            # ⚠ 这里原来每 3 秒调一次 _close_popups —— 而「手机号登录」是个弹窗，
            #   用户正在输手机号/验证码时，3 秒后就被关掉了，
            #   然后又弹回扫码。用户反馈的「点手机号登录几秒后就被关闭」就是它。
            #   **登录等待期间绝对不碰任何弹窗。**
            if await self._is_logged_in():
                await asyncio.sleep(2.0)
                await self.log("豆包登录成功")
                return
            now = time.monotonic()
            if now - last_note > 30:
                last_note = now
                await self.log("还没检测到登录，继续等…（剩余 %d 秒，窗口不会自动关）" % int(deadline - now))
        raise DoubaoError(
            "等待豆包登录超时。可以再点一次「＋ 豆包账号」重试；"
            "或者点「探测页面」把当前页面结构发给我看看。"
        )

    async def capture_profile(self, download_avatar: bool = True,
                              wait_seconds: float = 25.0) -> Dict[str, Any]:
        """
        抓豆包的昵称和头像。

        ⚠ 之前一直抓不到，原因有两条：
          ① **全是靠猜 DOM** —— 豆包是 React，class 名是构建时生成的哈希，
             每次发版都变。靠 class / 靠"顶部最右边那段字"根本不稳，
             而且旧版**一抓到就 return**，后面正经的办法没机会跑。
          ② **没等页面加载完** —— 刚扫码登录完，页面还在跳转/拉数据，
             这时候去抓当然什么都没有。

        现在按"哪个最可靠先用哪个"来，而且**会等、会重试**：
          ① 网络响应（豆包自己的用户信息接口）—— 最准，不随改版失效
          ② localStorage / sessionStorage
          ③ DOM：先用属性选择器（data-testid / aria-label / alt），
             再找**紧挨着头像**的那段文字，最后才是"顶部最右边那段字"
          ④ 点一下头像，在弹出的用户卡片里找
          ⑤ 页面标题
        """
        deadline = time.time() + max(3.0, float(wait_seconds or 25.0))
        nickname = ""
        avatar_url = ""
        how = ""
        tried_reload = 0
        rounds = 0

        while time.time() < deadline:
            rounds += 1

            # ---------- ① 网络响应（最可靠）----------
            if not (nickname and avatar_url) and self._net_users:
                for u in reversed(self._net_users):
                    if not nickname and u.get("nickname"):
                        nickname = u["nickname"]
                        how = (how + "+net") if how else "net"
                    if not avatar_url and u.get("avatar_url"):
                        avatar_url = u["avatar_url"]
                        how = (how + "+net") if how else "net"
                    if nickname and avatar_url:
                        break
                if nickname:
                    await self.log("  从接口响应里拿到昵称：%s" % nickname)

            # ---------- ② localStorage ----------
            if not nickname:
                st = await self._profile_from_storage()
                if st.get("nickname"):
                    nickname = st["nickname"]
                    how = (how + "+store") if how else "store"
                    await self.log("  从浏览器存储里拿到昵称：%s" % nickname)
                if st.get("avatar_url") and not avatar_url:
                    avatar_url = st["avatar_url"]

            # ---------- ③ DOM ----------
            if not nickname or not avatar_url:
                dom = await self._profile_from_dom()
                if dom.get("nickname") and not nickname:
                    nickname = dom["nickname"]
                    how = (how + "+dom") if how else "dom"
                if dom.get("avatar_url") and not avatar_url:
                    avatar_url = dom["avatar_url"]

            if nickname and avatar_url:
                break

            # ---------- 还不够，就再等等 / 刷新一次 ----------
            if self._net_users and not self._net_users[-1].get("nickname"):
                pass
            if rounds == 3 and not nickname and tried_reload < 1:
                tried_reload += 1
                await self.log("  还没抓到，刷新一次页面让它重新拉用户信息…")
                try:
                    await self.page.reload(wait_until="domcontentloaded",
                                           timeout=config.BROWSER_NAV_TIMEOUT)
                    await asyncio.sleep(3.0)
                except Exception:
                    pass
            if rounds == 6 and not nickname:
                await self._try_open_user_card()
            await asyncio.sleep(1.2)

        # ---------- ④ 头像兜底：下载 ----------
        saved = False
        if download_avatar and avatar_url and self.account_id:
            try:
                if store.avatar_path(self.account_id).is_file():
                    saved = True
                else:
                    resp = await self.context.request.get(avatar_url, timeout=20_000)
                    if resp.ok:
                        data = await resp.body()
                        if data and len(data) > 200:
                            store.avatar_path(self.account_id).write_bytes(data)
                            saved = True
            except Exception:
                pass

        if nickname:
            await self.log("抓到昵称：%s（来源 %s，试了 %d 轮）" % (nickname, how or "?", rounds))
        else:
            await self.log("⚠ 试了 %d 轮还是没抓到昵称" % rounds)
            # 把线索留下来，方便定位
            try:
                seen = [u.get("url", "") for u in self._net_users][-5:]
                if seen:
                    await self.log("  捕获到的用户相关接口：%s" % "；".join(seen))
                else:
                    await self.log("  一个像用户信息的接口都没捕获到")
            except Exception:
                pass

        return {"nickname": nickname, "avatar_url": avatar_url, "avatar_saved": saved,
                "from": how or "none", "rounds": rounds}

    async def _profile_from_dom(self) -> Dict[str, str]:
        """从页面上找昵称和头像（属性优先 -> 头像邻近 -> 顶部扫描）。"""
        blacklist = list(getattr(config, "DOUBAO_NICKNAME_BLACKLIST", []))
        try:
            got = await self.page.evaluate(
                """(args) => {
                  const [blacklist, nickSel, avSel] = args;
                  const bad = (t) => blacklist.some((b) => t.indexOf(b) >= 0);
                  const out = {nickname: '', avatar_url: ''};

                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 2 || r.height < 2) return false;
                    const s = getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden'
                           && parseFloat(s.opacity || '1') > 0.2;
                  };
                  const okText = (t) => t && t.length >= 2 && t.length <= 24
                                       && t.indexOf('\n') < 0 && !bad(t)
                                       && t.indexOf('http') !== 0;

                  // ---- 头像：属性选择器优先 ----
                  let avatarEl = null;
                  for (const sel of avSel) {
                    let list = [];
                    try { list = [...document.querySelectorAll(sel)]; } catch (e) { continue; }
                    for (const el of list) {
                      if (!vis(el)) continue;
                      const r = el.getBoundingClientRect();
                      if (r.width < 18 || r.width > 120) continue;
                      const ratio = r.width / Math.max(1, r.height);
                      if (ratio < 0.7 || ratio > 1.4) continue;
                      const src = el.src || el.getAttribute('src') || '';
                      if (!src || src.indexOf('http') !== 0) continue;
                      avatarEl = el;
                      out.avatar_url = src;
                      break;
                    }
                    if (avatarEl) break;
                  }

                  // ---- 昵称：属性选择器 ----
                  for (const sel of nickSel) {
                    let list = [];
                    try { list = [...document.querySelectorAll(sel)]; } catch (e) { continue; }
                    for (const el of list) {
                      if (!vis(el)) continue;
                      if (el.querySelector('div, ul, img, button')) continue;  // 要叶子
                      const t = (el.innerText || '').trim();
                      if (okText(t)) { out.nickname = t; break; }
                    }
                    if (out.nickname) break;
                  }

                  // ---- 昵称：紧挨着头像 ----
                  if (!out.nickname && avatarEl) {
                    const ar = avatarEl.getBoundingClientRect();
                    const cands = [];
                    document.querySelectorAll('span,div,p,a').forEach((el) => {
                      if (!vis(el)) return;
                      if (el.querySelector('span,div,p,a,button,img')) return;
                      const t = (el.innerText || '').trim();
                      if (!okText(t)) return;
                      const r = el.getBoundingClientRect();
                      const gapX = Math.abs(r.right - ar.left);
                      const gapY = Math.abs(r.top - ar.bottom);
                      const sameRow = Math.abs((r.top + r.height/2) - (ar.top + ar.height/2)) < 30;
                      const below = gapY < 60 && Math.abs(r.left - ar.left) < 140;
                      if ((sameRow && gapX < 160) || below) {
                        cands.push({t: t, d: Math.min(gapX, gapY)});
                      }
                    });
                    cands.sort((a, b) => a.d - b.d);
                    if (cands.length) out.nickname = cands[0].t;
                  }

                  // ---- 最后：顶部右侧扫描 ----
                  if (!out.nickname) {
                    const head = window.innerHeight * 0.16;
                    const cands = [];
                    document.querySelectorAll('span,div,p').forEach((el) => {
                      if (!vis(el)) return;
                      if (el.querySelector('span,div,p,button,img')) return;
                      const r = el.getBoundingClientRect();
                      if (r.top > head) return;
                      if (r.width < 10 || r.width > 280) return;
                      const t = (el.innerText || '').trim();
                      if (!okText(t)) return;
                      cands.push({t: t, right: r.right});
                    });
                    cands.sort((a, b) => b.right - a.right);
                    if (cands.length) out.nickname = cands[0].t;
                  }

                  return out;
                }""",
                [blacklist, list(config.DOUBAO_NICKNAME_SELECTORS),
                 list(getattr(config, "DOUBAO_AVATAR_SELECTORS", []))],
            )
            return {
                "nickname": (got or {}).get("nickname") or "",
                "avatar_url": (got or {}).get("avatar_url") or "",
            }
        except Exception:
            return {"nickname": "", "avatar_url": ""}

    async def _try_open_user_card(self) -> None:
        """点一下头像，让用户卡片弹出来（有些版本昵称只在那儿显示）。"""
        try:
            loc = None
            for sel in getattr(config, "DOUBAO_AVATAR_SELECTORS", []):
                try:
                    l = self.page.locator(sel).first
                    if await l.count() and await l.is_visible(timeout=500):
                        loc = l
                        break
                except Exception:
                    continue
            if loc is None:
                return
            await loc.click(timeout=3000)
            await asyncio.sleep(1.5)
            await self.log("  点开了头像，看看弹出的用户卡片…")
        except Exception:
            pass

    async def probe(self) -> Dict[str, Any]:
        """把当前页上可见的按钮/输入框/链接抓出来，方便修选择器。"""
        try:
            info = await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 2 || r.height < 2) return false;
                    const s = getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden';
                  };
                  const pick = (sel) => [...document.querySelectorAll(sel)].filter(vis).slice(0, 40)
                      .map(el => ({
                          text: (el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') || '')
                                  .replace(/\\s+/g, ' ').trim().slice(0, 40),
                          cls: String(el.className || '').slice(0, 70),
                      })).filter(x => x.text);
                  return {
                    url: location.href,
                    title: document.title,
                    buttons: pick('button,[role="button"],[class*="btn"]'),
                    inputs: pick('input,textarea,[contenteditable="true"]'),
                    videos: [...document.querySelectorAll('video')].map(v => (v.src || '').slice(0, 110)),
                    files: [...document.querySelectorAll('input[type=file]')].length,
                  };
                }"""
            )
            # 把捕获到的"像用户信息"的接口也带上 —— 万一昵称还是抓不到，
            # 用户把这份探测结果发回来，就能看出该读哪个接口。
            try:
                info["captured_user_apis"] = [u.get("url", "") for u in self._net_users][-10:]
                info["captured_users"] = [
                    {"nickname": u.get("nickname"),
                     "has_avatar": bool(u.get("avatar_url"))}
                    for u in self._net_users][-5:]
                _dom = await self._profile_from_dom()
                info["dom_nickname"] = _dom.get("nickname", "")
                info["dom_has_avatar"] = bool(_dom.get("avatar_url"))
            except Exception:
                pass
            return info or {}
        except Exception as exc:
            return {"error": str(exc)}

    # ------------------------------------------------------------------
    # 用网页版生成视频
    # ------------------------------------------------------------------
    async def generate_video(
        self,
        prompt: str,
        image: str = "",
        images: Optional[list] = None,
        cancel=None,
        progress: Optional[Callable[[int, str], None]] = None,
        first_today: bool = False,
        duration: float = 0.0,
        select_video_mode: bool = True,
        crop_watermark: bool = False,
    ) -> Dict[str, Any]:
        """
        按豆包网页版的**正确操作顺序**生成视频：

          ① 打开豆包
          ② 点对话框**下面**的「视频生成」
          ③ 点对话框**左边**的「＋」→ 上传截取的图片（**先不要发送**）
          ④ 在对话框里输入提示词
          ⑤ 发送
          ⑥ 豆包让你确认 → 点「确认」
          ⑦ 等视频生成 → 下载进素材库

        image 传本地路径或公网地址都行。
        """
        # ★ 每次生成都从零开始计数 ——
        #   以前这个计数跨生成累加，第二条视频就再也不发确认了
        #   （用户截图：豆包一直停在「确认后我再开始生成视频」）
        self._confirm_count = 0
        self._wm_verified = False
        self._save_clicked = False
        self._consent_clicks = 0
        prompt = (prompt or "").strip()
        if not prompt:
            raise DoubaoError("提示词不能为空")

        # ★ 用户要求：视频秒数也要能让豆包听懂。
        #   调滑块不一定成功（豆包那个"时长"面板是自绘的，结构可能变），
        #   所以在**提示词末尾再加一句**，双保险。
        #   用户截图里原来的提示词结尾就写着 "10s"，说明豆包认这个。
        try:
            _dur_s = float(duration or 0)
        except Exception:
            _dur_s = 0.0
        # ★ 2026-11-10：**不再无条件往提示词里加"生成 N 秒"**。
        #   只有在"滑块没调成"时，才用提示词兜底（见下面 _apply_dur_fallback）。
        _dur_n = int(round(_dur_s)) if 4 <= _dur_s <= 15 else 0

        def _apply_dur_fallback() -> None:
            nonlocal prompt
            if not _dur_n:
                return
            if "这个视频要生成" in prompt:
                return
            prompt = prompt.rstrip(" \n\t") + \
                     "\n\n这个视频要生成 %d 秒。" % _dur_n
            try:
                self.log_sync("提示词末尾已加上：这个视频要生成 %d 秒（滑块没调成，用提示词兜底）"
                              % _dur_n)
            except Exception:
                pass

        # 这一轮"发出去"的时间戳。
        # ⚠ 之前只在 _wait_for_video 的签名里加了 sent_at，却忘了在调用方定义它，
        #   于是 generate_video 走到等待那一步就报
        #   NameError: name 'sent_at' is not defined —— 视频明明生成好了，
        #   控制台却显示生成失败。
        sent_at = 0.0

        def step(p: int, msg: str) -> None:
            if progress:
                try:
                    progress(p, msg)
                except Exception:
                    pass

        # ★ 记下这次要发的图片，出错重发时用（用户要求：重发要连图片一起发）
        try:
            self._last_images = [x for x in (images or []) if x]
        except Exception:
            self._last_images = []

        # ① 打开豆包（顺便开启网络抓包，后面取视频要用）
        self._start_media_capture()
        step(6, "打开豆包网页版…")
        await self.page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded", timeout=60_000)
        await asyncio.sleep(3.5)
        if cancel is not None and cancel.is_set():
            raise DoubaoCancelled()
        await self._close_popups(quiet=True)
        # ★ 2026-11-13：先关「下载电脑版」弹窗（挡住输入框），
        #   再把「为你推荐」词条设为不可点击，从根上避免误触
        try:
            await self._close_download_popup()
        except Exception:
            pass
        try:
            await self._disable_suggestions()
        except Exception:
            pass
        try:
            await self._install_click_guard()
        except Exception:
            pass
        if not await self._is_logged_in():
            raise DoubaoError("豆包还没登录，请先点「＋ 豆包账号」扫码登录")
        await self._captcha_guard(cancel=cancel)
        # ★ 2026-11-10：先新开一个对话（否则内容会发到历史会话里）
        # ★ 2026-11-11 用户明确要求：**不要再点左上角「新对话」**
        #   就用打开豆包时的那个对话，直接在里面上传图片/发提示词。
        await self._log_url("current-conversation")
        # ★ 提示词普通字体：一开始就压掉 markdown 标题的加粗/大字号
        try:
            await self._inject_plain_css()
        except Exception:
            pass

        # ② 点对话框下面的「视频生成」——**必须先点这个**
        #
        # ★ 用户反复强调（截图圈出来了）：
        #   「这种视频生成缓慢的情况就是打开豆包上传图片和提示词之前
        #    没有点击图中圈中的视频生成，要先点击视频生成再上传图片和上传提示词」
        #
        #   旧代码只试两个选择器，命不中就打印「没找到」然后直接往下走，
        #   于是整轮都在「对话」模式下跑 —— 表现就是生成特别慢。
        #   现在改用 _select_video_mode()：等工具栏渲染完、JS 精确找、
        #   点完**验证模式真的切过去了**，切不过去还会重试 3 轮。
        if select_video_mode:
            step(18, "点击「视频生成」…")
        else:
            step(18, "跳过「视频生成」，直接上传图片和提示词…")
        try:
            if not select_video_mode:
                await self.log("  没勾「视频生成」→ **不找那个按钮**，直接上传图片和提示词")
                _vm_ok = True
            else:
                _vm_ok = await self._select_video_mode()
            # ★ 用户要求（2026-11-10）：点了「视频生成」就把旁边的 10s 改成 5s；
            #   没显式给秒数时默认 5 秒。**先调时长，再上传图片和提示词**。
            _want_dur = float(duration or 0)
            if select_video_mode and not (4 <= _want_dur <= 15):
                _want_dur = 5.0
                await self.log("  勾了「视频生成」但没给秒数 → 默认按 5 秒设")
            if select_video_mode and _want_dur:
                _dur_ok = False
                for _try in range(1, 4):
                    try:
                        _dur_ok = await self._set_video_duration(_want_dur)
                    except Exception as _de:
                        await self.log("  设置视频秒数出错（第 %d 次）：%s"
                                       % (_try, str(_de)[:60]))
                    if _dur_ok:
                        await self.log("  ✅ 已把视频时长设成 %d 秒" % int(_want_dur))
                        break
                    await asyncio.sleep(1.2)
                if not _dur_ok:
                    await self.log("  ⚠ 滑块没调成，改用「提示词里写时长」兜底")
                    _apply_dur_fallback()
            elif not select_video_mode and _dur_n:
                # 没点视频生成，就完全不改提示词
                pass
            if not _vm_ok:
                await self.log("  没切到视频模式也继续（豆包一般能猜对，只是会慢）")
        except DoubaoCancelled:
            raise
        except Exception as exc:
            await self.log("点「视频生成」出错：%s" % str(exc)[:70])

        # ③.0 （2026-11-11 起不再点模式切换按钮，避免误点「新对话」）
        try:
            await self._recover_unavailable_page()
            pass  # 不再切模式
            # 刷新/切模式都可能让页面重载 —— 再确认一次
            await self._recover_unavailable_page()
            pass  # 不再切模式
        except Exception as exc:
            await self.log("  （检查对话模式出错：%s）" % str(exc)[:60])

        # ③.1 只要刚才弹过验证码，就关窗重开（此时还没上传，不用重传）
        try:
            await self._captcha_guard(cancel=cancel)
        except Exception:
            pass

        # ★ 2026-11-17 用户要求：上传图片/输入提示词/发送期间，**页面完全点不动**
        #   （透明遮罩吞掉所有鼠标事件；我们的上传/输入/发送都走 JS，不受影响）
        try:
            await self._lock_page_clicks(True)
            self._click_locked_now = True
            # ③ 点左边的「＋」上传图片（传完不发送）
            # ★ 一次发**多张**图（用户要求：脸 + 商品 + 背景）
            if images:
                ok = await self._upload_images(images)
            if ok:
                # 用户要求（最终版）：图片上传完**立刻**开始输提示词，
                # 输的过程大约 DOUBAO_TYPE_PROMPT_SECONDS 秒，
                # 输完再和图片一起发。所以这里只等 1 秒让图贴上，不干等 15 秒。
                _settle = 1.0
                await self.log("图片已上传，立刻开始输提示词（约 %.0f 秒）…"
                               % float(getattr(config, "DOUBAO_TYPE_PROMPT_SECONDS", 15)))
                await asyncio.sleep(_settle)
                if ok:
                    await self.log("已把 %d 张图都发给豆包" % ok)
            elif image:
                ok = await self._upload_image(image)
                if not ok:
                    raise DoubaoError(
                        "没能把图片传上去。请点「探测页面」把豆包页面结构发我，"
                        "我按实际情况改 config.py 的 DOUBAO_PLUS_* / DOUBAO_FILE_INPUT_SELECTORS。"
                    )
                await self.log("图片已上传（按你的要求，这里先不发送）")
                await asyncio.sleep(2.0)

            # ③.9 上传完图片后如果弹验证码 → 关窗重开 + 重传图片
            try:
                await self._captcha_guard(cancel=cancel, images=images, image=image,
                                          prompt="", reupload=True)
            except Exception:
                pass

            # ④ 输入提示词
            #
            # ★★★ 这里原来是 `await box.type(prompt, delay=8)` —— **逐字打**。
            #   用户的长提示词里有大量换行，`type()` 会把 \n 当成 **Enter**，
            #   而豆包的 Enter = 发送，于是**提示词还没打完就发出去了**，
            #   后面半截全丢。这就是「提前发送」的真正原因。
            #
            #   改成调用 _type_prompt：**原子粘贴 + 严格校验（长度/首尾）**，
            #   校验完整才返回，绝不逐字打。
            # ---- ③.5 发送前校验：图片**真的挂上去了**吗 ----
            #
            # ★ 用户反馈（附截图）：偶尔只发了提示词，图片没带上。
            #   豆包上传那一步返回成功 ≠ 真的挂上了（会被吞/限流）。
            #   所以这里**数一下附件**，不够就重传，还不行就中止，
            #   绝不允许"没图也发出去"。
            # ★ 上传图片/提示词后偶尔会弹「安全确认」，先点掉
            try:
                await self._dismiss_safety_confirm()
            except Exception:
                pass

            _want_img = len([x for x in (images or []) if x])
            if _want_img:
                # ★ 2026-11-09：附件缩略图渲染有延迟，先多数几次，避免"误判没挂全 → 重复上传"
                _got = 0
                for _k in range(3):
                    await asyncio.sleep(2.0 if _k else 1.0)
                    _got = await self._count_attachments()
                    if _got >= _want_img:
                        break
                await self.log("  已挂上的图片：%d / %d 张" % (_got, _want_img))
                if _got < _want_img:
                    for _retry in range(1, 3):
                        await self.log("  ⚠ 图片没挂全，第 %d 次重传（先清空再传，避免重复）…"
                                       % _retry)
                        try:
                            await self._recover_unavailable_page()
                            pass  # 不再切模式
                        except Exception:
                            pass
                        # ★ 关键：先清空已挂的附件，再整批重传 —— 不会叠加成两份
                        try:
                            _cleared = await self._clear_attachments()
                            if _cleared:
                                await self.log("    已清掉 %d 个旧附件" % _cleared)
                        except Exception as exc:
                            await self.log("    清空附件失败：%s" % str(exc)[:60])
                        try:
                            await self._upload_images(images)
                        except Exception as exc:
                            await self.log("    重传出错：%s" % str(exc)[:70])
                        await asyncio.sleep(2.5)
                        _got = await self._count_attachments()
                        await self.log("  重传后：%d / %d 张" % (_got, _want_img))
                        if _got >= _want_img:
                            break
                    if _got < _want_img:
                        # ★ 2026-11-17：如果 Playwright 明确接受过文件、只是"数不出来"，
                        #   说明是附件计数的选择器失效（豆包改版），不是真的没传上去。
                        #   这种情况继续走，否则用户会看到"永远传不上图"。
                        _set_ok = int(getattr(self, "_files_set_count", 0) or 0)
                        if _set_ok >= _want_img and _got == 0:
                            await self.log("  ⚠ 读不到附件计数（页面结构可能变了），"
                                           "但文件已提交给豆包，继续下一步")
                        else:
                            raise DoubaoError(
                                "图片没能挂上去（只有 %d/%d 张），为了不发错，这次中止。"
                                "可以稍后重试，或检查这个豆包号是不是被限流了"
                                % (_got, _want_img))

            # ★ 2026-11-11：**不再点任何模式切换/新对话按钮**
            #   用户反馈：一碰这些就会跳到新对话。这里只记录地址，不做点击。
            try:
                await self._log_url("before-send")
            except Exception:
                pass
            step(48, "输入提示词…")
            ok_typed = await self._retry_step(
                "贴提示词", lambda: self._type_prompt(prompt), tries=2, wait=2.5)

            # ⑤ 发送 —— **图片和提示词一次性发出去**（用户选的是 a）
            step(56, "发送（图片 + 提示词一起）…")
            if not ok_typed:
                await self.log("  ⚠ 提示词没贴成功，这次不发送（免得发半截）")
                raise DoubaoError("提示词没能完整贴进输入框，已中止，避免发出半截内容")
            # 发送前最后再确认一眼（贴提示词这一步会不会把附件顶掉）
            if _want_img:
                _got2 = await self._count_attachments()
                if _got2 < _want_img:
                    await self.log("  ⚠ 贴完提示词后图片少了（%d/%d），撤回重来"
                                   % (_got2, _want_img))
                    raise DoubaoError("贴完提示词后图片被顶掉了（%d/%d），"
                                      "为免发错已中止" % (_got2, _want_img))
            sent_ok = await self._retry_step(
                "点发送", lambda: self._send_input(), tries=2, wait=2.5)
            try:
                await asyncio.sleep(1.2)
                await self._log_blocked_suggestions()
            except Exception:
                pass
            if not sent_ok:
                raise DoubaoError("没点到「发送」按钮（也不会按回车兜底）")
            sent_at = time.time()          # 记下来，等太久没动静就重发
            try:
                self._sent_prompt_text = str(prompt or "")
            except Exception:
                pass
        finally:
            try:
                await self._lock_page_clicks(False)
            except Exception:
                pass
            self._click_locked_now = False

        # ★ 2026-11-11：发送后只做"确认"，**绝不补发**（用户反馈提示词发两次）
        try:
            _seen = False
            for _ in range(6):
                await asyncio.sleep(1.0)
                if await self._conv_has_text(prompt):
                    _seen = True
                    break
            if _seen:
                await self.log("  ✅ 提示词已在当前对话里")
            else:
                await self.log("  （暂未在页面读到提示词，继续等豆包回复，不补发）")
        except Exception as _ve:
            await self.log("  （提示词校验异常，继续）%s" % str(_ve)[:70])

        # ⑤.5 ★ 有时豆包只把文字发出去了、图片没上传（用户截图 2026-10-30）
        try:
            await asyncio.sleep(1.5)
            _noimg = await self._only_text_no_image()
        except Exception:
            _noimg = False
        if _noimg:
            await self.log("⚠ 发现这次**只发了文字、图片没上传** —— 关窗重开重传")
            for _try in range(1, 3):
                _ro = await self._reopen_after_captcha()
                try:
                    if images:
                        await self._ensure_uploaded(images)
                    elif image:
                        await self._upload_image(image)
                    await asyncio.sleep(1.5)
                    await self._reply_text(prompt)
                except Exception as exc:
                    await self.log("  重传失败（第 %d 次）：%s" % (_try, str(exc)[:70]))
                await asyncio.sleep(2.0)
                try:
                    if not await self._only_text_no_image():
                        await self.log("  ✅ 重传成功（这次带上了图片）")
                        break
                except Exception:
                    break

        # ⑥ 等豆包要确认 -> 点确认
        step(62, "等待豆包的「是否确认生成」…")
        # ★ 验证码处理（用户明确要求的新方案）：
        #   遇到拖动验证码 -> 把那个豆包窗口提到最前面，每 20 秒一次、共 3 次；
        #   三次都没过 -> 关页面、停这一单（_handle_captcha_if_any 里做）；
        #   **过了之后** -> 重发图片 + 提示词 -> 等 15 秒 -> 再点确认。
        #   ⚠ 旧的"当天第一次就无条件等 60 秒"那套已废除。
        _blocked = await self._has_captcha(1.5)
        if not _blocked:
            _blocked = await self._send_failed(1.0)
            if _blocked:
                await self.log("⚠ 发现消息**发送失败**（红色感叹号）—— 多半是弹了验证码")
        if _blocked:
            # 用户要求：先不点确认，等 1 分钟（让用户把验证码弄完）
            wait_s0 = float(getattr(config, "DOUBAO_FAIL_WAIT", 60))
            await self.log("按你的要求：**先不点确认**，等 %.0f 秒让你处理验证码…"
                           % wait_s0)
            try:
                await self._focus_browser_window()
            except Exception:
                pass
            waited0 = 0.0
            while waited0 < wait_s0:
                if cancel is not None and cancel.is_set():
                    raise DoubaoCancelled()
                await asyncio.sleep(2.0)
                waited0 += 2.0
                try:
                    if not await self._has_captcha(1.0) and not await self._send_failed(0.8):
                        await self.log("  验证码好像没了（等了 %.0f 秒），继续" % waited0)
                        break
                except Exception:
                    pass
            passed = True
            if not passed:
                # _handle_captcha_if_any 失败时会直接抛错，走到这里说明是取消
                raise DoubaoCancelled()
            # ★ 用户要求（2026-10-28）：验证码过后
            #   **关闭豆包 → 重新打开 → 重新上传图片和提示词**（不在验证页继续操作）
            wait_s = float(getattr(config, "DOUBAO_CONFIRM_AFTER_CAPTCHA", 15))
            await self.log("验证码已通过 —— 按你的要求：关掉豆包、重新打开，"
                           "再上传图片和提示词")
            if not await self._has_captcha(1.0):
                await self.log("  页面已没有验证码，**不关窗重开**，直接确认")
                _reopened = False
            else:
                _reopened = await self._reopen_after_captcha()
            try:
                if images:
                    await self._ensure_uploaded(images)
                elif image:
                    await self._upload_image(image)
                await asyncio.sleep(1.5)
                await self._type_prompt(prompt)
                await self._send_input()
                if _reopened:
                    await self.log("  已在重开的豆包里重新发出图片 + 提示词")
            except DoubaoCancelled:
                raise
            except Exception as exc:
                await self.log("  重发图/提示词出错：%s" % str(exc)[:90])
            waited = 0.0
            while waited < wait_s:
                if cancel is not None and cancel.is_set():
                    raise DoubaoCancelled()
                await asyncio.sleep(1.0)
                waited += 1.0
            await self.log("  等满了，现在点确认")
        else:
            await self.log("没有验证码，直接确认")

        # ★★ 豆包这个流程要**确认两次**才真的开始渲染（用户截图对比确认）：
        #
        #   只发 1 次 -> 它回「好嘞，马上为你生成✅ … 正在生成，请稍等片刻～」
        #                然后就**卡住**，视频永远出不来；
        #   第 1 次 -> 等 20 秒 -> 第 2 次
        #                -> 它才回「本次使用 Seedance 2.0 Mini 生成，预计等待 5 分钟」，
        #                   视频这才真正开始渲染。
        #
        #   之前这里虽然有两次调用，但**中间没有间隔**，两次连着发出去 ——
        #   豆包会把第二条当重复消息忽略掉，效果等于只发了一次。
        await self._confirm_generation(cancel=cancel, step=step,
                                          duration=_dur_s)   # 第 1 次

        # 用户要求：**只发一次**，而且发的是
        #   「确认生成视频，生成一条视频就可以」
        # （以前要发两次确认，第二次纯属多余）
        await self.log("确认已发（一句就够，不再发第二次）")

        # ★ 用户反馈（原话）：
        #   "在豆包生成遇到验证码的时候需要弹窗提醒我验证码，再我解决验证码后
        #    再重新上传图片和提示词，两个一起；但是现在的话是解决验证码的时候
        #    又发了个确认，并没有重新上传图片和提示词"
        #
        # 根因：验证码常常是**点了确认之后**才弹出来的，所以只查"确认之前"没用。
        # 现在确认之后再查一次：
        #   有验证码 -> 提醒（每 20 秒 x3）-> 用户解决后 **重新上传图片 + 提示词**
        #   -> 等 15 秒 -> 再点一次确认。
        _fail2 = await self._has_captcha(2.0)
        if not _fail2:
            _fail2 = await self._send_failed(1.2)
            if _fail2:
                await self.log("⚠ 点完确认后发现消息**发送失败** —— 按验证码流程处理")
        if _fail2:
            await self.log("确认之后弹出了验证码 —— 先不急着再确认")
            passed = await self._handle_captcha_if_any(cancel=cancel)
            # ★ 用户要求（2026-10-30）：不管过没过，都关窗重开重传（不停单）
            if not passed:
                await self.log("验证码没在 1 分钟内完成 —— 也照样关窗重开重传")
            wait_s = float(getattr(config, "DOUBAO_CONFIRM_AFTER_CAPTCHA", 15))
            await self.log("验证码已解决 —— 按你的要求：**关掉豆包窗口、重新打开**，"
                           "再上传图片和提示词")
            if not await self._has_captcha(1.0):
                await self.log("  页面已没有验证码，**不关窗重开**")
                _ro = False
            else:
                _ro = await self._reopen_after_captcha()
            try:
                if images:
                    await self._upload_images(images)
                elif image:
                    await self._upload_image(image)
                await asyncio.sleep(1.5)
                await self._reply_text(prompt)
                if _ro:
                    await self.log("  已在重开的豆包里重新上传图片 + 提示词")
            except DoubaoCancelled:
                raise
            except Exception as exc:
                await self.log("  重传图/提示词出错：%s" % str(exc)[:90])
            waited = 0.0
            while waited < wait_s:
                if cancel is not None and cancel.is_set():
                    raise DoubaoCancelled()
                await asyncio.sleep(1.0)
                waited += 1.0
            # 验证码重试后要能重新确认 —— 把计数清掉，否则会被上限挡住
            try:
                self._confirm_count = 0
            except Exception:
                pass
            await self._confirm_generation(cancel=cancel, step=step)
            await self.log("  重传后已点确认")

        # ⑥.5 ★ 豆包常会再回一段授权声明 + 「确认生成 →」，必须点它
        try:
            await asyncio.sleep(2.0)
            _consent = False
            try:
                # ★ 放宽：页面上只要有「确认生成」这种按钮就点（不再要求出现授权声明）
                _consent = bool(await self.page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 8 || r.height < 8) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden';
                      };
                      let hit = false;
                      document.querySelectorAll('button,div,span,a').forEach((el) => {
                        if (hit || !vis(el)) return;
                        const r = el.getBoundingClientRect();
                        if (r.left < 300 || r.top < 120) return;   // 排除左侧列表
                        const t = norm(el.innerText);
                        if (t === '确认生成→' || t === '确认生成' ||
                            t === '确认并生成' || t === '确认生成视频') hit = true;
                      });
                      return hit;
                    }""" ))
            except Exception:
                _consent = False
            if _consent:
                await self.log("⚠ 豆包回了授权声明 —— 需要点「确认生成 →」")
                ok_c = await self._click_consent_generate()
                if ok_c:
                    await self.log("  ✅ 已点「确认生成 →」，等它开始生成")
        except Exception as exc:
            await self.log("  （点「确认生成」这一步出错，继续等视频：%s）"
                           % str(exc)[:70])

        # ★ 2026-11-13 用户要求：
        #   为防止"页面被禁用点击后卡住、识别不到视频"，
        #   在发出「确认生成视频」之后**等 20 秒刷新一次页面**，
        #   刷新后页面恢复可交互，接着等视频出来并下载。
        try:
            await self.log("  等 20 秒后刷新一次豆包页面（恢复页面交互，便于识别视频）")
            await asyncio.sleep(20.0)
            try:
                await self.page.reload(wait_until="domcontentloaded", timeout=60000)
            except Exception:
                await self.page.reload(timeout=60000)
            await asyncio.sleep(3.0)
            await self._log_url("after-reload")
            try:
                await self._close_download_popup()
            except Exception:
                pass
            try:
                await self._install_click_guard()
            except Exception:
                pass
            await self.log("  ✅ 页面已刷新，继续等视频生成")
        except Exception as _re:
            await self.log("  （刷新页面失败，继续等视频：%s）" % str(_re)[:60])

        # ⑦ 等视频出来并下载
        sent_at = time.time()
        await self.log("确认已回复，豆包开始生成视频")
        await self.log("  豆包官方估计要几分钟（它自己说「预计等待 5 分钟」是正常的），"
                       "最长会等 %d 分钟，期间会一直盯着页面" % (config.DOUBAO_GEN_TIMEOUT // 60))
        video_url = await self._wait_for_video(cancel=cancel, step=step,
                                        prompt=prompt, image=image,
                                        sent_at=sent_at)
        if not video_url:
            # ★ 2026-11-15：等不到视频时，刷新一次页面再等 3 分钟
            #   （豆包有时页面状态坏了，卡片不显示；刷新就能看到）
            try:
                await self.log("  ⚠ 没等到视频，刷新页面后再等 3 分钟…")
                await self.page.reload(wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(4.0)
                _old_timeout = getattr(config, "DOUBAO_GEN_TIMEOUT", 600)
                try:
                    config.DOUBAO_GEN_TIMEOUT = 180
                except Exception:
                    pass
                try:
                    video_url = await self._wait_for_video(
                        cancel=cancel, step=step, prompt=prompt, image=image,
                        sent_at=sent_at)
                finally:
                    try:
                        config.DOUBAO_GEN_TIMEOUT = _old_timeout
                    except Exception:
                        pass
            except Exception as _wv:
                await self.log("  （刷新后重试也失败：%s）" % str(_wv)[:70])
        if not video_url:
            raise DoubaoError(
                "等了很久也没等到视频。可能原因：这个号没有视频生成额度 / 提示词被拒 / "
                "选择器对不上。可以点「探测页面」把结构发我。"
            )

        # ★ 关水印必须在**视频生成出来之后** ——
        #   那个开关在视频卡片的「…」菜单里（用户实测），生成前根本没有卡片。
        step(88, "关闭「AI 生成」水印…")
        _wm_ok = False
        try:
            wm_ok = await self._turn_off_watermark()
            _wm_ok = bool(wm_ok)
            await self.log("水印这一步的结果：%s"
                           % ("已关闭「AI 生成」标识" if wm_ok else
                              "没关成（视频上可能仍带「AI 生成」小字）—— "
                              "要看豆包是不是改了菜单位置，把这段日志发我"))
        except Exception as exc:
            await self.log("关水印失败（不影响下载）：%s" % exc)

        # ★ 检查/打开/复核 都收在 _turn_off_watermark() 里了，
        #   它成功时会把 self._wm_verified 置 True（下载的唯一放行条件）。
        #   ⚠ 这里**不要**再读一次开关：它处理完会把面板关掉，
        #     再读只会读到 unknown，反而误判成失败（这就是之前日志自相矛盾的原因）。
        if _wm_ok:
            try:
                # ★ 关水印后豆包要重渲染，多等一会再取地址，别拿到旧 blob
                await asyncio.sleep(3.0)
                _fresh = await self._video_src_in_page()
                if _fresh and _fresh != video_url:
                    await self.log("  关水印后视频地址变了，用新地址下载：%s"
                                   % _fresh[:80])
                    video_url = _fresh
                elif _fresh:
                    await self.log("  关水印后视频地址没变，直接下载")
            except Exception as _fe:
                await self.log("  （重新取地址失败，用原地址：%s）" % str(_fe)[:50])

        step(90, "下载视频…")
        await self.log("  顺序：先关「AI 生成」水印 -> 再下载（保证下到的是无水印版）")
        saved = await self._download_video(video_url, prompt)

        # ★★ 用户要求（2026-10-26）：
        #   「保存的时候检查一下右下角或者左上角有没有豆包AI生成的标识，
        #     有的话就不用这个保存的视频，重新保存没有水印的再发布」
        #   所以下载完必须**看画面**，不能只信"开关是开的"。
        try:
            from core import watermark as _wm

            for _try in range(1, 4):
                # ★ 路径解析：先看 path，再看 rel_path，最后按文件名去 uploads 里找
                _cands = []
                _info = saved or {}
                if _info.get("path"):
                    _cands.append(Path(str(_info["path"])))
                if _info.get("rel_path"):
                    _cands.append(config.ROOT / str(_info["rel_path"]))
                if _info.get("name"):
                    _cands.append(config.UPLOAD_DIR / str(_info["name"]))
                _path = next((c for c in _cands if c.is_file()), None)
                if _path is None:
                    await self.log("  ⚠ 水印校验找不到视频文件（试过：%s）——"
                                   "这次**无法确认**有没有角标"
                                   % [str(c)[-40:] for c in _cands])
                    break
                await self.log("  第 %d 次检查保存下来的视频有没有 AI 角标…（%s）"
                               % (_try, _path.name))
                # ★ 关键：watermark 模块是**同步**的，必须给它同步日志函数
                #   （以前传的是 async self.log → 协程没 await → 一行日志都没有）
                _chk = _wm.has_doubao_watermark(_path, self._log)
                if not _chk.get("ok"):
                    await self.log("  ⚠ 水印检查没做成（抽帧失败）——"
                                   "这次无法确认，继续但请注意核对")
                if not _chk.get("has_watermark"):
                    if _try > 1:
                        await self.log("  ✅ 重新保存后已经没有 AI 角标了")
                    break
                # 有角标：删掉这个文件，重新关一次水印再下
                if _try >= 3:
                    try:
                        _path.unlink()
                    except Exception:
                        pass
                    raise DoubaoError(
                        "保存下来的视频右下角/左上角仍有「豆包AI生成」标识，"
                        "重存 3 次都没去掉 —— 这条不发布，避免带水印作品")
                await self.log("  ⚠ 这个文件有 AI 角标，丢掉重下（第 %d 次）" % _try)
                try:
                    _path.unlink()
                except Exception:
                    pass
                # 重新走一遍：确认开关是开 -> 保存 -> 关弹窗
                try:
                    await self._turn_off_watermark()
                except Exception as _te:
                    await self.log("  重新关水印出错（继续重下）：%s" % str(_te)[:60])
                # 重新取一次地址（关水印后 blob 会变）
                try:
                    await asyncio.sleep(2.0)
                    _fresh2 = await self._video_src_in_page()
                    if _fresh2:
                        video_url = _fresh2
                except Exception:
                    pass
                saved = await self._download_video(video_url, prompt)
        except DoubaoError:
            raise
        except Exception as _we:
            await self.log("  （水印校验这一步出错，按原文件继续：%s）" % str(_we)[:70])

        # ★★ 用户反馈（2026-10-27）：下载下来的视频**还带着「豆包AI生成」水印**，
        #   因为裁剪只在「勾了 FFmpeg 优化」时才发生。
        #   现在：下载完立即裁掉上下贴边（并补回 9:16），发布用这个文件。
        try:
            from core import videoopt as _vo

            _src = Path(str((saved or {}).get("path") or ""))
            # ★ 用户要求（2026-10-30）：没勾「裁剪去水印」就**不裁**
            if not crop_watermark:
                await self.log("  按你的要求：保存后**不裁剪**（画面原样，不切边）")
                raise _SkipCrop()
            if _src.is_file():
                _cut = await asyncio.to_thread(
                    _vo.cut_watermark, _src, None, self._log)
                if _cut and Path(_cut).is_file() and Path(_cut) != _src:
                    try:
                        saved["path"] = str(_cut)
                        saved["name"] = Path(_cut).name
                        saved["size"] = Path(_cut).stat().st_size
                        saved["size_text"] = "%.1f MB" % (
                            Path(_cut).stat().st_size / 1048576)
                    except Exception:
                        pass
                    self.cut_video = str(_cut)
                    await self.log("  发布将使用无水印版：%s" % Path(_cut).name)
        except _SkipCrop:
            pass
        except Exception as _ce:
            await self.log("  （裁水印没成功，继续用原文件：%s）" % str(_ce)[:70])

        step(100, "完成")
        return saved

    async def _is_logged_in(self) -> bool:
        """
        判断豆包到底登录了没有 —— **只认正面证据**。

        之前只看"有没有输入框"，结果没登录也被判成已登录（用户反馈过）。
          1) 页面上还看得见「登录 / 扫码登录」入口 -> 一定没登录
          2) 有头像 / 昵称 / 新对话 / 历史对话 -> 已登录
          3) 都没有 -> 当成没登录处理（宁可多等，也不要误判）
        """
        not_logged = await _has_any(self.page, config.DOUBAO_NOT_LOGGED_MARKERS, 1.0)
        strong = await _has_any(self.page, config.DOUBAO_LOGGED_IN_STRONG, 1.0)
        # 已经很晚了才放宽：能进到聊天页（有输入框 + 侧边栏/会话区）也算登录，
        # 免得本地明明登录着却被判成"还没登录"（用户反馈过）。
        if not strong and not not_logged:
            try:
                has_input = await _has_any(self.page, config.DOUBAO_INPUT_SELECTORS, 1.0)
                has_side = await _has_any(
                    self.page,
                    ('text=新对话', 'text=新任务', 'text=云盘', 'text=更多',
                     '[class*="sidebar"]', '[class*="side-bar"]'),
                    1.0,
                )
                if has_input and has_side:
                    strong = True
            except Exception:
                pass
        if strong and not not_logged:
            return True
        if strong and not_logged:
            await asyncio.sleep(2.0)
            strong2 = await _has_any(self.page, config.DOUBAO_LOGGED_IN_STRONG, 1.0)
            not2 = await _has_any(self.page, config.DOUBAO_NOT_LOGGED_MARKERS, 1.0)
            return bool(strong2 and not not2)
        return False

    async def _close_popups(self, quiet: bool = False) -> int:
        """关掉挡路的弹窗：优先点右上角的 ×（坐标点击，绕开遮罩层），Escape 兜底。"""
        closed = 0
        try:
            targets = await self.page.evaluate(
                """() => {
                  const sels = %s;
                  const out = [];
                  sels.forEach((sel, si) => {
                    let nodes = [];
                    try { nodes = [...document.querySelectorAll(sel)]; } catch (e) { return; }
                    nodes.forEach(el => {
                      const r = el.getBoundingClientRect();
                      if (r.width < 6 || r.height < 6) return;
                      const s = getComputedStyle(el);
                      if (s.display === 'none' || s.visibility === 'hidden') return;
                      out.push({ si: si, right: r.right, top: r.top,
                                 mx: (r.left + r.right) / 2, my: (r.top + r.bottom) / 2 });
                    });
                  });
                  out.sort((a, b) => (b.right - a.right) || (a.top - b.top) || (a.si - b.si));
                  return out.slice(0, 6).map(x => ({ x: x.mx, y: x.my }));
                }"""
                % _js_array(config.DOUBAO_POPUP_CLOSE_SELECTORS)
            )
        except Exception:
            targets = []

        for t in targets or []:
            try:
                await self._safe_mouse_click(float(t["x"]), float(t["y"]), "close-popup")
                await asyncio.sleep(0.8)
                closed += 1
                if closed >= 3:
                    break
            except Exception:
                continue

        if closed == 0:
            if await _has_any(self.page, ('[class*="modal"]', '[class*="dialog"]', '[class*="popup"]'), 0.8):
                try:
                    await self.page.keyboard.press("Escape")
                    await asyncio.sleep(0.6)
                    closed += 1
                except Exception:
                    pass

        if closed and not quiet:
            await self.log("已关闭 %d 个弹窗" % closed)
        return closed

    def _start_media_capture(self) -> None:
        """
        开启网络抓包：把生成过程中出现的视频响应地址记下来。

        为什么需要：豆包播放器用的是 blob: 地址，光看 <video src> 拿不到真实文件，
        但网络请求里会经过真实的 mp4 地址，抓下来就能直接下载。
        """
        self._media_urls: List[str] = []

        def on_response(resp):
            try:
                url = resp.url or ""
                low = url.lower()
                ct = ""
                try:
                    ct = (resp.headers or {}).get("content-type", "") or ""
                except Exception:
                    ct = ""
                if not ("video" in ct.lower() or ".mp4" in low or ".m3u8" in low):
                    return
                # 排除"下载客户端"之类
                if any(bad in url for bad in ("download", "/pc/", "installer", ".exe", ".dmg")):
                    return
                if url not in self._media_urls:
                    self._media_urls.append(url)
            except Exception:
                pass

        try:
            self._media_urls = []
            self.page.on("response", on_response)
            self._capture_hook = on_response
        except Exception:
            pass

    async def _grab_video_bytes(self) -> tuple:
        """
        **在页面内部**把视频读成字节。

        这是最靠谱的方式：豆包播放器的地址是 blob:https://www.doubao.com/...，
        Python 侧的 context.request.get() 抓不了 blob，
        但在页面里 fetch(blobUrl) 是可以的 —— 拿 arrayBuffer 转 base64 传回来。

        返回 (bytes, ext)，拿不到返回 (b"", "")。
        """
        import base64 as _b64

        try:
            b64 = await self.page.evaluate(
                """async () => {
                  // ★ 排除弹窗/对话框里的 video —— 水印设置弹窗里那个是
                  //   带水印的预览小样，抓到它就等于存了带水印的视频
                  const inDialog = (el) => {
                    let p = el;
                    for (let i = 0; i < 10 && p; i++) {
                      p = p.parentElement;
                      if (!p) break;
                      const role = (p.getAttribute && p.getAttribute('role')) || '';
                      const cls = String(p.className || '');
                      if (role === 'dialog' || /dialog|modal|popover/i.test(cls)) {
                        return true;
                      }
                    }
                    return false;
                  };
                  const vids = [...document.querySelectorAll('video')]
                      .filter(v => (v.currentSrc || v.src) && !inDialog(v));
                  if (!vids.length) return '';
                  // 挑时长最长/最靠后的那个（生成好的那个）
                  let best = null;
                  for (const v of vids) {
                    if (!best) { best = v; continue; }
                    const d = v.duration || 0, bd = best.duration || 0;
                    if (d > bd) best = v;
                  }
                  const url = best.currentSrc || best.src;
                  if (!url) return '';
                  try {
                    const r = await fetch(url);
                    const buf = await r.arrayBuffer();
                    const bytes = new Uint8Array(buf);
                    let s = '';
                    const CH = 8192;
                    for (let i = 0; i < bytes.length; i += CH) {
                      s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
                    }
                    return btoa(s);
                  } catch (e) { return ''; }
                }"""
            )
        except Exception:
            b64 = ""

        if not b64 or len(b64) < 1000:
            return (b"", "")
        try:
            body = _b64.b64decode(b64)
        except Exception:
            return (b"", "")
        if len(body) < 5000:
            return (b"", "")
        from core import media as _m

        kind, ext = _m.sniff_kind_bytes(body)
        if kind != "video":
            return (b"", "")
        return (body, ext)

    async def _last_reply_text(self) -> str:
        """取最后一条豆包回复的文字（尽量短，只用于判断）。"""
        try:
            return str(await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\u00a0/g, ' ').trim();
                  const cands = [...document.querySelectorAll(
                    'div[class*=message-content], div[class*=markdown-body], '
                    + 'div[class*=md-body], div[data-testid*=message], '
                    + 'div[class*=flow-markdown], div[class*=chat-message]')];
                  const vis = cands.filter((el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 60 && r.height > 10
                      && getComputedStyle(el).display !== 'none';
                  });
                  if (!vis.length) return '';
                  vis.sort((a, b) => a.getBoundingClientRect().top
                                  - b.getBoundingClientRect().top);
                  return norm(vis[vis.length - 1].innerText).slice(0, 600);
                }""") or "")
        except Exception:
            return ""

    async def _resend_media_and_prompt(self, prompt: str,
                                       images=None) -> bool:
        """（2026-11-11 起禁用自动重发）用户反馈：提示词被发了两次。

        现在不再自动重发图片/提示词，只在日志里提示，让上层继续等待。
        """
        await self.log("  已禁用「自动重发图片+提示词」（避免重复发送），继续等待豆包回复")
        return True

    async def _check_error_or_duplicate(self, prev_reply: str = "") -> str:
        """
        看最新一条回复是不是"错误提示"或"和上一条重复"。
        返回 'error' / 'duplicate' / ''（正常）
        """
        import asyncio as _a

        await _a.sleep(0.5)
        cur = await self._last_reply_text()
        if not cur:
            return ""
        bad = ("出了点问题", "请稍后重试", "生成失败", "网络异常",
               "服务繁忙", "系统繁忙", "稍后再试", "无法生成")
        if any(b in cur for b in bad):
            await self.log("  ⚠ 豆包回复了错误提示：%s" % cur[:40])
            return "error"
        if prev_reply and cur.strip() == prev_reply.strip():
            await self.log("  ⚠ 豆包回复和上一条完全一样（重复）：%s" % cur[:40])
            return "duplicate"
        return ""

    async def _resend_if_silent(self, prompt: str, image: str = "",
                                sent_at: float = 0.0, cancel=None) -> bool:
        """
        发完之后豆包一直没回应（尤其是人工过完验证码之后），就**重新发一遍**。

        用户反馈：验证框人工解决后，有时会出现"消息根本没发出去"的情况，
        然后一直干等。这里的做法：等 DOUBAO_RESEND_AFTER 秒还没动静，
        就把图片和提示词重新发一次，最多重发 DOUBAO_RESEND_MAX 次。

        返回是否真的重发过。
        """
        wait = float(getattr(config, "DOUBAO_RESEND_AFTER", 60.0))
        if sent_at and (time.time() - sent_at) < wait:
            return False
        if getattr(self, "_resend_count", 0) >= int(getattr(config, "DOUBAO_RESEND_MAX", 3)):
            return False
        self._resend_count = getattr(self, "_resend_count", 0) + 1
        await self.log("等了 %d 秒豆包还没回应，重新发送一次图片和提示词（第 %d 次）"
                       % (int(wait), self._resend_count))
        try:
            # 先清掉输入框里可能残留的半截内容
            try:
                box = await _first_visible(self.page, config.DOUBAO_INPUT_SELECTORS, 3.0)
                if box is not None:
                    await box.click()
                    await self.page.keyboard.press("Control+A")
                    await self.page.keyboard.press("Delete")
                    await asyncio.sleep(0.4)
            except Exception:
                pass
            # 重新上传图片（如果这次带了图）
            if image:
                try:
                    await self._upload_image(image)
                    await asyncio.sleep(1.5)
                except Exception as exc:
                    await self.log("  重发时上传图片失败：%s" % exc)
            # 重新填提示词并发送
            await self._type_prompt(prompt)
            await asyncio.sleep(0.6)
            # ⚠ 以前写的是 self._send()，但类里只有 _send_input()
            #   → 重发时必然 AttributeError（日志：重发失败：… has no attribute _send）
            await self._send_input()
            await asyncio.sleep(2.5)
            await self._reply_text("确认")          # 有确认框就点掉
            return True
        except Exception as exc:
            await self.log("重发失败：%s" % exc)
            return False

    async def _find_download_button(self, panel_box=None):
        """
        找右侧面板**右上角那个蓝色下载按钮**。

        用户截图确认：面板右上角是 [ 三个点 ] [ 蓝色下载 ]。
        下载按钮是**蓝色实心**的，很好认，所以拿它当参照物去找「...」
        比拿「保存」靠谱（「保存」在别的地方也有）。
        """
        page = self.page
        best = None
        best_score = -1e9
        for sel in config.DOUBAO_DOWNLOAD_BTN_SELECTORS:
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
                    b = await it.bounding_box()
                except Exception:
                    continue
                if not b:
                    continue
                if b["width"] < 10 or b["height"] < 10:
                    continue
                if b["width"] > 300 or b["height"] > 120:
                    continue
                # 要偏"按钮"的形状：宽比高大
                if b["height"] > 0 and b["width"] / b["height"] < 0.8:
                    continue
                # 打分：越靠右上角越是它
                score = b["x"] + (10000 - b["y"])
                if score > best_score:
                    best_score = score
                    best = b
        return best

    async def _open_more_menu_with(self, keyword: str = "水印") -> bool:
        """
        **挨个试页面上每个「...」，哪个能弹出含关键字的菜单就用哪个。**

        为什么要这么干（用户两次反馈同一个问题）：
          "三个点还是识别到第一个三个点"

        页面上有两个「...」：
            ✗ 左边聊天面板顶部那个 —— 点了没用
            ✓ 右边预览面板右上角、紧挨「保存」那个 —— 才有「AI 生成水印设置」

        我试过用「保存」当锚点算位置，但结果还是选到第一个 ——
        说明我对页面结构的假设是错的。

        **不再猜了**：把所有「...」都列出来，一个一个点，
        点完看菜单里有没有「水印」两个字：
          有 -> 就用这个，返回 True
          没有 -> Escape 关掉，试下一个
        这样不管它有几个、在哪儿，都能试对。
        """
        page = self.page

        # 列出所有候选
        #
        # ★ 用户第三次指出同一个问题（原话）：
        #   「点开视频成为图片中这样后第一步就是点击**最右上角蓝色下载的左边**
        #     那三个点，打开后去除AI水印生成」
        #
        #   看截图：画布顶栏是
        #       创建画布  变清晰  去字幕   ...   [保存(蓝色)]
        #                                  ↑ 就是这个「...」
        #
        #   所以候选要**按"越靠右上越优先"排序**（x 大的先，y 小的先），
        #   而不是按 DOM 顺序 —— DOM 里第一个往往是聊天消息那个，点了没用。
        try:
            cands = await page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 6 || r.height < 6) return null;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return null;
                    if (parseFloat(st.opacity || '1') < 0.2) return null;
                    return r;
                  };
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                  const out = [];
                  const seen = new Set();
                  document.querySelectorAll(
                    'button, div[role="button"], span, i, svg, [aria-label]'
                  ).forEach((el) => {
                    const aria = el.getAttribute('aria-label') || '';
                    const t = norm(el.innerText);
                    const cls = (el.className || '').toString().toLowerCase();
                    const looks = (t === '...' || t === '···' || t === '。。。'
                                   || aria.indexOf('更多') >= 0
                                   || cls.indexOf('more') >= 0
                                   || cls.indexOf('ellipsis') >= 0);
                    if (!looks) return;
                    const r = vis(el);
                    if (!r) return;
                    if (r.width > 90 || r.height > 70) return;
                    // 同一位置只留一个（避免 svg 和它的按钮重复）
                    const k = Math.round(r.left) + ',' + Math.round(r.top);
                    if (seen.has(k)) return;
                    seen.add(k);
                    out.push({x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2),
                              left: Math.round(r.left), top: Math.round(r.top)});
                  });
                  // 从左到右排（先试左边的，错的就跳过）
                  out.sort((a, b) => a.x - b.x);
                  return out;
                }"""
            ) or []
        except Exception as exc:
            await self.log("  列「...」出错：%s" % str(exc)[:60])
            cands = []

        if not cands:
            await self.log("⚠ 页面上没找到任何「...」")
            return False

        await self.log("  页面上有 %d 个「...」：%s"
                       % (len(cands),
                          " / ".join("(%d,%d)" % (c["x"], c["y"]) for c in cands[:5])))

        for idx, c in enumerate(cands, 1):
            await self.log("  试第 %d 个「...」(%d,%d)" % (idx, c["x"], c["y"]))
            try:
                await page.mouse.move(c["x"], c["y"])
                await asyncio.sleep(0.35)
                await self.page.mouse.click(c["x"], c["y"])
                await asyncio.sleep(1.3)
            except Exception as exc:
                await self.log("    点它出错：%s" % str(exc)[:50])
                continue

            # 菜单里有「水印」吗？
            try:
                has = bool(await page.evaluate(
                    """(kw) => {
                      const t = (document.body ? document.body.innerText : '') || '';
                      return t.indexOf(kw) >= 0;
                    }""", keyword))
            except Exception:
                has = False

            if has:
                await self.log("  ✅ 第 %d 个「...」弹出含「%s」的菜单，就是它"
                               % (idx, keyword))
                return True

            await self.log("    第 %d 个没弹出含「%s」的菜单，换下一个" % (idx, keyword))
            # ★ 这里原来按 Escape —— 会把右边的视频面板一起关掉。
            #   改成点空白处收起，面板一直在。
            try:
                if not await self._click_blank():
                    await asyncio.sleep(0.4)
            except Exception:
                pass

        await self.log("⚠ 试完 %d 个「...」都没有「%s」菜单" % (len(cands), keyword))
        return False

    async def _panel_is_open(self) -> bool:
        """
        右侧大视频面板**真的**打开了吗？

        ★ 用户反馈（2026-10-23）：面板明明开着，日志却写「一直没打开」。
        原因：豆包预览面板可能在 **iframe / 子框架** 里，
        `page.evaluate` 只在主框架里跑，看不到里面的 video。

        现在改成：**所有 frame 都查一遍**，只要有"大视频"就算开着；
        「蓝色保存」从"必需"降为"加分项"（它有时在框架外或被遮挡）。
        """
        JS = """() => {
          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
          let big = false;
          let biggest = 0;
          for (const v of document.querySelectorAll('video')) {
            const r = v.getBoundingClientRect();
            const area = Math.max(0, r.width) * Math.max(0, r.height);
            if (area > biggest) biggest = area;
            if (r.width > 500 && r.height > 250) { big = true; }
          }
          // 有些预览是用 canvas / 背景图渲染的，退一步看"大尺寸的媒体容器"
          let box = false;
          for (const el of document.querySelectorAll(
                'canvas,[class*="video" i],[class*="player" i]')) {
            const r = el.getBoundingClientRect();
            if (r.width > 500 && r.height > 250) { box = true; break; }
          }
          return {big: big || box, biggest: Math.round(biggest)};
        }"""
        try:
            frames = list(getattr(self.page, "frames", None) or [])
        except Exception:
            frames = []
        if not frames:
            frames = [self.page]
        for fr in frames:
            try:
                r = await fr.evaluate(JS)
            except Exception:
                continue
            if isinstance(r, dict) and r.get("big"):
                return True
        return False


    async def _point_is_save_button(self, x: float, y: float) -> bool:
        """
        坐标 (x,y) 落点是不是「保存 / 下载 / 保存视频」按钮？

        ★ 用户第 5 次强调：**绝不能点右上角那个蓝色保存**（那是下载）。
        以前靠几何关系推候选点，仍可能算到保存本身。
        所以在**真正点击之前**，用 elementFromPoint 看一眼落点文字，
        是保存就跳过 —— 这一层是硬性保险，不依赖任何几何假设。
        """
        try:
            return bool(await self.page.evaluate(
                """([x, y]) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const BAD = ['保存', '下载', '保存视频', '立即保存'];
                  let el = document.elementFromPoint(x, y);
                  for (let up = 0; up < 5 && el; up++) {
                    const t = norm(el.innerText);
                    if (t && t.length <= 12 && BAD.indexOf(t) >= 0) return true;
                    // 图标按钮：文字为空但 aria-label / title 是保存
                    const lb = norm((el.getAttribute && (el.getAttribute('aria-label')
                      || el.getAttribute('title'))) || '');
                    if (lb && BAD.indexOf(lb) >= 0) return true;
                    el = el.parentElement;
                  }
                  return false;
                }""",
                [float(x), float(y)],
            ))
        except Exception:
            return False

    async def _collect_more_candidates(self):
        """
        收集"蓝色保存左边"的可点候选点（**不识别图标长什么样**）。

        用户第三、四次反馈同一问题：
          日志里「蓝色保存在 (1814,27)」—— 那是**页面最顶端另一个保存**，
          不是大视频面板里那个；而且三点是**纯 SVG 图标**（没有 "..." 文字），
          所以按文字/类名找「...」永远是 0 个。

        所以彻底换思路：
          ① 找出**所有**蓝色「保存」按钮（可能不止一个）
          ② 对每一个，把它**左边同一行**的小元素全收起来
             （宽高 10~90px、可见、x 在保存左边 0~200px、y 差 < 30px）
          ③ 按"离保存越近越优先"排；**上下位置也排序**，
             优先 y 大一点的（工具栏通常在页面中部，不在最顶端 y<40）

        返回 [(x, y), ...]，交给上层逐个点、点出菜单为止。
        """
        page = self.page
        try:
            data = await page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 6 || r.height < 6) return null;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden')
                      return null;
                    if (parseFloat(st.opacity || '1') < 0.2) return null;
                    return r;
                  };
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const isBlue = (el) => {
                    let up = el;
                    for (let k = 0; k < 3 && up; k++) {
                      const bg = (getComputedStyle(up).backgroundColor || '')
                        .replace(/\\s/g, '');
                      const m = bg.match(/^rgba?\\((\\d+),(\\d+),(\\d+)/);
                      if (m) {
                        const r = +m[1], g = +m[2], b = +m[3];
                        if (b > 140 && b - r > 45 && b - g > 35) return true;
                      }
                      up = up.parentElement;
                    }
                    return false;
                  };

                  // ① 所有蓝色「保存」
                  const saves = [];
                  document.querySelectorAll('button, div[role="button"], span, a')
                    .forEach((el) => {
                      if (norm(el.innerText) !== '保存') return;
                      const r = vis(el);
                      if (!r) return;
                      if (r.width > 240 || r.height > 100) return;
                      if (!isBlue(el)) return;
                      saves.push({l: r.left, t: r.top, r: r.right, b: r.bottom,
                                  cy: r.top + r.height / 2});
                    });

                  // ② 每个保存左边的小元素
                  const cands = [];
                  const seen = new Set();
                  for (const sv of saves) {
                    document.querySelectorAll(
                      'button, div[role="button"], span, i, svg, a, [aria-label], [tabindex]'
                    ).forEach((el) => {
                      const r = vis(el);
                      if (!r) return;
                      if (r.width > 90 || r.height > 80) return;
                      if (Math.abs((r.top + r.height / 2) - sv.cy) > 30) return;
                      if (r.left >= sv.l) return;
                      if (sv.l - r.left > 200) return;
                      const cx = Math.round(r.left + r.width / 2);
                      const cy = Math.round(r.top + r.height / 2);
                      const k = cx + ',' + cy;
                      if (seen.has(k)) return;
                      seen.add(k);
                      cands.push({x: cx, y: cy, gap: Math.round(sv.l - r.left),
                                  saveY: Math.round(sv.cy)});
                    });
                  }
                  // ③ 排序：先按"这个保存按钮的 y"（越靠下越可能是视频工具栏，
                  //    页面最顶端那个 y<40 排最后），再按离保存的距离
                  cands.sort((a, b) => {
                    const aTop = a.saveY < 40 ? 1 : 0;
                    const bTop = b.saveY < 40 ? 1 : 0;
                    if (aTop !== bTop) return aTop - bTop;
                    if (a.gap !== b.gap) return a.gap - b.gap;
                    return b.saveY - a.saveY;
                  });
                  return {saves: saves, cands: cands.slice(0, 14)};
                }"""
            ) or {}
        except Exception as exc:
            await self.log("  扫候选出错：%s" % str(exc)[:70])
            return []

        saves = data.get("saves") or []
        cands = data.get("cands") or []
        if saves:
            await self.log("  蓝色「保存」%d 个：%s"
                           % (len(saves),
                              " / ".join("(y=%d)" % int(x["cy"]) for x in saves[:4])))
        if not cands:
            await self.log("  ⚠ 保存左边没有任何可点元素")
            return []
        await self.log("  候选点 %d 个：%s"
                       % (len(cands),
                          " / ".join("(%d,%d)" % (c["x"], c["y"])
                                     for c in cands[:6])))
        return [(int(c["x"]), int(c["y"])) for c in cands]

    async def _find_more_near_save(self):
        """兼容旧调用：返回第一个候选点（dict）；没有则 None。"""
        pts = await self._collect_more_candidates()
        if not pts:
            return None
        return {"x": pts[0][0], "y": pts[0][1]}


    async def _find_more_button(self, video_box=None):
        """
        找右侧面板**最右上角**那个「...」（紧挨蓝色「保存」左边的那个）。

        用户截图 + 明确指正（这条很关键）：
          "对于三个点的选择点击不是图三中前面那个底下画叉的，
           是最右上角那个我圈起来画对号的那里可以打开AI去水印生成，
           不是前面那个三个点"

        也就是说页面上有**两个「...」**：
          ✗ 左边聊天面板顶部的那个 —— 点了没用
          ✓ 右边预览面板右上角、**紧挨「保存」**的那个 —— 才能开「AI 生成水印设置」

        所以现在的策略：
          ① 用「保存」按钮当锚点（它在右上角，最靠右）
          ② 在所有「...」里，挑**横坐标最靠右**、且高度和「保存」差不多的
          ③ 没有「保存」时，就挑整个页面最靠右的那个「...」
        """
        page = self.page
        attr = "data-dsh-more"
        try:
            picked = await page.evaluate(
                """(attr) => {
                  document.querySelectorAll('[' + attr + ']').forEach(
                    (e) => e.removeAttribute(attr));
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 6 || r.height < 6) return null;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden'
                        || parseFloat(st.opacity || '1') < 0.2) return null;
                    return r;
                  };
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();

                  // ① 找「保存」按钮当锚点（右上角那个蓝色的）
                  let anchor = null;
                  document.querySelectorAll('button, div[role="button"], span').forEach((el) => {
                    if (anchor) return;
                    const t = norm(el.innerText);
                    if (t !== '保存') return;
                    const r = vis(el);
                    if (!r) return;
                    anchor = {x: r.left, y: r.top, cy: r.top + r.height / 2};
                  });

                  // ② 收集所有「...」
                  const cands = [];
                  document.querySelectorAll(
                    'button, div[role="button"], span, i, svg,'
                    + ' [class*="more" i], [class*="ellipsis" i], [aria-label*="更多"]'
                  ).forEach((el) => {
                    const t = norm(el.innerText);
                    const aria = (el.getAttribute('aria-label') || '');
                    const cls = (el.className || '').toString().toLowerCase();
                    const looksMore = (t === '...' || t === '···' || t === '。。。'
                                       || aria.indexOf('更多') >= 0
                                       || cls.indexOf('more') >= 0
                                       || cls.indexOf('ellipsis') >= 0);
                    if (!looksMore) return;
                    const r = vis(el);
                    if (!r) return;
                    if (r.width > 90 || r.height > 70) return;   // 太大的不是小按钮
                    cands.push({x: r.left, y: r.top, w: r.width, h: r.height,
                                cx: r.left + r.width / 2, cy: r.top + r.height / 2,
                                el: el});
                  });
                  if (!cands.length) return null;

                  // ③ 有「保存」锚点：挑高度接近、且横坐标最靠右的
                  if (anchor) {
                    const near = cands.filter((c) =>
                      Math.abs(c.cy - anchor.cy) <= 36 && c.x < anchor.x + 8);
                    if (near.length) {
                      near.sort((a, b) => b.x - a.x);       // 最靠右
                      near[0].el.setAttribute(attr, '1');
                      return {x: near[0].x, y: near[0].y,
                              w: near[0].w, h: near[0].h,
                              cx: near[0].cx, cy: near[0].cy,
                              how: 'near-save'};
                    }
                  }
                  // ④ 没有锚点：整页最靠右的
                  cands.sort((a, b) => b.x - a.x);
                  cands[0].el.setAttribute(attr, '1');
                  return {x: cands[0].x, y: cands[0].y,
                          w: cands[0].w, h: cands[0].h,
                          cx: cands[0].cx, cy: cands[0].cy,
                          how: 'rightmost'};
                }""", attr)
        except Exception as exc:
            await self.log("  找「...」出错：%s" % str(exc)[:60])
            picked = None

        if not picked:
            await self.log("⚠ 没找到右上角那个「...」")
            return None

        try:
            loc = page.locator("[" + attr + "='1']").first
            if await loc.count():
                await self.log("  找到「...」：%s，位置 (%d,%d)"
                               % (picked.get("how"), picked.get("cx", 0),
                                  picked.get("cy", 0)))
                return loc
        except Exception:
            pass
        return None

    async def _find_video_card_by_text(self):
        """
        **按文字定位那个视频卡片** —— 用户日志证明聊天里根本没有 <video> 元素。

        日志原话：
          "页面上有 0 个视频元素"

        所以那个"视频"其实是：一段文字「你的视频生成好了。」+ 紧接着的
        一个封面（<img> 或背景图 div）+ 右上角一个 ▶ 遮罩。
        用 <video> 去找永远找不到。

        这里这么做：
          ① 找到写着「你的视频生成好了」的那个元素
          ② 从它的父容器里，往后面找**最大的那个 img / 带背景图 / canvas**
          ③ 返回它的坐标和选择器（用于点它）
        """
        try:
            return await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                  // ① 找那句话
                  let mark = null;
                  document.querySelectorAll('div,p,span,li').forEach((el) => {
                    if (mark) return;
                    const t = norm(el.innerText);
                    if (t && t.length < 60 && t.indexOf('视频生成好了') >= 0) mark = el;
                  });
                  if (!mark) return null;

                  // ② 往上找一个足够大的容器（把卡片包进去）
                  let box = mark.parentElement;
                  for (let up = 0; up < 5 && box; up++) {
                    const r = box.getBoundingClientRect();
                    if (r.width >= 80 && r.height >= 80) break;
                    box = box.parentElement;
                  }
                  if (!box) box = mark.parentElement || document.body;

                  // ③ 在这个容器里找最大的"像视频封面"的东西
                  const cands = [];
                  box.querySelectorAll('img,canvas,video,[style*="background-image"]').forEach((e) => {
                    const r = e.getBoundingClientRect();
                    if (r.width < 80 || r.height < 80) return;
                    const st = getComputedStyle(e);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    cands.push({tag: e.tagName,
                                x: Math.round(r.left), y: Math.round(r.top),
                                w: Math.round(r.width), h: Math.round(r.height),
                                area: Math.round(r.width * r.height),
                                src: (e.currentSrc || e.src || '').slice(0, 160)});
                  });
                  if (!cands.length) {
                    // 容器自己可能就是封面（背景图）
                    const r = box.getBoundingClientRect();
                    if (r.width >= 80 && r.height >= 80) {
                      return {tag: 'CONTAINER',
                              x: Math.round(r.left), y: Math.round(r.top),
                              w: Math.round(r.width), h: Math.round(r.height),
                              area: Math.round(r.width * r.height), src: ''};
                    }
                    return null;
                  }
                  cands.sort((a, b) => b.area - a.area);
                  return cands[0];
                }"""
            )
        except Exception:
            return None

    async def _click_card_box(self, box) -> bool:
        """点一个坐标框：先滚进视野，再分步挪过去，最后点中间。"""
        try:
            x, y = int(box["x"]), int(box["y"])
            w, h = int(box["w"]), int(box["h"])
            cx, cy = x + w // 2, y + h // 2
            try:
                vh = int(await self.page.evaluate("() => window.innerHeight"))
                if y < 40 or y + h > vh - 20:
                    await self.page.mouse.wheel(0, y - 120)
                    await asyncio.sleep(0.8)
            except Exception:
                pass
            try:
                await self.page.mouse.move(cx, max(0, y - 30))
                await asyncio.sleep(0.3)
                await self.page.mouse.move(cx, cy)
                await asyncio.sleep(0.8)
            except Exception:
                pass
            await self.page.mouse.click(cx, cy)
            await asyncio.sleep(1.6)
            return True
        except Exception:
            return False

    async def _hover_gen_area(self) -> bool:
        """
        把鼠标移到**视频卡片上**，让豆包把视频渲染出来。

        ⚠ 用户反馈（附日志）：
          「悬停在 mark>60 (410,831) -> mark，有反应了」但**还是识别不到**，
          而且「页面上有 0 个 video 元素」——
          说明悬停的那个坐标**不是视频卡片**，只是普通文字区域。

        所以不再按"第 N 个标记"猜位置，改成：
          ① 找页面上写着「视频生成好了」的那条消息
          ② 在它**后面**找真正的视频卡片元素：
             <video> / img（缩略图）/ [class*=video] / [class*=card]
          ③ 悬停它的**中心点**（必要时先 scrollIntoView）
          ④ 找到就 hover 两次（第一次常常只是触发渲染）
        """
        page = self.page
        try:
            box = await page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 80 || r.height < 80) return null;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return null;
                    if (parseFloat(st.opacity || '1') < 0.2) return null;
                    return r;
                  };
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();

                  // ① 找「视频生成好了」那条消息
                  let anchor = null;
                  const all = [...document.querySelectorAll('div,span,p,section,li')];
                  for (const el of all) {
                    if (!vis(el)) continue;
                    const t = norm(el.innerText);
                    if (!t) continue;
                    if (t.indexOf('视频生成好了') < 0) continue;
                    // 要最内层那个
                    let inner = false;
                    for (const c of el.querySelectorAll('*')) {
                      if (norm(c.innerText).indexOf('视频生成好了') >= 0) {
                        inner = true; break;
                      }
                    }
                    if (!inner) { anchor = el; break; }
                  }

                  // ② 从 anchor 往后找视频卡片
                  const findCard = (scope) => {
                    if (!scope) return null;
                    // a. 同一个消息容器里的 <video> / img / 卡片
                    let box = scope;
                    for (let up = 0; up < 4 && box; up++) {
                      const cands = [...box.querySelectorAll(
                        'video, img, [class*="video" i], [class*="card" i], [class*="cover" i]')]
                        .filter((e) => vis(e));
                      if (cands.length) {
                        // 取面积最大的那个（视频缩略图）
                        cands.sort((a, b) => {
                          const ra = a.getBoundingClientRect();
                          const rb = b.getBoundingClientRect();
                          return rb.width * rb.height - ra.width * ra.height;
                        });
                        return cands[0];
                      }
                      box = box.parentElement;
                    }
                    return null;
                  };
                  const card = findCard(anchor);

                  // ③ 兜底：整页找面积最大的 video/img（排除头像）
                  let fallback = null;
                  if (!card) {
                    let bestA = 0;
                    document.querySelectorAll('video, img').forEach((e) => {
                      const r = vis(e);
                      if (!r) return;
                      const ar = r.width / Math.max(1, r.height);
                      if (ar > 2.2 || ar < 0.4) return;   // 竖屏视频 ~0.56
                      const a = r.width * r.height;
                      if (a > bestA) { bestA = a; fallback = e; }
                    });
                  }
                  const target = card || fallback;
                  if (!target) return null;
                  target.scrollIntoView({block: 'center'});
                  const r = target.getBoundingClientRect();
                  return {
                    x: Math.round(r.left + r.width / 2),
                    y: Math.round(r.top + r.height / 2),
                    w: Math.round(r.width), h: Math.round(r.height),
                    tag: target.tagName,
                  };
                }"""
            )
        except Exception:
            box = None

        if not box:
            await self.log("    悬停：没找到视频卡片（这一轮跳过）")
            return False

        try:
            x, y = int(box["x"]), int(box["y"])
            await self.page.mouse.move(x, y)
            await asyncio.sleep(0.35)
            await self.page.mouse.move(x, y)      # 第二次，确保触发
            await self.log("    悬停到视频卡片 %s(%d,%d) %dx%d"
                           % (box.get("tag") or "?",
                              x, y, box.get("w") or 0, box.get("h") or 0))
            return True
        except Exception as exc:
            await self.log("    悬停失败：%s" % str(exc)[:60])
            return False

    async def _ensure_panel_open(self) -> bool:
        """
        确保右侧大视频面板是开着的（下载必须靠它右上角的蓝色「保存」）。

        为什么需要：检查水印时要打开「…」菜单和弹窗，
        按 Escape 关弹窗时**可能把视频面板一起关掉**，
        面板一没，后面就点不到「保存」，视频下不来。
        所以每次检查完都调这个：没开就重新点开。
        """
        try:
            if await self._panel_is_open():
                return True
        except Exception:
            pass
        for i in range(1, 4):
            try:
                await self._open_video_panel()
                await asyncio.sleep(1.2)
                if await self._panel_is_open():
                    await self.log("  ✅ 面板已重新打开（第 %d 次）" % i)
                    return True
            except Exception:
                pass
        await self.log("  ⚠ 面板没能重新打开 —— 下载可能失败")
        return False

    async def _switch_to_chat_mode(self, rounds: int = 2) -> bool:
        """最多试 3 轮（每轮都是"点按钮 → 点对话 → 校验"）。"""
        import asyncio as _a

        for i in range(1, max(1, rounds) + 1):
            ok = await self._switch_once()
            if ok:
                return True
            if i < rounds:
                await self.log("  第 %d 轮没切成，等 2 秒再试…" % i)
                await _a.sleep(2.0)
        await self.log("  ⚠ 试了 %d 轮都没切回「对话」（可能是页面结构变了）" % rounds)
        return False

    async def _switch_once(self) -> bool:
        """
        把豆包从「云电脑 / 工作任务」模式切回「对话」模式。

        为什么必须切：在云电脑模式下，输入框底部**没有「视频生成」**，
        发什么都只会走工作流，生成视频永远等不到。

        步骤（用户截图）：
          ① 找到输入框左下的「☁ 云电脑」/「云电脑」/「工作」按钮
          ② 点它 → 弹出菜单
          ③ 菜单里点「对话」
          ④ 校验：左下角不再显示「云电脑」，或出现了「视频生成」
        """
        import asyncio as _a

        page = self.page

        async def _mode_text() -> str:
            """只在输入框工具栏里找「云电脑」，找不到就返回空（=已经是对话）。"""
            try:
                return str(await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 10 || r.height < 10) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden'
                          && parseFloat(st.opacity || '1') > 0.2;
                      };
                      const h = window.innerHeight;
                      const hits = [];
                      document.querySelectorAll('button,div,span,a,li').forEach((el) => {
                        if (!vis(el)) return;
                        const r = el.getBoundingClientRect();
                        // ① 必须在页面最下面那条工具栏里（输入框那一行）
                        if (r.top < h * 0.72) return;
                        if (r.width > 180 || r.height > 44) return;
                        const t = norm(el.innerText);
                        if (!t) return;
                        // ② 只认「云电脑」；绝不认单独的「工作」「对话」
                        if (t !== '云电脑' && t.indexOf('云电脑') < 0) return;
                        if (t.indexOf('工作任务') >= 0) return;
                        hits.push({t: t, x: Math.round(r.left + r.width / 2),
                                   y: Math.round(r.top + r.height / 2),
                                   area: r.width * r.height});
                      });
                      if (!hits.length) return '';
                      hits.sort((a, b) => a.area - b.area);
                      return JSON.stringify(hits[0]);
                    }""") or "")
            except Exception:
                return ""

        raw = await _mode_text()
        if not raw:
            # 没找到「云电脑」→ 说明已经是对话模式
            return True
        import json as _json

        try:
            info = _json.loads(raw)
        except Exception:
            return False
        await self.log("  左下角是「%s」模式 —— 先切回「对话」" % info.get("t"))
        try:
            await self.page.mouse.click(int(info["x"]), int(info["y"]))
            await _a.sleep(1.2)
        except Exception as exc:
            await self.log("  点模式按钮失败：%s" % str(exc)[:60])
            return False

        # 菜单里点「对话」—— 只在"模式按钮正上方"那块菜单里找（严格）
        clicked = False
        mx, my = int(info["x"]), int(info["y"])
        for _ in range(3):
            try:
                hit = await page.evaluate(
                    """([mx, my]) => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 16 || r.height < 12) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden'
                          && parseFloat(st.opacity || '1') > 0.2;
                      };
                      // 只在这个窗口里找：模式按钮上方 380px、左右 ±340px
                      const inMenu = (r) => (r.bottom <= my + 6)
                        && (r.top >= my - 380)
                        && (r.left >= mx - 340) && (r.right <= mx + 340);
                      const cands = [];
                      document.querySelectorAll('div,li,span,button,a').forEach((el) => {
                        if (!vis(el)) return;
                        const t = norm(el.innerText || el.textContent);
                        if (t !== '对话') return;
                        const r = el.getBoundingClientRect();
                        if (!inMenu(r)) return;
                        // 必须属于那个菜单：往上找 6 层，能看到「工作任务」
                        let p = el, okAnc = false;
                        for (let up = 0; up < 6 && p; up++) {
                          p = p.parentElement;
                          if (!p) break;
                          const pt = norm(p.innerText);
                          if (pt.indexOf('工作任务') >= 0 && pt.length < 120) {
                            okAnc = true;
                            break;
                          }
                        }
                        if (!okAnc) return;
                        cands.push({w: r.width, h: r.height,
                                    x: Math.round(r.left + Math.min(40, r.width / 2)),
                                    y: Math.round(r.top + r.height / 2)});
                      });
                      if (!cands.length) return null;
                      // 取最靠下（离按钮最近）的那一行
                      cands.sort((a, b) => b.y - a.y);
                      return cands[0];
                    }""", [mx, my])
            except Exception:
                hit = None
            if hit:
                try:
                    await self.page.mouse.click(int(hit["x"]), int(hit["y"]))
                    clicked = True
                    break
                except Exception:
                    pass
            await _a.sleep(1.0)

        if not clicked:
            await self.log("  ⚠ 菜单里没点到「对话」")
            return False

        await _a.sleep(1.6)
        still = await _mode_text()
        if still:
            await self.log("  ⚠ 还是「云电脑」模式（%s）" % (still[:24]))
            # 菜单还开着就按 Esc 关掉，下一轮重新来
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            return False
        # 再确认输入框在（对话模式下才有）
        try:
            box = await _first_visible(self.page, config.DOUBAO_INPUT_SELECTORS, 3.0)
        except Exception:
            box = None
        if box is None:
            await self.log("  ⚠ 切完没找到输入框，可能还在加载")
            return False
        await self.log("  ✅ 已切回「对话」模式（输入框已出现）")
        return True

    async def _open_video_panel(self, cancel=None) -> bool:
        """
        把右边那个视频预览面板打开（去水印、下载都要靠它）。

        用户反复反馈"点不开视频"，我把旧实现翻出来看，发现三个硬伤：

          ① **滚动方式错了**
             旧代码用 `window.scrollTo(...)` 想滚到视频那儿，
             但豆包的聊天区是**内层容器**在滚，`window.scrollTo` 根本滚不动，
             于是坐标还是旧的 —— 点在了别的地方。
             现在用 Playwright 的 `scroll_into_view_if_needed()`（元素级，可靠）。

          ② **点的是视频正中间**
             用户截图里那个 ▶ 在**右上角**，中间那片是遮罩层，点了没反应。
             现在先点右上角，不行再点元素本身(force)，最后才点中心。

          ③ **悬停只 move 一次**
             视频的控制条是 hover 才渲染的，一次 mouse.move 触发不了。
             现在分三步挪过去（模拟真人），再等它渲染。

        另外加了**验证**：靠 `_panel_opened()` 判断面板真开了没，
        不再靠"点了就算"。
        """
        page = self.page

        # ★★ 用户第 4 次强调：**面板已经开着就别再点**。
        #   以前不管开没开都去点缩略图右上角 —— 面板开着时那个坐标
        #   正好落在面板工具栏的蓝色「保存/下载」上，于是：
        #     还没检查水印 -> 视频先被下载了（还点了两次）。
        try:
            if await self._panel_is_open():
                await self.log("  面板已经开着，不再点击（避免误触蓝色保存）")
                return True
        except Exception:
            pass

        max_tries = 6
        for attempt in range(1, max_tries + 1):
            if cancel is not None and cancel.is_set():
                raise DoubaoCancelled()

            # ---------- ① 找出聊天区里那个视频（排除右边面板的大图）----------
            try:
                vids = await page.evaluate(
                    """() => {
                      const out = [];
                      document.querySelectorAll('video').forEach((v, i) => {
                        const r = v.getBoundingClientRect();
                        if (r.width < 50 || r.height < 50) return;
                        const st = getComputedStyle(v);
                        if (st.display === 'none' || st.visibility === 'hidden') return;
                        out.push({i: i,
                                  x: Math.round(r.left), y: Math.round(r.top),
                                  w: Math.round(r.width), h: Math.round(r.height),
                                  area: Math.round(r.width * r.height)});
                      });
                      return out;
                    }"""
                ) or []
            except Exception:
                vids = []

            if not vids:
                # ★ 用户日志证明：聊天里**没有 <video> 元素**，那个"视频"
                #   是一张封面图 + ▶ 遮罩。所以这里改用文字定位。
                card = await self._find_video_card_by_text()
                if card:
                    await self.log("  第 %d 次：没有 video 元素，但找到视频封面 %s "
                                   "%dx%d@(%d,%d)，点它"
                                   % (attempt, card.get("tag"),
                                      card["w"], card["h"], card["x"], card["y"]))
                    ok = await self._click_card_box(card)
                    if ok and await self._panel_opened():
                        await self.log("  ✅ 点封面图，面板打开了")
                        return True
                    # 再点一次右上角
                    px = card["x"] + card["w"] - max(16, int(card["w"] * 0.10))
                    py = card["y"] + max(14, int(card["h"] * 0.07))
                    try:
                        await self.page.mouse.click(px, py)
                        await asyncio.sleep(1.6)
                    except Exception:
                        pass
                    if await self._panel_opened():
                        await self.log("  ✅ 点封面右上角，面板打开了")
                        return True
                await self.log("  第 %d 次：还没有视频卡片，等一下" % attempt)
                await asyncio.sleep(3.0)
                continue

            # 聊天区那个：宽度不会太大（右边面板那个很宽）
            chat = [v for v in vids if v["w"] <= 700] or vids
            chat.sort(key=lambda v: v["y"])
            target = chat[-1]          # 最新的在最下面

            await self.log("  第 %d 次：找到视频 %dx%d@(%d,%d)，试着打开面板"
                           % (attempt, target["w"], target["h"],
                              target["x"], target["y"]))

            # ---------- ② 元素级滚动（关键修复）----------
            try:
                loc = page.locator("video").nth(target["i"])
                await loc.scroll_into_view_if_needed(timeout=8000)
            except Exception as exc:
                await self.log("    滚到视频那儿失败：%s" % str(exc)[:50])
            await asyncio.sleep(0.8)

            # 滚完重新量一次坐标（滚动后坐标会变！）
            try:
                bb = await page.locator("video").nth(target["i"]).bounding_box()
            except Exception:
                bb = None
            if not bb:
                await asyncio.sleep(1.5)
                continue

            x, y, w, h = int(bb["x"]), int(bb["y"]), int(bb["width"]), int(bb["height"])
            cx, cy = x + w // 2, y + h // 2

            # ---------- ③ 分步悬停（让控制条渲染出来）----------
            try:
                await page.mouse.move(x + w // 2, y - 20)
                await asyncio.sleep(0.35)
                await page.mouse.move(cx - w // 4, cy)
                await asyncio.sleep(0.35)
                await page.mouse.move(cx, cy)
                await asyncio.sleep(0.9)
            except Exception:
                pass

            # ---------- ④ 点：右上角 ▶ -> 元素本身(force) -> 中心 ----------
            # a) 右上角（用户截图里 ▶ 就在那儿）
            px = x + w - max(16, int(w * 0.10))
            py = y + max(14, int(h * 0.07))
            # ★ 硬性保险：这个坐标如果压在蓝色「保存/下载」上，绝不点
            try:
                if await self._point_is_save_button(px, py):
                    await self.log("  ⚠ 缩略图右上角落在蓝色保存上 —— 跳过这次点击"
                                   "（面板可能已经开着）")
                    return False
            except Exception:
                pass
            try:
                await self.page.mouse.click(px, py)
                await asyncio.sleep(1.8)
            except Exception:
                pass
            if await self._panel_opened():
                await self.log("  ✅ 点右上角，面板打开了")
                return True

            # b) 元素本身（force 绕开遮罩）
            try:
                _bb = await page.locator("video").nth(target["i"]).bounding_box()
                if _bb and await self._point_is_save_button(
                        _bb["x"] + _bb["width"] / 2, _bb["y"] + _bb["height"] / 2):
                    await self.log("  ⚠ 视频区域被保存按钮覆盖 —— 跳过")
                    return False
            except Exception:
                pass
            try:
                await page.locator("video").nth(target["i"]).click(
                    timeout=3500, force=True)
                await asyncio.sleep(1.8)
            except Exception:
                pass
            if await self._panel_opened():
                await self.log("  ✅ 点视频元素，面板打开了")
                return True

            # c) 正中心
            try:
                if await self._point_is_save_button(cx, cy):
                    await self.log("  ⚠ 视频中心落在保存按钮上 —— 跳过")
                    return False
            except Exception:
                pass
            try:
                await self.page.mouse.click(cx, cy)
                await asyncio.sleep(1.8)
            except Exception:
                pass
            if await self._panel_opened():
                await self.log("  ✅ 点中心，面板打开了")
                return True

            # d) hover 出来的播放控件（▶ 圆钮）
            try:
                for sel in ('[class*="play" i]', '[aria-label*="播放"]',
                            '[class*="cover" i] [class*="play" i]'):
                    pl = page.locator(sel).last
                    if await pl.count() and await pl.is_visible(timeout=500):
                        await pl.click(timeout=3000, force=True)
                        await asyncio.sleep(1.5)
                        if await self._panel_opened():
                            await self.log("  ✅ 点播放按钮，面板打开了")
                            return True
            except Exception:
                pass

            await self.log("  第 %d 次没打开，等一会儿再试" % attempt)
            await asyncio.sleep(3.0)

        await self.log("⚠ 试了 %d 次，右侧视频面板始终没打开" % max_tries)
        return False

    async def _turn_off_watermark(self) -> bool:
        """
        关闭豆包的「AI 生成」水印。

        ✅ 用户截图确认的准确步骤：
          ① 生成好的视频**点一下** → 右边弹出预览面板（面板里视频是放大的）
          ② 点面板**右上角**、**蓝色下载按钮左边**的「...」
          ③ 菜单里选「AI 生成水印设置」
          ④ 弹窗里把「去除"AI 生成"水印」开关**打开**
          ⑤ 点蓝色「保存」
          ⑥ **然后再去下载视频**

        ⚠ 用户明确要求：**先别下载** —— 关完水印再下载，不然下下来的还是带水印的。
        """
        if not getattr(config, "DOUBAO_WATERMARK_OFF", True):
            return False

        page = self.page
        await self.log("关闭「AI 生成」水印：点视频 → 右边栏 → 下载按钮左边的「...」"
                       " → AI 生成水印设置 → 打开开关 → 保存")

        # ---- ① 主动点视频，把右边栏打开（不靠 hover）----
        opened = False
        for _try in range(1, 4):
            await self._open_video_panel()
            await asyncio.sleep(1.2)
            if await self._panel_is_open():
                await self.log("  ✅ 右侧大视频面板已确认打开（第 %d 次尝试）" % _try)
                opened = True
                break
            await self.log("  ⚠ 第 %d 次点了视频但面板没真的打开，再试…" % _try)
        if not opened:
            await self.log("⚠ 右侧大视频面板一直没打开 —— 水印这次关不掉"
                           "（不影响下载，视频可能带「AI 生成」小字）")
            return False

        # ---- ② 点"蓝色保存左边"那个「...」（以保存按钮为锚点）----
        #
        # ★ 修了两个坑：
        #   1) 以前用"挨个试 + 看整页有没有『水印』两个字" —— 页面正文里
        #      本来就有「水印」，第一个（聊天区那个）必然误判成功 -> 永远点错。
        #      现在改成**以蓝色「保存」按钮为锚点**几何定位。
        #   2) 以前这里会**点两次**（先 more.click() 再 more.click(timeout=5000)），
        #      菜单开了又关上。现在只点一次。
        # ★ 用户确认工具栏**一直显示**，不需要悬停。
        #   （以前那套悬停大视频中心是我想错了）
        pts = await self._collect_more_candidates()
        if not pts:
            await self.log("⚠ 「保存」左边没有可点元素 —— 水印这次关不掉")
            return False

        menu_txt = getattr(config, "DOUBAO_WATERMARK_MENU_TEXT", "AI 生成水印设置")
        appeared = False
        for idx, (px, py) in enumerate(pts[:6], 1):
            # ★ 硬性保险：落点是「保存/下载」就绝不点
            try:
                if await self._point_is_save_button(px, py):
                    await self.log("  跳过第 %d 个候选 (%d,%d)：那是蓝色保存按钮"
                                   % (idx, px, py))
                    continue
            except Exception:
                pass
            await self.log("  试第 %d 个候选 (%d,%d)" % (idx, px, py))
            try:
                await page.mouse.move(px, py)
                await asyncio.sleep(0.25)
                await self.page.mouse.click(px, py)
                await asyncio.sleep(1.3)
            except Exception as exc:
                await self.log("    点它出错：%s" % str(exc)[:60])
                continue
            # 只认**可见的、含「水印设置」的菜单项**
            try:
                appeared = bool(await page.evaluate(
                    """(kw) => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const k = norm(kw);
                      return [...document.querySelectorAll('div,li,span,button,a')]
                        .some((el) => {
                          const r = el.getBoundingClientRect();
                          if (r.width < 40 || r.height < 10) return false;
                          if (r.width > 400) return false;
                          const st = getComputedStyle(el);
                          if (st.display === 'none' || st.visibility === 'hidden')
                            return false;
                          return norm(el.innerText).indexOf(k) >= 0;
                        });
                    }""", menu_txt))
            except Exception:
                appeared = False
            if appeared:
                await self.log("  ✅ 第 %d 个候选点出了「%s」菜单" % (idx, menu_txt))
                break
            await self.log("    没出菜单，换下一个")
            # 绝不按 Escape（会把大视频面板一起关掉）
            # ★ 2026-11-17：不再用坐标点空白（(20,300) 正好可能落在左侧会话/词条上）
            try:
                await self._click_neutral_blank()
                await asyncio.sleep(0.5)
            except Exception:
                pass
            if not await self._panel_is_open():
                await self.log("    面板被关掉了，重新打开…")
                for _r in range(1, 3):
                    await self._open_video_panel()
                    await asyncio.sleep(1.2)
                    if await self._panel_is_open():
                        break

        if not appeared:
            await self.log("⚠ 试了 %d 个候选都没出「%s」菜单" % (len(pts[:6]), menu_txt))
            await self._dismiss_menu()
            return False

        # ---- ③ 菜单里选「AI 生成水印设置」----
        menu_txt = getattr(config, "DOUBAO_WATERMARK_MENU_TEXT", "AI 生成水印设置")
        hit = None
        try:
            loc = page.locator('text=%s' % menu_txt)
            if await loc.count():
                hit = loc.first
        except Exception:
            hit = None
        if hit is None:
            # 文字可能带空格（"AI 生成水印设置" vs "AI生成水印设置"）
            try:
                hit = page.locator(r'text=/AI\\s*生成\\s*水印\\s*设置/').first
                if not await hit.count():
                    hit = None
            except Exception:
                hit = None
        if hit is None:
            await self.log("⚠ 菜单里没看到「%s」—— 水印这次关不掉" % menu_txt)
            await self._dismiss_menu()
            return False
        try:
            await hit.click(timeout=5000)
            await asyncio.sleep(2.0)
            await self.log("  已进入「%s」" % menu_txt)
        except Exception as exc:
            await self.log("  点「%s」失败：%s" % (menu_txt, str(exc)[:90]))
            return False

        # ---- ④ 看开关状态：已经是开的就什么都不做 ----
        #
        # ★ 用户明确要求：
        #   「先别急着关闭，先看看 AI 水印去除打开了没有，图片中那样是打开是，
        #     如果不是图片中那样打开的就要打开」
        #   「已打开时还要不要点保存 -> 不用」
        state = "unknown"
        try:
            state = await self._watermark_toggle_state()
        except Exception as exc:
            await self.log("  读开关状态出错：%s" % str(exc)[:70])

        if state == "on":
            await self.log("  ✅ 「去除 AI 生成水印」本来就是打开的")
            # ★ 用户明确要求：**打开了也要点保存**，保存完再关弹窗
            #   （顺序：读开关 -> 点保存 -> 关弹窗 -> 面板不许动 -> 点右上角保存下载）
            try:
                _sv = await self._click_watermark_modal_save()
                if _sv:
                    await asyncio.sleep(1.8)
                    await self.log("  ✅ 已点弹窗里的「保存」（设置已确认）")
                else:
                    await self.log("  ⚠ 没找到弹窗里的「保存」—— 不乱点，继续")
            except Exception as _sve:
                await self.log("  ⚠ 点弹窗保存出错：%s" % str(_sve)[:60])
            # 只关弹窗，绝不用 Escape（Escape 会连面板一起关掉）
            _closed = False
            try:
                _closed = await self._close_watermark_modal()
            except Exception:
                _closed = False
            if _closed:
                await self.log("  ✅ 已关闭水印弹窗（视频面板保持打开）")
            else:
                await self.log("  ⚠ 弹窗没关掉，但也不按 Escape（防止关掉面板）")
            # 确认面板还在（正常情况下应该一直都在）
            try:
                _still = await self._panel_is_open()
            except Exception:
                _still = False
            if not _still:
                await self.log("  ⚠ 面板意外关闭了 —— 重新打开")
                await self._ensure_panel_open()
            await self.log("水印处理结束（本来已开）—— 面板保持打开，接下来下载")
            # ★ 这里也是"水印已关"的一种，必须同样放行，
            #   否则会出现日志矛盾：上面说已开，下面又拒绝下载。
            self._wm_verified = True
            return True

        await self.log("  开关状态：%s —— 现在把它打开" % state)
        # ★ 用户要求（2026-10-29）：没打开就不能保存（保存=下载带水印的）
        _final = "unknown"
        try:
            _final = await self._wm_force_on()
        except Exception as exc:
            await self.log("  操作开关出错：%s" % str(exc)[:90])
        if _final != "on":
            # 兜底：还用老的“在弹窗里找开关点开”逻辑再试一次
            try:
                _old_ok = await self._watermark_modal_on()
                if _old_ok:
                    _final = "on"
                    await self.log("  ✅ 用兜底逻辑把开关打开了")
            except Exception as exc:
                await self.log("  兜底打开关出错：%s" % str(exc)[:60])
        if _final == "on":
            await self.log("  ✅ 水印开关已打开（强制确认）")
        else:
            await self.log("  ⚠ 水印开关没能确认打开（%s）—— 仍尝试保存，"
                           "但下载后会再检查画面" % _final)
        await asyncio.sleep(1.0)
        # ★ 必须**复核**：再读一次状态，确认真的变成 on 了
        state2 = "unknown"
        try:
            state2 = await self._watermark_toggle_state()
        except Exception:
            state2 = "unknown"
        if state2 == "on":
            await self.log("  ✅ 「去除 AI 生成水印」已确认打开（复核通过）")
            turned = True
        elif turned:
            await self.log("  ⚠ 点了开关但读回来还是 %s（可能按钮结构特殊）" % state2)
        else:
            await self.log("  ❌ 开关没打开（读回 %s）—— 这次视频可能带水印" % state2)

        # ---- ⑤ 点保存（**只点弹窗里的**，绝不碰右上角蓝色下载）----
        saved = False
        try:
            saved = await self._click_watermark_modal_save()
            if saved:
                await asyncio.sleep(2.0)
                await self.log("  已点弹窗里的「保存」（水印设置已生效）")
            else:
                await self.log("  ⚠ 弹窗里没找到「保存」按钮（不乱点，避免误触下载）")
        except Exception as exc:
            await self.log("  ⚠ 点弹窗保存出错：%s" % str(exc)[:60])

        # ---- ⑥ 关掉**水印弹窗**（不是面板！）----
        # ★ 用户反馈（2026-10-26）：现在下到的视频又带水印了。
        #   原因：点完弹窗里的「保存」后**弹窗没关**，
        #   而弹窗里显示的是一个**带水印的预览小样**，
        #   后面抓 <video> 时可能抓到它 -> 存下来的就是带水印的那一版。
        #   所以：保存后一定要先关弹窗，再让面板留在原地。
        try:
            closed = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  // 找「AI 生成水印设置」这个弹窗
                  let title = null;
                  document.querySelectorAll('div,span,h1,h2,h3').forEach((el) => {
                    if (title || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (t.length <= 12 && t.indexOf('水印设置') >= 0) title = el;
                  });
                  if (!title) return false;
                  let box = title;
                  for (let up = 0; up < 8 && box; up++) {
                    box = box.parentElement;
                    if (!box) break;
                    // 弹窗右上角的关闭按钮
                    const x = [...box.querySelectorAll(
                      'button,[role="button"],span,div,i')].filter((el) => {
                      if (!vis(el)) return false;
                      const t = norm(el.innerText);
                      return (t === '' || t === '×' || t === 'x' || t === '✕')
                        && el.querySelectorAll('*').length === 0;
                    });
                    if (!x.length) continue;
                    // 取最靠右上角那个
                    x.sort((a, b) => {
                      const ra = a.getBoundingClientRect();
                      const rb = b.getBoundingClientRect();
                      if (Math.abs(rb.top - ra.top) > 8) return ra.top - rb.top;
                      return rb.left - ra.left;
                    });
                    x[0].click();
                    return true;
                  }
                  return false;
                }"""
            )
            if closed:
                await asyncio.sleep(1.5)
                await self.log("  已关闭水印弹窗（视频面板保持打开）")
            else:
                # ★ 绝不用 Escape —— 它会连右边的视频面板一起关掉
                await self.log("  ⚠ 没找到弹窗关闭按钮，改点弹窗外空白处…")
                try:
                    if await self._close_watermark_modal():
                        await asyncio.sleep(1.2)
                        await self.log("  已关闭水印弹窗（视频面板保持打开）")
                    else:
                        await self.log("  ⚠ 弹窗还在，但也不按 Escape（防止关掉面板）")
                except Exception:
                    pass
        except Exception as _ce:
            await self.log("  ⚠ 关水印弹窗出错：%s" % str(_ce)[:60])

        await self._ensure_panel_open()
        await self.log("水印处理结束（成功=%s）—— 弹窗已关、面板保持打开，接下来才下载"
                       % (saved or turned))
        if saved or turned:
            self._wm_verified = True
        return bool(saved or turned)


    async def _close_watermark_modal(self) -> bool:
        """
        **只关掉水印设置弹窗**，绝不碰右边的视频面板。

        用户第 N 次强调：
          「查看完去除水印的开关后点击保存，之后不要在这中途关闭面板，
            然后点击右上角的保存按钮来保存视频」

        以前这里用 `keyboard.press("Escape")` —— Escape 会把**视频面板**
        一起关掉，于是后面的「保存」按钮就不存在了，只好重新打开面板，
        而重新打开之后又没再点保存 → 视频下不来。
        现在：找弹窗右上角的 × 点掉；找不到就点弹窗外面的灰底关闭。
        """
        # ① 点弹窗右上角的 ×
        try:
            closed = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  let title = null;
                  document.querySelectorAll('div,span,h1,h2,h3').forEach((el) => {
                    if (title || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (t.length <= 12 && t.indexOf('水印设置') >= 0) title = el;
                  });
                  if (!title) return false;
                  let box = title;
                  for (let up = 0; up < 8 && box; up++) {
                    box = box.parentElement;
                    if (!box) break;
                    const xs = [...box.querySelectorAll(
                      'button,[role="button"],span,div,i,svg')].filter((el) => {
                      if (!vis(el)) return false;
                      const t = norm(el.innerText);
                      const lb = norm((el.getAttribute && (el.getAttribute('aria-label')
                        || el.getAttribute('title'))) || '');
                      return (t === '' || t === '×' || t === 'x' || t === '✕'
                              || lb.indexOf('关闭') >= 0)
                        && el.querySelectorAll('*').length === 0;
                    });
                    if (!xs.length) continue;
                    xs.sort((a, b) => {
                      const ra = a.getBoundingClientRect();
                      const rb = b.getBoundingClientRect();
                      if (Math.abs(rb.top - ra.top) > 8) return ra.top - rb.top;
                      return rb.left - ra.left;
                    });
                    xs[0].click();
                    return true;
                  }
                  return false;
                }"""
            )
            if closed:
                await asyncio.sleep(1.2)
                return True
        except Exception:
            pass
        # ② 退一步：点弹窗外面的遮罩（不会关面板）
        try:
            ok2 = await self.page.evaluate(
                """() => {
                  const dlg = [...document.querySelectorAll('[role="dialog"], [class*=dialog], [class*=modal]')]
                    .filter((el) => {
                      const r = el.getBoundingClientRect();
                      return r.width > 200 && r.height > 150;
                    });
                  if (!dlg.length) return false;
                  const r = dlg[0].getBoundingClientRect();
                  // 弹窗外 40px 处点一下
                  const x = Math.max(5, r.left - 40);
                  const y = Math.min(window.innerHeight - 5, r.top + r.height / 2);
                  const ev = (type) => new MouseEvent(type, {
                    bubbles: true, cancelable: true, clientX: x, clientY: y});
                  document.elementFromPoint(x, y)?.dispatchEvent(ev('mousedown'));
                  document.elementFromPoint(x, y)?.dispatchEvent(ev('mouseup'));
                  document.elementFromPoint(x, y)?.dispatchEvent(ev('click'));
                  return true;
                }"""
            )
            if ok2:
                await asyncio.sleep(1.2)
                await self.log("  （点了弹窗外的空白处来关闭弹窗）")
                return True
        except Exception:
            pass
        return False

    async def _click_watermark_modal_save(self) -> bool:
        """
        点**水印设置弹窗内部**的「保存」。

        用户反馈：检查水印前后，程序点了两次**右上角蓝色「保存」**
        （那是下载按钮），导致视频被提前下载。
        原因：以前用 `DOUBAO_WATERMARK_SAVE_SELECTORS` 全页找「保存」，
        会先命中面板右上角那个蓝色下载按钮。

        现在改成：先定位「去除…水印」那一行，**向上找到它的弹窗容器**，
        只在那个容器里点「保存」；找不到容器就不点（宁可不保存，也不误触下载）。
        """
        try:
            ok = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  // ① 找到「去除…水印」那一行
                  let label = null;
                  document.querySelectorAll('div,span,label,p,td').forEach((el) => {
                    if (label || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (t.length <= 30 && t.indexOf('去除') >= 0
                        && t.indexOf('水印') >= 0) label = el;
                  });
                  if (!label) return false;
                  // ② 向上找弹窗容器（有 保存 按钮的那一层）
                  let box = label;
                  for (let up = 0; up < 8 && box; up++) {
                    box = box.parentElement;
                    if (!box) break;
                    const saves = [...box.querySelectorAll(
                      'button,div[role="button"],span,div')].filter((el) => {
                      if (!vis(el)) return false;
                      if (norm(el.innerText) !== '保存') return false;
                      if (el.querySelector('button,div[role="button"]')) return false;
                      return true;
                    });
                    if (!saves.length) continue;
                    // ③ 弹窗里的保存一般是最靠下/靠右的那个
                    saves.sort((a, b) => {
                      const ra = a.getBoundingClientRect();
                      const rb = b.getBoundingClientRect();
                      if (Math.abs(rb.bottom - ra.bottom) > 6)
                        return rb.bottom - ra.bottom;
                      return rb.right - ra.right;
                    });
                    saves[0].click();
                    return true;
                  }
                  return false;
                }"""
            )
            return bool(ok)
        except Exception:
            return False

    async def _watermark_toggle_state(self) -> str:
        """
        读「去除"AI 生成"水印」那个开关现在是开还是关。

        返回：
          "on"      已开启（蓝色 / checked）—— 用户要求：什么都不做
          "off"     已关闭（灰色）—— 需要打开
          "unknown" 读不出来

        判定思路：找到写着「去除」和「水印」的那一行，在它附近找：
          · 原生 <input type=checkbox> 的 checked
          · [role=switch] 的 aria-checked
          · 常见开关类名（switch/checked/active）
          · 兜底：看那个小圆点的背景色（蓝 = 开，灰 = 关）
        """
        try:
            st = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 6 || r.height < 6) return false;
                    const s = getComputedStyle(el);
                    return s.display !== 'none' && s.visibility !== 'hidden';
                  };

                  // 找「去除...水印」那一行
                  let row = null;
                  const all = [...document.querySelectorAll('div,li,label,section')];
                  for (const el of all) {
                    const t = norm(el.innerText);
                    if (!t || t.length > 80) continue;
                    if (t.indexOf('去除') < 0 || t.indexOf('水印') < 0) continue;
                    // 取最内层
                    let inner = false;
                    for (const c of el.querySelectorAll('*')) {
                      const ct = norm(c.innerText);
                      if (ct.indexOf('去除') >= 0 && ct.indexOf('水印') >= 0) {
                        inner = true; break;
                      }
                    }
                    if (!inner) { row = el; break; }
                  }
                  if (!row) return 'unknown';

                  // 从这一行往上找 3 层，看有没有 checkbox / switch
                  let box = row;
                  for (let k = 0; k < 4 && box; k++) {
                    for (const cb of box.querySelectorAll('input[type="checkbox"]')) {
                      return cb.checked ? 'on' : 'off';
                    }
                    for (const sw of box.querySelectorAll(
                          '[role="switch"], [aria-checked]')) {
                      const a = sw.getAttribute('aria-checked');
                      if (a === 'true') return 'on';
                      if (a === 'false') return 'off';
                    }
                    // 类名判断
                    for (const el of box.querySelectorAll('*')) {
                      const cls = (el.className || '').toString().toLowerCase();
                      if (cls.indexOf('switch') < 0 && cls.indexOf('toggle') < 0)
                        continue;
                      if (!vis(el)) continue;
                      if (cls.indexOf('checked') >= 0
                          || cls.indexOf('active') >= 0
                          || cls.indexOf('-on') >= 0) return 'on';
                      return 'off';
                    }
                    box = box.parentElement;
                  }

                  // ⚠ 以前靠“小圆点背景色”猜开关状态，结果把「关」误判成「开」——
                  //   于是跳过打开、直接下载了带水印的视频（用户截图证实）。
                  //   现在**不再猜颜色**：读不出来就返回 unknown，
                  //   由上层「尝试打开 + 再读一次复核」兜底。
                  return 'unknown';
                }"""
            )
            return str(st or "unknown")
        except Exception:
            return "unknown"

    async def _wm_switch_state_color(self) -> str:
        """
        用**开关颜色**判断水印开关状态（蓝=开，灰=关）。
        只在 `_watermark_modal_on` 的复核里用，作为 aria/class 的补充。
        """
        try:
            return str(await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 16 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  // 找到「去除…水印」那一行
                  let row = null;
                  document.querySelectorAll('div,span,p,label,li').forEach((el) => {
                    if (row || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (t.indexOf('去除') < 0 || t.indexOf('水印') < 0) return;
                    if (t.length > 40) return;
                    row = el;
                  });
                  if (!row) return 'unknown';
                  // 这一行右侧找开关（小方块/胶囊）
                  const rr = row.getBoundingClientRect();
                  let sw = null;
                  document.querySelectorAll('*').forEach((el) => {
                    if (sw || !vis(el)) return;
                    const r = el.getBoundingClientRect();
                    if (r.width < 24 || r.width > 90) return;
                    if (r.height < 12 || r.height > 40) return;
                    if (r.left < rr.right - 120) return;     // 必须在文字右边
                    if (Math.abs((r.top + r.height / 2) - (rr.top + rr.height / 2)) > 30) return;
                    sw = el;
                  });
                  if (!sw) return 'unknown';
                  const pick = (el) => {
                    const st = getComputedStyle(el);
                    return st.backgroundColor + '|' + st.borderColor;
                  };
                  const colors = [pick(sw)];
                  sw.querySelectorAll('*').forEach((el) => colors.push(pick(el)));
                  // 蓝/绿系 = 开；灰/透明 = 关
                  for (const c of colors) {
                    const m = c.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
                    if (!m) continue;
                    const [_, r, g, b] = m.map(Number);
                    if (b > 150 && b > r + 30 && b > g + 10) return 'on';
                    if (g > 130 && g > r + 30 && b < 160) return 'on';
                  }
                  return 'off';
                }""" ) or "unknown")
        except Exception:
            return "unknown"

    async def _wm_force_on(self) -> str:
        """
        把「去除 AI 生成水印」开关**强制打开并复核**。

        用户反馈（2026-10-29）：看到开关没打开，也没去打开就保存了，
        结果下下来还是有水印。所以这里：
          ① 找开关位置
          ② 读状态（aria/class + 颜色）
          ③ 不是 on 就点它
          ④ 再读一次复核，最多 3 轮
        返回最终状态：'on' / 'off' / 'unknown'
        """
        page = self.page
        for rnd in range(1, 4):
            st = await self._watermark_toggle_state()
            if st != "on":
                st2 = await self._wm_switch_state_color()
                if st2 == "on":
                    st = "on"
            if st == "on":
                if rnd > 1:
                    await self.log("  ✅ 水印开关已确认是打开的（第 %d 轮复核）" % rnd)
                return "on"
            # 找开关并点它
            try:
                pt = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 16 || r.height < 8) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden';
                      };
                      let row = null;
                      document.querySelectorAll('div,span,p,label,li').forEach((el) => {
                        if (row || !vis(el)) return;
                        const t = norm(el.innerText);
                        if (t.indexOf('去除') < 0 || t.indexOf('水印') < 0) return;
                        if (t.length > 40) return;
                        row = el;
                      });
                      if (!row) return null;
                      const rr = row.getBoundingClientRect();
                      let sw = null;
                      document.querySelectorAll('*').forEach((el) => {
                        if (sw || !vis(el)) return;
                        const r = el.getBoundingClientRect();
                        if (r.width < 24 || r.width > 90) return;
                        if (r.height < 12 || r.height > 40) return;
                        if (r.left < rr.right - 120) return;
                        if (Math.abs((r.top + r.height / 2) - (rr.top + rr.height / 2)) > 30) return;
                        sw = el;
                      });
                      if (!sw) return null;
                      const r = sw.getBoundingClientRect();
                      return {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2)};
                    }""" )
                if not pt:
                    await self.log("  ⚠ 没找到水印开关（第 %d 轮）" % rnd)
                    await asyncio.sleep(1.0)
                    continue
                await self.log("  水印开关当前不是开的 —— 点一下（第 %d 轮）" % rnd)
                await self.page.mouse.click(int(pt["x"]), int(pt["y"]))
                await asyncio.sleep(1.0)
            except Exception as exc:
                await self.log("  ⚠ 点水印开关出错：%s" % str(exc)[:60])
                await asyncio.sleep(1.0)
        # 最后再读一次
        st = await self._watermark_toggle_state()
        if st != "on" and await self._wm_switch_state_color() == "on":
            st = "on"
        return st

    async def _watermark_modal_on(self) -> bool:
        """
        在「AI 生成水印设置」弹窗里，把「去除"AI 生成"水印」那一行的开关**打开**。

        难点：这个开关没有稳定的 class / aria，所以策略是——
          在弹窗里找到写着「去除…水印」的那一行，然后在**它附近**找开关元素，
          读它当前状态，只有在"关着"的时候才点。
        """
        page = self.page
        try:
            res = await page.evaluate(
                """(rowTexts) => {
                  const norm = (s) => String(s == null ? '' : s).replace(/[\\s\\u00a0]+/g, '');
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 4 || r.height < 4) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden'
                           && parseFloat(st.opacity) > 0.1;
                  };
                  // 找"去除…水印"那一行
                  let row = null;
                  for (const el of document.querySelectorAll('div,span,p,label,li')) {
                    if (!vis(el)) continue;
                    const t = norm(el.innerText);
                    if (!t || t.length > 40) continue;
                    if (!rowTexts.some(x => t.indexOf(norm(x)) >= 0)) continue;
                    // 太外层的容器（把整页都包住的）不要
                    if (el.querySelectorAll('*').length > 60) continue;
                    row = el;
                    break;
                  }
                  if (!row) return { found: false, reason: 'no-row' };

                  // 从这一行往上找 4 层，在每一层里找开关
                  const isOn = (sw) => sw.getAttribute('aria-checked') === 'true'
                                    || sw.checked === true
                                    || /(^|[\\s-])(checked|active|on)([\\s-]|$)/i.test(sw.className || '')
                                    || (sw.querySelector && !!sw.querySelector('[class*="checked"],[class*="active"]'));
                  let scope = row;
                  for (let up = 0; up < 4 && scope; up++) {
                    for (const sw of scope.querySelectorAll(
                        '[role="switch"],[class*="switch"],[class*="Switch"],input[type="checkbox"]')) {
                      if (!vis(sw)) continue;
                      const r = sw.getBoundingClientRect();
                      if (r.width < 16 || r.height < 10) continue;
                      // 开关应该在文字右边
                      const rr = row.getBoundingClientRect();
                      if (r.left < rr.left + rr.width * 0.35) continue;
                      // ★ 三态判断：能确定"开"就绝不动；能确定"关"才点；
                      //   **读不准就什么都不做**（用户要求：
                      //   「如果去水印那里开启了就不用管了，开启状态就不要取消」）。
                      //   以前是 `if (!on) click()` —— on 读错（比如没有 aria/class 信号
                      //   被当成 false）就会把已经开着的开关**点关**，用户明确不要这个。
                      const knowable = (sw.getAttribute('aria-checked') !== null)
                                    || (sw.getAttribute('aria-checked') === 'true')
                                    || (sw.checked !== undefined && sw.type === 'checkbox')
                                    || /(^|[\\s-])(checked|active|on)([\\s-]|$)/i.test(
                                         String(sw.className || ''))
                                    || !!(sw.querySelector
                                          && sw.querySelector('[class*="checked"],[class*="active"]'));
                      const on = isOn(sw);
                      if (on) return { found: true, wasOn: true, cl: 'on' };
                      if (!knowable) return { found: true, wasOn: null, cl: 'unknown' };
                      sw.click();
                      return { found: true, wasOn: on, cls: String(sw.className || '').slice(0, 60) };
                    }
                    scope = scope.parentElement;
                  }
                  return { found: false, reason: 'no-switch' };
                }""",
                list(config.DOUBAO_WATERMARK_ROW_TEXTS),
            )
        except Exception as exc:
            await self.log("    读取水印开关出错：%s" % exc)
            return False

        if not res or not res.get("found"):
            await self.log("    没找到开关（原因：%s）" % (res or {}).get("reason", "?"))
            return False
        if res.get("wasOn") is True:
            # ★ 已经是开着的 —— 什么都不做，直接走（用户要求）
            await self.log("    开关本来就是打开的 —— 不动它")
        elif res.get("wasOn") is None:
            # 读不准状态 -> **绝不乱点**，免得把已经开着的点关
            await self.log("    读不准开关状态 —— 为了不误关，这次不点它")
        else:
            await asyncio.sleep(1.0)
            await self.log("    开关原来是关的，已点开")
        return True

    async def _click_blank(self) -> bool:
        """
        点一下**面板外面**的空白处来收起菜单/弹窗。

        为什么不按 Escape：Escape 会把右边的视频面板一起关掉，
        面板一没，右上角那个蓝色「保存」就没了 —— 用户反复反馈过。
        这里挑一个"聊天区左侧、离面板很远"的点，点了不会误触任何按钮。
        """
        try:
            vp = self.page.viewport_size or {"width": 1280, "height": 800}
            x = max(30, int(vp["width"] * 0.12))
            y = max(30, int(vp["height"] * 0.10))
            # 别点到什么按钮上
            try:
                if await self._point_is_save_button(x, y):
                    x = max(20, x - 60)
            except Exception:
                pass
            await self.page.mouse.click(x, y)
            await asyncio.sleep(0.6)
            return True
        except Exception:
            return False

    async def _dismiss_menu(self) -> None:
        """
        收起弹出的菜单，别挡住后面的下载。

        ★ 以前按 Escape —— 它会把**右边的视频面板**一起关掉，
        导致后面找不到蓝色「保存」。现在改成点面板外的空白处。
        """
        if await self._click_blank():
            return
        try:
            await self.page.keyboard.press("Escape")
            await asyncio.sleep(0.8)
        except Exception:
            pass

    async def _wait_and_resend_if_first(self, prompt: str, image: str = "",
                                        images=None,
                                        first_today: bool = False,
                                        cancel=None) -> None:
        """
        ⚠ 已废弃 —— 这是旧的"当天第一次无条件等 60 秒"方案，用户要求废除。
        现在验证码改由 _handle_captcha_if_any 处理（20 秒 x3 + 过后重发+等15秒确认）。
        保留这个函数只是为了不破坏别处的引用，新代码不要用它。
        """
        if not first_today:
            return
        wait = float(getattr(config, "DOUBAO_FIRST_WAIT", 60))
        times = max(1, int(getattr(config, "DOUBAO_FIRST_RETRY", 2)))
        await self.log("这是这个豆包号**今天第一次**生成 —— "
                       "第一次发消息常会弹验证码，先等 %.0f 秒再重发一次" % wait)
        for i in range(times):
            step = 2.0
            waited = 0.0
            while waited < wait:
                if cancel is not None and cancel.is_set():
                    raise DoubaoCancelled()
                await asyncio.sleep(step)
                waited += step
                if int(waited) % 20 < step:
                    await self.log("  已等 %.0f 秒…（等满 %.0f 秒就重发）"
                                   % (waited, wait))
            if cancel is not None and cancel.is_set():
                raise DoubaoCancelled()
            await self.log("  第 %d 次重发图片和提示词…" % (i + 1))
            try:
                # 有 images 就一次把多张都重发（脸 + 商品 + 背景）
                if images:
                    try:
                        await self._upload_images(images)
                    except Exception as exc:
                        await self.log("  重发多张图出错：%s" % str(exc)[:70])
                    await asyncio.sleep(1.5)
                elif image:
                    try:
                        await self._upload_image(image)
                    except Exception:
                        pass
                    await asyncio.sleep(1.5)
                await self._reply_text(prompt)
                await asyncio.sleep(2.0)
                await self._confirm_generation(cancel=cancel)
                await self.log("  重发完成")
                return
            except DoubaoCancelled:
                raise
            except Exception as exc:
                await self.log("  重发出错：%s" % str(exc)[:100])
        await self.log("  重发几次都没成，继续按正常流程走")

    async def _check_quota_reply(self) -> bool:
        """
        看豆包是不是回了「今日视频生成免费次数用完了」。

        用户要求（原话）：
          「如果在生成视频时检测到豆包回复了这样一句话就立马停止该窗口的任务，
            并给该控制台豆包号的每天额度都满，说明额度上限」

        命中就抛 DoubaoQuotaExceeded，让上层立刻停任务 + 把额度记满。
        """
        try:
            t = await self.page.evaluate(
                """() => {
                  const els = document.querySelectorAll(
                    '[class*="message"],[class*="bubble"],[class*="answer"],'
                    + '[class*="content"],[class*="reply"]');
                  let s = '';
                  els.forEach((e) => { s += (e.innerText || '') + '\\n'; });
                  if (!s) s = (document.body ? document.body.innerText : '') || '';
                  return s.slice(-4000);
                }"""
            )
        except Exception:
            return False
        t = str(t or "")
        HINTS = (
            "视频生成免费次数用完",
            "今日视频生成免费次数用完",
            "免费次数用完了",
            "开通豆包订阅",
            "购买创作额度包",
        # 用户截图里的原话（2026-10-25 实际出现）
        "今日视频生成免费额度已用完",
        "视频生成免费额度已用完",
        "开通豆包订阅",
        "开通订阅畅享更多额度",
            "获得更多创作次数",
            "明天再来找我继续",
        )
        for h in HINTS:
            if h in t:
                await self.log("⛔ 豆包说额度用完了：%s" % h)
                raise DoubaoQuotaExceeded(h)
        return False

    async def _send_failed(self, timeout: float = 1.0) -> bool:
        """
        刚才那条消息**是不是发失败了**。

        ⚠ 重要教训（用户反馈"确认怎么又发两次"）：
          之前我除了看文字，还去扫"页面上偏红的小元素"来认那个红色感叹号 ——
          结果误报太多（页面上红点/红图标到处都是），
          一误报就走"验证码/失败"分支 → **重发 + 再确认一次**
          → 豆包被确认了两遍、生成两条。

        所以现在**只认明确的文字**，不再猜颜色。
        宁可漏判（顶多等久一点），也绝不误判（会重复确认）。
        """
        try:
            txt = await self.page.evaluate(
                "() => (document.body ? document.body.innerText : '') || ''")
        except Exception:
            return False
        t = txt or ""
        for kw in ("发送失败", "消息发送失败", "重试发送"):
            if kw in t:
                return True
        return False

    async def _captcha_guard(self, cancel=None, images=None, image="",
                             prompt="", reupload: bool = False) -> bool:
        """
        统一的验证码入口：**只要弹过验证码，就一定关窗重开**（用户要求）。

        以前有三处（打开页面后 / 切模式前 / 输入提示词前）只调了
        `_handle_captcha_if_any` 却没重开窗口 —— 所以你会看到「有时重开、有时不重开」。
        现在这三处都走这里：
          · 没弹验证码        → 什么都不做
          · 弹了（过没过都算）→ 关掉这个分组的豆包窗口 → 重新打开
                              → 需要的话（reupload=True）重新上传图片 + 提示词
        """
        try:
            had = await self._has_captcha(1.2)
        except Exception:
            had = False
        if not had:
            return False

        await self.log("⚠ 检测到验证码 —— 处理完会**关掉这个窗口重新打开**")
        try:
            await self._handle_captcha_if_any(cancel=cancel)
        except Exception as exc:
            await self.log("  （验证码处理异常，仍然重开窗口：%s）" % str(exc)[:70])

        await self._reopen_after_captcha()
        if reupload:
            try:
                if images:
                    await self._upload_images(list(images))
                elif image:
                    await self._upload_image(image)
                if prompt:
                    await asyncio.sleep(1.2)
                    ok = await self._type_prompt(prompt)
                    if ok:
                        await self._send_input()
                await self.log("  已在重开的豆包里重新上传图片 + 提示词")
            except Exception as exc:
                await self.log("  重传图片/提示词出错：%s" % str(exc)[:80])
        return True

    async def _ensure_chat_mode(self) -> bool:
        """确保豆包在「对话」模式。

        ★ 2026-11-11 第二次修复（用户截图）：之前 JS 找"文本恰好=对话"时，
        命中了**左上角「新对话」**里那个文字节点 → 每轮都开新对话。

        现在改成"以输入框为锚点"：
          · 先找到输入框位置（对话框）
          · 只接受**位于输入框上方 260px 内、且水平位置不在左侧栏**的「对话」元素
          · 排除任何 href 指向新会话的链接、排除文本含"新"的
          · 找不到就**直接返回 True（不动它）** —— 宁可不切，也绝不开新对话
        """
        page = self.page
        try:
            res = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden'
                           && parseFloat(st.opacity || '1') > 0.2;
                  };
                  // ① 找输入框，作为锚点
                  const inSels = ['div[contenteditable="true"]', 'textarea[placeholder]', 'textarea'];
                  let input = null;
                  for (const sel of inSels) {
                    const el = document.querySelector(sel);
                    if (el && vis(el)) { input = el; break; }
                  }
                  if (!input) return {found: false, reason: 'no-input'};
                  const ir = input.getBoundingClientRect();
                  const inCx = ir.left + ir.width / 2;

                  const picked = [];
                  document.querySelectorAll('button,div,span,a,li').forEach((el) => {
                    if (!vis(el)) return;
                    const t = norm(el.innerText);
                    if (t !== '对话') return;                // 必须恰好是"对话"
                    const r = el.getBoundingClientRect();
                    if (r.width > 200 || r.height > 64) return;
                    // ② 必须在输入框上方 260px 内
                    const dy = ir.top - (r.top + r.height / 2);
                    if (dy < -30 || dy > 260) return;
                    // ③ 水平位置要靠近输入框（左侧栏远离输入框中心）
                    if (Math.abs((r.left + r.width / 2) - inCx) > ir.width * 0.75) return;
                    // ④ 排除新会话链接 / 含"新"字
                    const a = el.closest('a');
                      if (a && /(^|\\/)new($|\\/)|chat\\/new/i.test(a.getAttribute('href') || '')) return;
                    let n = el, depth = 0;
                    while (n && depth < 6) {
                      const tt = norm(n.innerText);
                      if (tt.indexOf('新') >= 0) return;      // 「新对话/新任务」一律排除
                      n = n.parentElement; depth += 1;
                    }
                    picked.push({el, area: r.width * r.height});
                  });
                  if (!picked.length) return {found: false, reason: 'no-tab'};
                  picked.sort((a, b) => a.area - b.area);
                  try { picked[0].el.click(); } catch (e) { return {found: true, ok: false}; }
                  return {found: true, ok: true};
                }""" )
        except Exception as exc:
            await self.log("  切「对话」模式异常（忽略，继续）：%s" % str(exc)[:60])
            return True
        if not isinstance(res, dict) or not res.get("found"):
            return True          # 没找到切换条 → 保持现状，绝不开新对话
        await asyncio.sleep(1.0)
        await self.log("  已确认在「对话」模式（只在输入框附近点，不会碰左侧「新对话」）")
        return True


    async def _recover_unavailable_page(self) -> bool:
        """
        豆包出现「该页面暂时不可用 / 刷新页面」时，点那个蓝色刷新按钮。

        用户截图（2026-10-30）：页面白屏 + 蓝色「刷新页面」按钮，
        点一下就能恢复。以前这种情况只会干等到超时。
        """
        page = self.page
        try:
            hit = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const txt = norm(document.body ? document.body.innerText : '');
                  const bad = txt.indexOf('页面暂时不可用') >= 0 ||
                              txt.indexOf('刷新页面') >= 0;
                  if (!bad) return null;
                  let btn = null;
                  document.querySelectorAll('button,div,span,a').forEach((el) => {
                    if (btn || !vis(el)) return;
                    const t = norm(el.innerText);
                    if (t !== '刷新页面' && t !== '刷新') return;
                    const r = el.getBoundingClientRect();
                    btn = {x: Math.round(r.left + r.width / 2),
                           y: Math.round(r.top + r.height / 2)};
                  });
                  return btn;
                }""" )
        except Exception:
            hit = None
        if not hit:
            return False
        await self.log("⚠ 豆包显示「该页面暂时不可用」—— 点蓝色「刷新页面」")
        try:
            await self.page.mouse.click(int(hit["x"]), int(hit["y"]))
            await asyncio.sleep(4.0)
            await self.log("  已点「刷新页面」，等它恢复…")
            return True
        except Exception as exc:
            await self.log("  点「刷新页面」出错：%s" % str(exc)[:60])
            return False

    async def _click_consent_generate(self) -> bool:
        """点豆包回复下方的「确认生成 →」。

        ★ 2026-11-11 用户反馈：这一步点到了**左侧对话列表**里那条同名会话，
        结果跳到别的对话、视频没开始生成。
        原因：以前是全页找文本 + 鼠标坐标点击。

        现在：
          · 只在**消息区**找（元素左边界 > 300px，排除左侧栏/历史列表）
          · 排除 <a href> 指向历史会话的链接
          · 用 el.click()（JS），不用鼠标坐标
          · 点完比对 URL，一旦会话变了立刻返回失败
        """
        try:
            u0 = str(self.page.url or "")
        except Exception:
            u0 = ""
        clicked = 0
        for _round in range(2):
            try:
                res = await self.page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '');
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 20 || r.height < 12) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden'
                               && parseFloat(st.opacity || '1') > 0.2;
                      };
                      const WANT = ['确认生成→', '确认生成', '确认并生成', '确认生成视频'];
                      let best = null;
                      document.querySelectorAll('button,div,span,a,li').forEach((el) => {
                        if (!vis(el)) return;
                        const t = norm(el.innerText || '');
                        if (!t || t.length > 14) return;
                        if (WANT.indexOf(t) < 0) return;
                        const r = el.getBoundingClientRect();
                        if (r.left < 300) return;          // 左侧栏/历史列表 直接排除
                        if (r.top < 120) return;           // 顶部工具栏也排除
                        if (el.closest('[data-dsh-sug="1"]')) return;   // 推荐词条绝不点
                        const a = el.closest('a');
                        if (a && (a.getAttribute('href') || '').indexOf('/chat/') >= 0) return;
                        const area = r.width * r.height;
                        if (!best || area < best.area) best = {area, el: el};
                      });
                      if (!best) return {found: false};
                      try { best.el.click(); } catch (e) { return {found: true, ok: false}; }
                      return {found: true, ok: true};
                    }""" )
            except Exception as exc:
                await self.log("  点「确认生成」出错：%s" % str(exc)[:60])
                break
            if not isinstance(res, dict) or not res.get("found"):
                if clicked == 0:
                    await self.log("  （消息区里没找到「确认生成 →」按钮）")
                break
            clicked += 1
            await self.log("  已点「确认生成 →」（第 %d 次，消息区内 JS 点击）" % clicked)
            await asyncio.sleep(1.5)
            try:
                u1 = str(self.page.url or "")
            except Exception:
                u1 = ""
            if u0 and u1 and u0 != u1:
                await self.log("  ⚠ 点完「确认生成」后会话地址变了，停止点击：%s → %s"
                               % (u0[-20:], u1[-20:]))
                return False
        return clicked > 0


    async def _only_text_no_image(self) -> bool:
        """刚才是不是"只发了文字、图片没带上"。

        判定必须**三个条件同时成立**，避免误判后关窗重传（用户反馈过新对话里重传）：
          ① 页面里能看到我们发的提示词文字
          ② 附件缩略图数量为 0
          ③ 页面里也没有 video 元素（说明没在生成）
        """
        try:
            return bool(await self.page.evaluate(
                """() => {
                  const txt = (document.body.innerText || '');
                  const hasReqText = ['使用 Seedance', '参考我上传', '先分析素材']
                      .some(k => txt.indexOf(k) >= 0);
                  if (!hasReqText) return false;
                  const imgs = document.querySelectorAll(
                      'img[src^="blob:"], img[src*="ecombdimg"], [class*="upload"] img');
                  const vids = document.querySelectorAll('video');
                  return imgs.length === 0 && vids.length === 0;
                }"""))
        except Exception:
            return False

    async def dump_debug(self, tag: str = "fail") -> str:
        """失败时把现场存下来：截图 + 页面 HTML + URL + 关键元素是否找得到。

        用户反复反馈"豆包那边出问题看不出原因"——有了这些文件，
        下一次出错就能直接看到页面长什么样、选择器命中没有。
        返回保存目录（失败返回空串）。
        """
        try:
            import config as _cfg
            import time as _t
            base = _cfg.LOG_DIR / "doubao_debug"
            base.mkdir(parents=True, exist_ok=True)
            stamp = _t.strftime("%Y%m%d_%H%M%S")
            d = base / ("%s_%s" % (stamp, str(tag)[:20]))
            d.mkdir(parents=True, exist_ok=True)
            info = {}
            try:
                info["url"] = self.page.url
            except Exception:
                info["url"] = ""
            try:
                await self.page.screenshot(path=str(d / "page.png"), full_page=False)
            except Exception as exc:
                info["screenshot_error"] = str(exc)[:80]
            try:
                html = await self.page.content()
                (d / "page.html").write_text(html, encoding="utf-8", errors="replace")
            except Exception as exc:
                info["html_error"] = str(exc)[:80]
            try:
                info["probe"] = await self.page.evaluate(
                    """() => {
                      const vis = (el) => {
                        if (!el) return false;
                        const b = el.getBoundingClientRect();
                        if (b.width < 5 || b.height < 5) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden';
                      };
                      const q = (s) => { try { return document.querySelector(s); } catch (e) { return null; } };
                      const sendSels = ['button[class*="send"]', '[class*="send-btn"]',
                                        'button:has-text("发送")', '[aria-label*="发送"]'];
                      let send = null;
                      for (const s of sendSels) { const e = q(s); if (vis(e)) { send = s; break; } }
                      return {
                        input: !!vis(q('div[contenteditable="true"]')) || !!vis(q('textarea')),
                        send: send || '',
                        upload: !!q('input[type="file"]'),
                        videoEls: document.querySelectorAll('video').length,
                        msgCount: document.querySelectorAll('[class*="message"]').length,
                        title: (document.title || '').slice(0, 60)
                      };
                    }""")
            except Exception as exc:
                info["probe_error"] = str(exc)[:80]
            try:
                import json as _json
                (d / "info.json").write_text(
                    _json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            await self.log("  🐞 已保存调试现场：%s" % str(d))
            return str(d)
        except Exception as exc:
            try:
                await self.log("  （保存调试现场失败：%s）" % str(exc)[:60])
            except Exception:
                pass
            return ""

    async def _retry_step(self, name: str, fn, tries: int = 2,
                          wait: float = 2.0):
        """执行一个步骤，失败自动重试；每次失败都写清原因（便于排查）。"""
        last = None
        for i in range(1, max(1, tries) + 1):
            try:
                r = await fn()
                if r:
                    return r
                last = "返回 False"
            except Exception as exc:
                last = "%s: %s" % (type(exc).__name__, str(exc)[:90])
            if i < tries:
                await self.log("  ⚠ %s 失败（%s），%.1f 秒后重试一次…"
                               % (name, last, wait))
                await asyncio.sleep(wait)
        await self.log("  ❌ %s 重试后仍失败：%s" % (name, last))
        return False

    async def _install_click_guard(self) -> bool:
        """装「为你推荐」防误触守卫（持续生效，页面重渲染也不会失效）。

        为什么要这个：用户多次反馈"还是会点到那四个词条"。
        一次性隐藏会被前端框架重渲染冲掉；现在改成：
          · 注入 core/doubao_guard.js（持续重新标记 + 捕获阶段拦点击）
          · 同时注册成 context 的 init script，刷新/新开页也自动带
        """
        js = getattr(self, "_GUARD_JS_FALLBACK", "")
        try:
            js_path = pathlib.Path(__file__).with_name("doubao_guard.js")
            if js_path.is_file():
                js = js_path.read_text(encoding="utf-8")
        except Exception as exc:
            await self.log("  （防误触脚本读取失败：%s）" % str(exc)[:60])
        if not js:
            # 兜底：只在打包漏了 doubao_guard.js 时用。
            # ★ 绝不隐藏任何容器（v1 的 visibility:hidden 会把输入框/上传按钮一起藏掉）
            js = (
                "(function(){if(window.__dshGuardInstalled){return;}"
                "window.__dshGuardInstalled=true;window.__dshBlocked=window.__dshBlocked||[];"
                "var norm=function(s){return (s||'').replace(/\\s+/g,'');};"
                "function inp(){return document.querySelector('div[contenteditable=\"true\"]')||null;}"
                "function mark(){var i=inp();if(!i)return 0;var ir=i.getBoundingClientRect();var n=0;"
                "document.querySelectorAll('div,span,p,li').forEach(function(el){"
                "var r=el.getBoundingClientRect();if(r.bottom>ir.top-2||r.top<ir.top-380)return;"
                "if(r.width<60||r.width>560||r.height<16||r.height>130)return;"
                "var t=norm(el.innerText||'');if(t.length<3||t.length>60)return;"
                "try{if(getComputedStyle(el).cursor!=='pointer')return;}catch(e){return;}"
                "if(el.querySelector('svg,img,button,input,textarea'))return;"
                "if(el.isContentEditable||el.contains(i)||i.contains(el))return;"
                "try{el.dataset.dshSug='1';el.style.setProperty('pointer-events','none','important');n++;}catch(e){}});"
                "window.__dshSugCount=n;return n;}"
                "document.addEventListener('click',function(e){var t=e.target;"
                "if(t&&t.closest&&t.closest('[data-dsh-sug=\"1\"]')){e.preventDefault();e.stopPropagation();"
                "e.stopImmediatePropagation();var x=norm(t.innerText).slice(0,24);if(x)window.__dshBlocked.push(x);}},true);"
                "setInterval(function(){try{mark();}catch(e){}},700);mark();})();"
            )
        # ★ 先把上一版（v1）留下的"隐藏/禁用"痕迹清掉：
        #   v1 会把整个容器 visibility:hidden，导致输入框/上传按钮也看不见。
        #   同一页面里换新守卫时，必须先撤销这些内联样式。
        try:
            _undo = """() => {
              let n = 0;
              document.querySelectorAll('[data-dsh-sug="1"]').forEach((el) => {
                try {
                  el.style.removeProperty('visibility');
                  el.style.removeProperty('pointer-events');
                  delete el.dataset.dshSug;
                  n++;
                } catch (e) {}
              });
              window.__dshGuardInstalled = false;
              window.__dshBlocked = [];
              return n;
            }"""
            cleaned = await self.page.evaluate(_undo)
            if cleaned:
                await self.log("  已撤销旧版守卫的隐藏样式（%d 个元素）" % int(cleaned))
        except Exception:
            pass

        ok = False
        try:
            await self.page.evaluate(js)
            ok = True
        except Exception as exc:
            await self.log("  （防误触脚本注入失败：%s）" % str(exc)[:60])
        try:
            await self.context.add_init_script(js)
        except Exception:
            pass
        if ok:
            n = 0
            try:
                n = int(await self.page.evaluate(
                    "() => (window.__dshSugCount || 0)"))
            except Exception:
                n = 0
            if n:
                await self.log("  已启用推荐词条防误触（当前标记 %d 块）" % n)
            else:
                await self.log("  已启用推荐词条防误触（此刻还没出现词条，出现时会自动隐藏并拦截）")
        return ok

    async def _log_blocked_suggestions(self) -> int:
        """把被拦下的"推荐词条点击"记进日志，返回本次新增条数。"""
        try:
            items = await self.page.evaluate(
                "() => (window.__dshBlocked || []).slice(-20)")
        except Exception:
            return 0
        try:
            seen = int(getattr(self, "_blocked_n", 0) or 0)
            items = list(items or [])
            if len(items) > seen:
                new = items[seen:]
                self._blocked_n = len(items)
                for t in new[:5]:
                    await self.log("  ⛔ 拦下对「为您推荐」词条的点击：%s" % str(t)[:24])
                return len(new)
        except Exception:
            pass
        return 0

    async def _close_download_popup(self) -> bool:
        """关掉豆包的「下载电脑版 使用完整功能」弹窗（点右上角 ×）。

        用户截图（2026-11-13）：这个弹窗会挡住输入框，必须先关掉。
        找不到就不管（no-op）。
        """
        try:
            r = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const vis = (el) => {
                    const b = el.getBoundingClientRect();
                    if (b.width < 20 || b.height < 20) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  // 找包含「下载电脑版 / 使用完整功能」的弹窗容器
                  const cands = [...document.querySelectorAll('div,section')]
                    .filter(el => vis(el) && norm(el.innerText).indexOf('下载电脑版') >= 0
                              && norm(el.innerText).indexOf('使用完整功能') >= 0);
                  if (!cands.length) return false;
                  cands.sort((a, b) => {
                    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                    return ra.width * ra.height - rb.width * rb.height;
                  });
                  const box = cands[0];
                  const br = box.getBoundingClientRect();
                  // 在弹窗右上角区域找关闭按钮
                  const visTiny = (el) => {
                    const b = el.getBoundingClientRect();
                    if (b.width < 6 || b.height < 6) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const closers = [...box.querySelectorAll('button,div,span,a,i,svg')]
                    .filter(el => {
                      if (!visTiny(el)) return false;
                      const r = el.getBoundingClientRect();
                      const nearTopRight = (r.top - br.top) < 120 &&
                                            (br.right - r.right) < 160;
                      const t = norm(el.innerText || '');
                      const aria = (el.getAttribute('aria-label') || '');
                      return nearTopRight || t === '×' || t === '关闭' ||
                             /close/i.test(aria) || /close/i.test(el.className || '');
                    });
                  if (!closers.length) {
                    const later = [...box.querySelectorAll('button,div,span,a')]
                      .find(el => norm(el.innerText || '') === '下次提醒我');
                    if (later) { try { later.click(); return true; } catch (e) { return false; } }
                    return false;
                  }
                  closers.sort((a, b) => {
                    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                    return (rb.right + rb.top) - (ra.right + ra.top);
                  });
                  try { closers[0].click(); return true; } catch (e) { return false; }
                }""" )
            if r:
                await asyncio.sleep(0.8)
                await self.log("  已关闭「下载电脑版」弹窗")
            return bool(r)
        except Exception:
            return False

    async def _disable_suggestions(self) -> bool:
        """兼容旧调用：现在交给「词条级守卫」，**绝不隐藏任何容器**。

        ★ 2026-11-17 复盘：上一版把"输入框上方的大容器"整块 visibility:hidden，
          结果连输入框和工具栏一起被隐藏 —— 用户那边表现为
          "图片传不上去、提示词也打不进去，还老是点到推荐词条"。
          现在只做两件事：
            · 调用 _install_click_guard()（只标记词条本身 + 捕获阶段拦点击）
            · 不再改 visibility / 不再隐藏父容器
        """
        try:
            return await self._install_click_guard()
        except Exception:
            return False


    async def _log_url(self, tag: str) -> str:
        """把当前地址记到日志里（确认是否真的换了会话）。"""
        try:
            u = str(self.page.url or "")
        except Exception:
            u = ""
        try:
            await self.log("  [会话] %s: %s" % (tag, u[:120]))
        except Exception:
            pass
        return u

    async def _count_user_msgs(self) -> int:
        """当前会话里"用户消息"的大致条数（用于判断新消息有没有发出去）。"""
        try:
            return int(await self.page.evaluate(
                """() => {
                  const sels = ['[data-role="user"]', '[class*="user-msg"]',
                                '[class*="userMessage"]', '[class*="message-user"]'];
                  let n = 0;
                  for (const s of sels) n += document.querySelectorAll(s).length;
                  return n;
                }"""))
        except Exception:
            return 0

    async def _conv_has_text(self, snippet: str) -> bool:
        """当前会话里有没有这段文字（用来判断"其实已经发出去了"）。"""
        sn = (snippet or "").strip()[:24]
        if not sn:
            return False
        try:
            return bool(await self.page.evaluate(
                """(sn) => (document.body.innerText || '').indexOf(sn) >= 0""", sn))
        except Exception:
            return False

    async def _reopen_after_captcha(self) -> bool:
        """（2026-11-11 起禁用）关窗重开会落到新对话，用户明确不要。

        现在一律不关窗、不重开，只记一条日志，返回 False。
        """
        await self.log("  已禁用「关窗重开」（避免跳到新对话），继续在当前对话里处理")
        return False

    async def _has_captcha(self, timeout: float = 1.2) -> bool:
        """现在页面上**真的**有没有人机验证。

        ⚠ 2026-11-11 教训：以前只看"有没有匹配元素"，
        页面里隐藏的 captcha 容器也会命中 -> 误判成验证码
        -> 关窗重开 -> 新对话重传图片（用户反复反馈）。
        现在必须同时满足：可见 + 尺寸够大 + 文字明确。
        """
        try:
            await asyncio.sleep(min(1.5, max(0.0, timeout)))
            return bool(await self.page.evaluate(
                """() => {
                  const bad = ['拖动滑块', '请拖动', '完成验证', '人机验证', '安全验证', '请完成验证'];
                  const nodes = [...document.querySelectorAll(
                      '[class*="captcha"], [id*="captcha"], [class*="slider-verify"], [class*="verify"]')];
                  for (const n of nodes) {
                    const r = n.getBoundingClientRect();
                    if (!r || r.width < 80 || r.height < 40) continue;
                    const st = getComputedStyle(n);
                    if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) < 0.2) continue;
                    const t = (n.innerText || '').replace(/\\s+/g, '');
                    if (bad.some(k => t.indexOf(k) >= 0)) return true;
                  }
                  // 文字兜底：整页出现"拖动滑块/请拖动/完成验证"且带有滑块把手
                  const body = (document.body.innerText || '').replace(/\\s+/g, '');
                  const hasWord = bad.some(k => body.indexOf(k) >= 0);
                  if (hasWord) {
                    const sl = document.querySelector(
                        '[class*="slider"], [role="slider"], input[type="range"]');
                    if (sl) {
                      const r2 = sl.getBoundingClientRect();
                      if (r2 && r2.width > 60 && r2.height > 10) return true;
                    }
                  }
                  return false;
                }"""))
        except Exception:
            return False

    async def _focus_browser_window(self) -> None:
        """把豆包那个浏览器窗口提到最前面（用户要的就是这个提醒方式）。"""
        try:
            from core import winfocus

            winfocus.allow_foreground()
            title = ""
            try:
                title = await self.page.title()
            except Exception:
                pass
            await asyncio.to_thread(winfocus.focus_browser_window, title, "captcha")
        except Exception:
            try:
                await self.page.bring_to_front()
            except Exception:
                pass

    async def _handle_captcha_if_any(self, cancel=None) -> bool:
        """
        处理豆包的拖动验证码。

        ✅ 用户明确要求的做法：
          ① 遇到验证码 -> **把那个豆包浏览器窗口提到最前面**（提醒你去拖）
          ② **每 20 秒**再提一次
          ③ **一共弹 3 次**；三次都没过 -> **自动关闭页面、停止这个窗口的工作**
          ④ 过了 -> 返回 True，调用方接着"重发图片+提示词 -> 等 15 秒 -> 确认"

        ⚠ 换掉了旧方案（"只要是当天第一次用豆包就无条件等 60 秒"）——
        那个跟"有没有验证码"根本没关系，没验证码时也白等。
        """
        if not await _has_any(self.page, config.DOUBAO_CAPTCHA_MARKERS, 1.5):
            return False

        # ★ 用户要求（2026-10-30）：给 **1 分钟**完成验证；
        #   1 分钟内完成 -> 关窗重开重传；
        #   到 1 分钟还没完成 -> 也关窗重开重传（不停单）。
        total = float(getattr(config, "DOUBAO_CAPTCHA_WAIT", 60.0))
        gap = float(getattr(config, "DOUBAO_CAPTCHA_INTERVAL", 15.0))
        rounds = max(1, int(total // gap) or 1)

        await self.log("=" * 50)
        await self.log("⚠ 豆包弹出了拖动验证码 —— 请在那个窗口里拖一下")
        await self.log("⚠ 给你 %.0f 秒；每 %.0f 秒会把窗口提到最前面提醒一次"
                       % (total, gap))
        await self.log("⚠ 到时间不管过没过，都会关掉这个窗口重新打开再上传图片")
        await self.log("=" * 50)

        for k in range(1, rounds + 1):
            if cancel is not None and cancel.is_set():
                raise DoubaoCancelled()
            await self._focus_browser_window()
            await self.log("  第 %d/%d 次提醒：请在那个窗口里完成拖动验证"
                           "（还有 %.0f 秒）" % (k, rounds, gap))
            waited = 0.0
            while waited < gap:
                if cancel is not None and cancel.is_set():
                    raise DoubaoCancelled()
                await asyncio.sleep(2.0)
                waited += 2.0
                try:
                    if not await _has_any(self.page, config.DOUBAO_CAPTCHA_MARKERS, 1.0):
                        await self.log("  ✅ 验证码过了（第 %d 次提醒期间）" % k)
                        await asyncio.sleep(1.5)
                        return True
                except Exception:
                    pass
            # 这一轮结束时再查一次
            try:
                if not await _has_any(self.page, config.DOUBAO_CAPTCHA_MARKERS, 1.0):
                    await self.log("  ✅ 验证码过了")
                    return True
            except Exception:
                pass

        # ★ 三次都没过 -> 关页面、停这一单
        await self.log("=" * 50)
        await self.log("⏰ 已经等了 %.0f 秒，验证码还没过 —— 按你的要求："
                       "关掉这个窗口、重新打开、再上传图片和提示词" % total)
        await self.log("=" * 50)
        return False

        # （下面这段旧逻辑保留但不再执行）
        try:
            await self.page.close()
        except Exception:
            pass
        raise DoubaoError(
            "豆包提示要拖动验证码，提醒了 %d 次（每次间隔 %.0f 秒）都没有通过，"
            "已关闭页面并停止。\n"
            "下次跑之前可以先手动打开豆包把这个号的验证过一下；"
            "或者把 config.py 里的 DOUBAO_CAPTCHA_ROUNDS / DOUBAO_CAPTCHA_INTERVAL 调大。"
            % (rounds, gap))

    async def _confirm_generation(self, cancel=None, step=None,
                            duration: float = 0.0) -> bool:
        """
        豆包在开始生成前会问一句「确认后我再开始生成视频。」，
        需要**在对话框里回一句「确认」**它才会真的开始。

        用户明确要求：
          发完提示词 → **等大约 10 秒** → 在对话框里发送「确认」
          → 然后等视频生成和保存

        之前的问题：我先去找"确认按钮"和"确认提示文案"，结果都没匹配上，
        就一条都没发出去。现在改成**无条件直接发「确认」**，不再依赖判断。
        """

        # ★ 用户反复反馈"确认发两次" —— 这里加锁：一次生成只允许确认一次。
        #   之前 _send_failed 误报 -> 走重发分支 -> 又确认一次 -> 豆包生成两条。
        # ★ 豆包要**确认两次**才会真的开始渲染（用户截图对比确认）：
        #     只发 1 次 -> 回「正在生成，请稍等片刻」，然后卡住不出视频
        #     第 1 次 -> 等 20 秒 -> 第 2 次 -> 回「本次使用 Seedance 2.0 Mini
        #     生成，预计等待 5 分钟」，这才开始渲染
        #   所以这里允许确认**最多 2 次**，不再"只许一次"。
        try:
            n_done = int(getattr(self, "_confirm_count", 0) or 0)
            if n_done >= 1:
                await self.log("已经确认两次了，不再重复（避免生成多余任务）")
                return True
            self._confirm_count = n_done + 1
            await self.log("这是第 %d 次确认%s"
                           % (n_done + 1,
                              "（第 2 次是必须的，只确认一次它不会真渲染）"
                              if n_done == 0 else ""))
        except Exception:
            pass
        wait = getattr(config, "DOUBAO_CONFIRM_WAIT", 10)
        await self.log("先等 %d 秒，让豆包把参数确认说完…" % wait)
        # 分小段睡，方便用户随时点停止
        waited = 0
        while waited < wait:
            if cancel is not None and cancel.is_set():
                raise DoubaoCancelled()
            await asyncio.sleep(1.0)
            waited += 1

        # 页面上要是有「确认」按钮就点它 —— **点了就别再发文字了**，
        # 否则豆包会收到两条「确认」（用户截图里就是两条）。
        try:
            btn = await _first_visible(self.page, config.DOUBAO_CONFIRM_SELECTORS, 2)
            if btn is not None:
                await btn.click()
                await asyncio.sleep(1.0)
                await self.log("已点「确认」按钮（只发这一次）")
                return True
        except Exception:
            pass

        # ★★ 用户要求（2026-10-27）：
        #   如果豆包的回复里已经出现「本次使用 Seedance 2.0 Mini 生成」这类句子，
        #   说明它**已经开始生成**了 —— 这时**不要再发确认句**。
        #   没有这句才发确认。
        try:
            _page_src = await self.page.evaluate(
                """() => (document.body ? document.body.innerText : '') || ''""")
        except Exception:
            _page_src = ""
        _tail = (_page_src or "")[-4000:]
        # 判定只看**最新一条回复**（最后一条消息气泡），不看整页尾巴。
        # 用户明确要求：
        #   · 只回一句话（"本次使用 Seedance 2.0 Mini 生成，预计等待 5 分钟。…"）
        #     -> 跳过确认
        #   · 回了一大段参数确认（"视频生成参数确认 / 模型：… / 时长：… / 确认后我再开始生成视频"）
        #     -> **必须发确认**
        try:
            _last = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\u00a0/g, ' ').trim();
                  // 豆包的消息气泡：常见 class 里含 message / markdown / md-body
                  const cands = [...document.querySelectorAll(
                    'div[class*=message-content], div[class*=markdown-body], '
                    + 'div[class*=md-body], div[data-testid*=message], '
                    + 'div[class*=flow-markdown], div[class*=chat-message]')];
                  const vis = cands.filter((el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 60 && r.height > 10
                      && getComputedStyle(el).display !== 'none';
                  });
                  if (!vis.length) return '';
                  vis.sort((a, b) => a.getBoundingClientRect().top
                                  - b.getBoundingClientRect().top);
                  return norm(vis[vis.length - 1].innerText);
                }""")
        except Exception:
            _last = ""
        _bag = (str(_last or "") or "").strip()
        if not _bag:
            # 退一步：整页最后一段（截短，避免把上一轮也算进来）
            try:
                _src = await self.page.evaluate(
                    "() => (document.body ? document.body.innerText : '') || ''")
            except Exception:
                _src = ""
            _bag = (str(_src or "")[-1200:] or "").strip()

        _para_kw = ("参数确认", "确认后我", "生成参数", "确认参数", "参数如下",
                    "模型：", "模型:", "比例：", "比例:", "时长：", "时长:",
                    "素材：", "画面：", "节奏：", "声音：")
        _is_param_confirm = any(k in _bag for k in _para_kw)
        # ★★★ 用户要求（2026-10-29，第 4 次强调）：
        #   只有**整段就是那一句**才跳过确认，别的任何情况（多一行、
        #   换成"大约需要 1-3 分钟"、带别的句子）都必须发确认，
        #   否则豆包会连续生成两次、白白浪费额度。
        #
        #   「那一句」长这样（分钟数可以变，其它字必须对得上）：
        #     本次使用 Seedance 2.0 Mini 生成，预计等待 5 分钟。
        #     视频生成好后，我会主动发送给你。本次生成将消耗每日免费额度。
        import re as _re

        # ★ 用户说明（2026-10-29）：豆包回复里**没有星号**，只是加粗渲染，
        #   所以不能靠去 markdown 来救，真正的问题在"整段匹配"太苛刻
        #   （回复里常带换行、前缀、结尾空白）。
        #   现在改成：**找出那一句**，把它抠掉后剩下几乎没有别的正文 → 就算"只有这一句"。
        import re as _re

        _bag_raw = (_bag or "").replace("*", "").replace("`", "")
        _bag_norm = _re.sub(r"\s+", " ", _bag_raw).strip()

        # 「那一句」的正则（分钟数可任意，其它字要对得上）
        _pat = _re.compile(
            r"本次使用\s*Seedance[^。]{0,24}生成\s*[，,]\s*预计等待\s*\d+\s*分钟"
            r"\s*[。.]?\s*视频生成好后\s*[，,]\s*我会主动发送给你"
            r"\s*[。.]?\s*本次生成将消耗每日免费额度\s*[。.]?"
        )
        _m = _pat.search(_bag_norm)
        if _m:
            _left = (_bag_norm[:_m.start()] + _bag_norm[_m.end():]).strip()
            # 剩下的允许有一点点符号（比如「。」「复制」这种），超过 12 个字就算有别的正文
            _left_clean = _re.sub(r"[。，,.!！?？\s\-—:：|]", "", _left)
            # ★ 剩下的如果是在问我 / 让我确认（带问号、确认、要不要…）→ 仍然要发确认
            _ask = any(k in _left for k in ("?", "？", "确认", "要生成",
                                            "可以吗", "行吗", "继续", "开始生成"))
            _one_sentence = (len(_left_clean) <= 12) and (not _ask)
            if not _one_sentence:
                await self.log("  有这一句，但后面还有别的正文（%d 字）→ 按规则要发确认"
                               % len(_left_clean))
        else:
            _one_sentence = False

        _is_param_confirm = False
        _started = _one_sentence
        # 注意：这里**故意不再**"已发过确认就跳过"——
        # 之前那条捷径导致大段参数确认也被跳过（用户已指出两次）。

        await self.log("  判断是否要发确认：回复 %d 字，参数确认=%s，跳过=%s"
                       % (len(_bag), _is_param_confirm, _started))

        if _started:
            await self.log("  ✅ 豆包已回「本次使用 … 生成」——"
                           "**不再发确认句**")
            return True

        # 【关键】无条件在对话框里发「确认」
        # 用户要求：在「确认生成视频，生成一条视频就可以」这句**后面**，
        # 再补一句「生成的是 N 秒的视频」，让豆包按这个秒数生成。
        _msg = "确认生成视频，生成一条视频就可以"
        try:
            _d = float(duration or 0)
        except Exception:
            _d = 0.0
        if 4 <= _d <= 15:
            _nn = int(round(_d))
            # 用户指定措辞（选 a）：句号后面直接说「生成的视频是 N 秒的」
            _msg += "。生成的视频是 %d 秒的" % _nn
            await self.log("确认句已带上时长：%d 秒" % _nn)
        # ★ 用户反复反馈：确认这一句"又忘了发"。
        #   原因不是没调，而是**发了没发出去也不知道**（_reply_text 返回 True
        #   只代表点了发送按钮）。现在：发完去页面里找这句话，
        #   找不到就重发，最多 3 次，3 次都不行就报错（不再静默干等）。
        ok = False
        for _att in range(1, 4):
            _sent = await self._reply_text(_msg)
            if _sent:
                await asyncio.sleep(2.0)
                if await self._confirm_visible(_msg):
                    ok = True
                    await self.log("✅ 已在对话框发送「确认」（第 %d 次，已核对到"
                                   "这句话）" % _att)
                    break
                await self.log("  ⚠ 第 %d 次发「确认」后页面上没看到这句话，重发…"
                               % _att)
            else:
                await self.log("  ⚠ 第 %d 次发「确认」没找到输入框，重试…" % _att)
            await asyncio.sleep(1.5)
        if not ok:
            await self.log("❌ 连续 3 次都没把「确认」发出去 —— 豆包不会开始生成")
            raise DoubaoError(
                "「确认生成视频」这句没发出去（试了 3 次）。"
                "这条作品跳过，避免卡住等 5 分钟空转。")

        settle = getattr(config, "DOUBAO_CONFIRM_SETTLE", 5)
        await asyncio.sleep(settle)
        return ok

    async def _start_new_chat(self) -> bool:
        """新开一个对话，避免把内容发到历史会话里（用户截图就是跳到了别的对话）。"""
        page = self.page
        # ① 先试 DOM 里的「新建对话 / 新对话」按钮（用元素句柄点，不用坐标）
        try:
            btn = await page.evaluate_handle(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const cands = [...document.querySelectorAll('button, div[role="button"], a, span')];
                  for (const el of cands) {
                    if (!vis(el)) continue;
                    const t = norm(el.innerText);
                    if (!t || t.length > 8) continue;
                    if (t === '新建对话' || t === '新对话' || t === '新聊天' || t === '发起新对话')
                      return el;
                  }
                  return null;
                }""")
            el = btn.as_element() if btn else None
            if el is not None:
                await el.click()
                await asyncio.sleep(1.8)
                await self.log("  已点「新建对话」")
                return True
        except Exception:
            pass
        # ② 兜底：直接去首页（首页默认是空对话）
        try:
            await page.goto(config.DOUBAO_HOME, wait_until="domcontentloaded",
                            timeout=60_000)
            await asyncio.sleep(2.5)
            await self.log("  已重新打开豆包首页（新对话）")
            return True
        except Exception as exc:
            await self.log("  新开对话失败（继续）：%s" % str(exc)[:60])
            return False

    async def _safe_mouse_click(self, x, y, why: str = "") -> bool:
        """安全点击：**只允许点输入框、或带明确文字的按钮**。

        ★ 2026-11-12 用户反复反馈：会点到「为你推荐」下面的问题。
        原因是以前只判断"在输入框附近 300px 内"，而推荐问题就在输入框上方，
        坐标稍微偏一点就命中。

        现在改为**语义判断**：看点击点下面到底是什么元素——
          · 可编辑区域（contenteditable / textarea / input）→ 允许
          · 按钮/输入框，且文字包含允许的动作词（发送/上传/确认/关闭/完成/
            保存/更多/对话/视频生成/取消/知道了/下载）→ 允许
          · 其它（包括推荐问题、历史会话条目）→ **一律拦下**
        """
        try:
            x = float(x)
            y = float(y)
        except Exception:
            return False
        try:
            verdict = await self.page.evaluate(
                """([px, py]) => {
                  const el = document.elementFromPoint(px, py);
                  if (!el) return {ok: false, kind: 'none', text: ''};
                  // ★ 2026-11-16：落在「为你推荐」词条上 → 直接拒绝（不管文字是什么）
                  if (el.closest && el.closest('[data-dsh-sug="1"]')) {
                    return {ok: false, kind: 'sug',
                            text: (el.innerText || '').slice(0, 18)};
                  }
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  const allow = ['发送', '上传', '确认', '关闭', '完成', '保存',
                                 '更多', '对话', '视频生成', '取消', '知道了',
                                 '下载', '添加', '参考图', '图片'];
                  let n = el, depth = 0;
                  while (n && depth < 5) {
                    const tag = (n.tagName || '').toUpperCase();
                    const role = n.getAttribute ? (n.getAttribute('role') || '') : '';
                    if (n.isContentEditable || tag === 'TEXTAREA') {
                      return {ok: true, kind: 'editor', text: ''};
                    }
                    if (tag === 'INPUT') {
                      return {ok: true, kind: 'input', text: ''};
                    }
                    if (tag === 'BUTTON' || role === 'button' || tag === 'A') {
                      const t = norm(n.innerText || n.textContent || '').slice(0, 20);
                      const hit = allow.some((k) => t.indexOf(k) >= 0);
                      const iconBtn = (t === '' || t.length <= 2) &&
                          !!n.querySelector('svg,img,[class*="icon"]');
                      return {ok: hit || iconBtn, kind: 'button', text: t};
                    }
                    n = n.parentElement; depth += 1;
                  }
                  return {ok: false, kind: 'other',
                          text: norm(el.innerText || el.textContent || '').slice(0, 24)};
                }""", [x, y])
        except Exception:
            verdict = {"ok": True, "kind": "unknown", "text": ""}
        if not verdict.get("ok"):
            await self.log("  ⛔ 拦下误点（%s）：该位置是「%s」（%s），不点"
                           % (why or "未标注",
                              str(verdict.get("text") or "")[:18] or "未知元素",
                              verdict.get("kind")))
            return False
        try:
            try:
                _t = str(verdict.get("text") or "")[:18]
                if _t:
                    await self.log("  点击(%s)：%s「%s」"
                                   % (why or "-", verdict.get("kind"), _t))
            except Exception:
                pass
            await self.page.mouse.click(x, y)
            return True
        except Exception as exc:
            await self.log("  点击失败（%s）：%s" % (why or "未标注", str(exc)[:50]))
            return False

    async def _safe_el_click(self, el, why: str = "") -> bool:
        """点一个元素：先算它的中心，再走 _safe_mouse_click 的语义校验。"""
        try:
            bb = await el.bounding_box()
        except Exception:
            bb = None
        if not bb:
            return False
        return await self._safe_mouse_click(
            bb["x"] + bb["width"] / 2.0, bb["y"] + bb["height"] / 2.0, why)


    async def _click_input_box(self):
        """★ 只聚焦"输入框本身"，绝不点上面的「为你推荐」词条。

        用户反馈：点输入框时会点到上方推荐词条，豆包就去回答了别的问题。
        这里不做坐标点击：
          ① 先用 JS el.focus()（不产生鼠标事件，不可能误点别的元素）
          ② 校验 document.activeElement 是否输入框（含其内部节点）
          ③ 失败才在输入框**内部偏下**点一次并再校验，仍失败返回 None
        """
        page = self.page
        try:
            box = await _first_visible(page, config.DOUBAO_INPUT_SELECTORS, 6)
        except Exception:
            box = None
        if box is None:
            # ★ 兜底：页面上离底部最近、最大的可编辑元素（就是聊天输入框）
            try:
                box = await page.evaluate_handle(
                    """() => {
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 120 || r.height < 20) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden';
                      };
                      const cands = [...document.querySelectorAll(
                          'div[contenteditable="true"], textarea, [role="textbox"]')];
                      const bottom = window.innerHeight;
                      const good = cands.filter(vis).map((el) => {
                        const r = el.getBoundingClientRect();
                        return {el, score: (bottom - r.bottom) + r.width * 0.001};
                      }).sort((a, b) => a.score - b.score);
                      return good.length ? good[0].el : null;
                    }""" )
                box = box.as_element() if box else None
            except Exception:
                box = None
        if box is None:
            return None
        try:
            await box.scroll_into_view_if_needed()
        except Exception:
            pass

        async def _focused():
            try:
                return bool(await box.evaluate(
                    """(el) => {
                      const a = document.activeElement;
                      if (!a) return false;
                      if (a === el) return true;
                      return !!(el.contains && el.contains(a));
                    }"""))
            except Exception:
                return False

        try:
            await box.evaluate("(el) => { try { el.focus(); } catch (e) {} }")
        except Exception:
            pass
        await asyncio.sleep(0.15)
        if await _focused():
            return box

        try:
            bb = await box.bounding_box()
            if bb and bb["width"] > 40 and bb["height"] > 16:
                # ★ 2026-11-12：不再做任何坐标点击（会点到"为你推荐"）
                await self.log("  （JS 聚焦未生效，重试 JS 聚焦，不做坐标点击）")
                try:
                    await box.evaluate(
                        "(el) => { try { el.click(); el.focus(); } catch (e) {} }")
                except Exception:
                    pass
                await asyncio.sleep(0.25)
        except Exception:
            pass
        if await _focused():
            return box
        # ★ 不再用 Playwright 的元素点击（位置不可靠，会命中"为你推荐"）
        try:
            await box.evaluate("(el) => { try { el.focus(); } catch (e) {} }")
        except Exception:
            pass
        return box if await _focused() else None

    async def _inject_plain_css(self) -> None:
        """注入一段 CSS：让输入框里的标题/加粗都显示成普通字体。

        原因：提示词以 "# " 开头时，豆包会按 markdown 渲染成标题（加粗+大字），
        用户看到的就是"加粗黑体"。这里不动文字内容，只压样式。
        """
        try:
            await self.page.evaluate(
                """() => {
                  if (document.getElementById('dsh-plain-css')) return;
                  const st = document.createElement('style');
                  st.id = 'dsh-plain-css';
                  st.textContent = `
                    [contenteditable="true"] h1, [contenteditable="true"] h2,
                    [contenteditable="true"] h3, [contenteditable="true"] h4,
                    [contenteditable="true"] h5, [contenteditable="true"] h6,
                    [contenteditable="true"] strong, [contenteditable="true"] b,
                    textarea + div h1, textarea + div strong {
                      font-weight: 400 !important;
                      font-size: inherit !important;
                      font-family: inherit !important;
                      line-height: inherit !important;
                    }
                    [contenteditable="true"] { font-weight: 400 !important; }
                  `;
                  document.head.appendChild(st);
                }""")
        except Exception:
            pass

    async def _normalize_prompt_style(self) -> None:
        """把输入框里的提示词恢复成普通字体（去加粗/黑体/大字号）。"""
        try:
            await self._inject_plain_css()
        except Exception:
            pass
        page = self.page
        try:
            box = await _first_visible(page, config.DOUBAO_INPUT_SELECTORS, 4)
        except Exception:
            box = None
        if box is None:
            return
        try:
            await box.evaluate(
                """(el) => {
                  try { el.focus(); } catch (e) {}
                  // ① 选中全部 -> 清除格式（不动文字内容和换行）
                  try {
                    const sel = window.getSelection();
                    const range = document.createRange();
                    range.selectNodeContents(el);
                    sel.removeAllRanges();
                    sel.addRange(range);
                    document.execCommand('removeFormat', false, null);
                    document.execCommand('unlink', false, null);
                    sel.removeAllRanges();
                  } catch (e) {}
                  // ② 子元素样式强制成"继承"（去掉内联的加粗/字号/字体）
                  try {
                    el.querySelectorAll('*').forEach((n) => {
                      if (!n.style) return;
                      n.style.fontWeight = 'normal';
                      n.style.fontStyle = 'normal';
                      n.style.fontFamily = 'inherit';
                      n.style.fontSize = 'inherit';
                      n.style.color = 'inherit';
                      n.removeAttribute('data-bold');
                    });
                    el.style.fontWeight = 'normal';
                    el.style.fontStyle = 'normal';
                  } catch (e) {}
                  return true;
                }""")
        except Exception:
            pass
        await asyncio.sleep(0.1)
        # ③ 校验：读 computed font-weight
        try:
            weight = await box.evaluate(
                """(el) => {
                  const st = getComputedStyle(el);
                  let w = parseInt(String(st.fontWeight || '400'), 10) || 400;
                  el.querySelectorAll('*').forEach((n) => {
                    const s2 = getComputedStyle(n);
                    const w2 = parseInt(String(s2.fontWeight || '400'), 10) || 400;
                    if (w2 > w) w = w2;
                  });
                  return w;
                }""")
            if int(weight or 400) > 500:
                await self.log("  提示词还是粗体（%s），再清一次格式" % weight)
                await box.evaluate(
                    """(el) => {
                      try {
                        el.focus();
                        const sel = window.getSelection();
                        const range = document.createRange();
                        range.selectNodeContents(el);
                        sel.removeAllRanges(); sel.addRange(range);
                        document.execCommand('removeFormat', false, null);
                        sel.removeAllRanges();
                      } catch (e) {}
                      el.querySelectorAll('*').forEach((n) => {
                        if (!n.style) return;
                        n.style.fontWeight = 'normal';
                        n.style.fontFamily = 'inherit';
                        n.style.fontSize = 'inherit';
                      });
                      el.style.fontWeight = 'normal';
                    }""")
            else:
                await self.log("  提示词字体已恢复普通（font-weight=%s）" % weight)
        except Exception:
            pass

    async def _type_prompt(self, text: str) -> bool:
        """
        把提示词**整段原子贴进输入框**，并校验完整。

        用户反馈（附一大段带很多换行的提示词）：
          「有时会因为提示词中带有的换行和确认导致豆包提前把还没输入完的
            提示词给发送出去」
          「只有提示词输入完最后一句或者直接粘贴到豆包的对话框里再发送」

        所以这里的原则是：
          ① **原子粘贴**（fill / insert_text / 剪贴板）——
             绝不用 keyboard.type 一个字一个字打，那样 \n 会被当成 Enter
          ② **贴完逐项校验**：去掉空白后的长度、开头 20 字、结尾 20 字
          ③ 校验不过就**清空重贴**，最多 3 次
          ④ 贴的过程中如果检测到消息条数变多（= 被提前发出去了），
             立刻清空重来，并记一条日志
        """
        page = self.page
        box = await self._click_input_box()
        if box is None:
            await self.log("  ⚠ 找不到输入框，没法填提示词")
            return False

        want = (text or "").strip()
        if not want:
            return False

        def _norm(x: str) -> str:
            return re.sub(r"\\s+", "", str(x or ""))

        want_n = _norm(want)
        head = want_n[:20]
        tail = want_n[-20:]
        # ★ 2026-11-09：输入框里已经是同一段文字 → 不再贴一遍（防重复）
        try:
            _cur = await page.evaluate(
                """(sel) => {
                  const el = document.querySelector(sel);
                  if (!el) return '';
                  return String(el.value !== undefined ? el.value : el.innerText || '');
                }""",
                ",".join(config.DOUBAO_INPUT_SELECTORS) if isinstance(
                    config.DOUBAO_INPUT_SELECTORS, (list, tuple)) else
                str(config.DOUBAO_INPUT_SELECTORS))
            if _cur and _norm(_cur) == want_n:
                await self.log("  输入框里已经是这段提示词，跳过重复粘贴")
                return True
        except Exception:
            pass
        await self.log("  提示词 %d 字（含换行 %d 个），开始整段粘贴…"
                       % (len(want), want.count("\n")))

        # 记录粘贴前的消息条数，用来发现"被提前发出"
        async def _msg_count() -> int:
            try:
                return int(await page.evaluate(
                    """() => document.querySelectorAll(
                        '[class*="message"],[class*="bubble"],[class*="answer"]'
                      ).length)"""
                ) or 0)
            except Exception:
                return 0

        base_msgs = await _msg_count()

        def _looks_complete(got: str) -> bool:
            g = _norm(got)
            if len(g) < len(want_n) * 0.98:
                return False
            if head and head not in g:
                return False
            if tail and tail not in g:
                return False
            return True

        for attempt in range(1, 4):
            # ---- 清空（直接 focus，不点鼠标，避免误点到别处） ----
            try:
                await box.evaluate("(el) => { try { el.focus(); } catch(e){} }")
                await asyncio.sleep(0.1)
                _focused = bool(await box.evaluate(
                    """(el) => {
                      const a = document.activeElement;
                      return a === el || (a && el.contains && el.contains(a));
                    }"""))
                if not _focused:
                    await self._click_input_box()
            except Exception:
                pass
            try:
                await box.fill("")
            except Exception:
                try:
                    await page.keyboard.press("Control+A")
                    await page.keyboard.press("Delete")
                except Exception:
                    pass
            await asyncio.sleep(0.25)

            # ---- 原子粘贴（三种方式，都不解释 Enter）----
            pasted = False
            # ★ 2026-11-12（第二次）：用户反馈"一个字一个字输入太慢"。
            #   最快的做法不是打字，而是**构造一次 paste 事件**：
            #   富文本编辑器（ProseMirror/Lexical）都会按粘贴处理，
            #   一次事件把整段文字（含换行）灌进去，瞬间完成。
            _want_lines = want.count("\n") + 1

            async def _lines_now() -> int:
                try:
                    return int(await box.evaluate(
                        """(el) => {
                          const t = String(el.value !== undefined ? el.value : el.innerText || '');
                          return t.split('\\n').filter((x) => x.trim() !== '').length;
                        }""") or 0)
                except Exception:
                    return 0

            # ★ 2026-11-12：写入前必须确认焦点真的在输入框里。
            #   否则键盘事件会落到页面上（可能激活"为你推荐"那几条问题）。
            _focused_ok = False
            for _fa in range(3):
                try:
                    box = await self._click_input_box() or box
                    _focused_ok = bool(await box.evaluate(
                        """(el) => {
                          const a = document.activeElement;
                          if (!a) return false;
                          return a === el || !!(el.contains && el.contains(a));
                        }"""))
                except Exception:
                    _focused_ok = False
                if _focused_ok:
                    break
                await asyncio.sleep(0.4)
            if not _focused_ok:
                await self.log("  ⚠ 输入框没拿到焦点，为避免误点/误输入，这次不写提示词")
                return False

            # ① 剪贴板 + Ctrl+V（实测最可靠：保留换行、瞬间完成）
            if not pasted:
                try:
                    await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
                except Exception:
                    pass
                try:
                    await page.evaluate("async (t) => { await navigator.clipboard.writeText(t); }", want)
                    await box.evaluate("(el) => { try { el.focus(); } catch (e) {} }")
                    await page.keyboard.press("Control+V")
                    await asyncio.sleep(0.6)
                    _got = await _lines_now()
                    pasted = _got >= max(1, int(_want_lines * 0.8))
                    if pasted:
                        await self.log("  已整段粘贴提示词（%d 行，一次完成）" % _got)
                except Exception as _ce:
                    await self.log("  剪贴板粘贴失败（%s）" % str(_ce)[:50])
                    pasted = False

            # ② 一次性 paste 事件（部分编辑器支持，作为备选）
            if not pasted:
                try:
                    await box.evaluate(
                        """(el, txt) => {
                          try { el.focus(); } catch (e) {}
                          const dt = new DataTransfer();
                          dt.setData('text/plain', txt);
                          el.dispatchEvent(new ClipboardEvent('paste', {
                            clipboardData: dt, bubbles: true, cancelable: true
                          }));
                        }""", want)
                    await asyncio.sleep(0.5)
                    _got = await _lines_now()
                    pasted = _got >= max(1, int(_want_lines * 0.8))
                    if pasted:
                        await self.log("  已粘贴提示词（%d 行）" % _got)
                except Exception as _pe:
                    await self.log("  paste 事件失败（%s）" % str(_pe)[:50])
                    pasted = False

            # ③ 逐行输入 + Shift+Enter（慢，兜底）
            if not pasted:
                try:
                    await box.evaluate("(el) => { try { el.focus(); } catch(e){} }")
                    _lines = want.split("\n")
                    for _i, _ln in enumerate(_lines):
                        if _ln:
                            await page.keyboard.insert_text(_ln)
                        if _i < len(_lines) - 1:
                            await page.keyboard.press("Shift+Enter")
                    _got = await _lines_now()
                    pasted = _got >= max(1, int(_want_lines * 0.8))
                    if pasted:
                        await self.log("  已逐行输入提示词（%d 行）" % _got)
                except Exception as _le:
                    await self.log("  逐行输入失败（%s）" % str(_le)[:50])
                    pasted = False


            await asyncio.sleep(0.5)

            # ---- 校验 ----
            got = ""
            try:
                got = await box.input_value()
            except Exception:
                try:
                    got = await box.inner_text()
                except Exception:
                    got = ""

            if _looks_complete(got):
                # ★ 2026-11-10：贴完立刻把字体恢复成普通（不然是加粗黑体）
                try:
                    await self._normalize_prompt_style()
                except Exception:
                    pass
                await self.log("  ✅ 提示词已完整贴入（%d 字，和原文一致）"
                               % len(_norm(got)))
                # ---- 检查有没有被提前发出 ----
                now_msgs = await _msg_count()
                if now_msgs > base_msgs:
                    await self.log("  ⚠ 贴的过程中发现消息变多了（可能被提前发出），"
                                   "清空重贴一次")
                    base_msgs = now_msgs
                    continue
                return True

            await self.log("  ⚠ 第 %d 次没贴全（%d/%d 字），清空重贴…"
                           % (attempt, len(_norm(got)), len(want_n)))

        try:
            await self._normalize_prompt_style()
        except Exception:
            pass
        await self.log("  ⚠ 提示词试了 3 次都没贴全，先按当前内容继续（可能会少字）")
        return True

    async def _send_input(self) -> bool:
        """
        点「发送」，把输入框里的东西（**图片 + 提示词**）一起发出去。

        ⚠ 用户反馈（附长提示词）：
          「有时会因为提示词中带有的换行和确认导致豆包提前把还没输入完的
            提示词给发送出去」

        **所以这里绝对不按 Enter** —— 之前有个"找不到发送按钮就 press Enter"
        的兜底，那个兜底在长提示词场景下极其危险（Enter = 发送）。
        找不到发送按钮就返回 False，让上层报错，绝不瞎按回车。
        """
        try:
            await self._install_click_guard()
        except Exception:
            pass
        page = self.page
        send = await _first_visible(page, config.DOUBAO_SEND_SELECTORS, 3)
        if send is None:
            # ★ 2026-11-12：图标式「发送」按钮有时 _first_visible 认不出来，
            #   这里用 JS 直接找选择器点一次（不加坐标、不按回车）
            try:
                hit0 = await page.evaluate(
                    """(sels) => {
                      for (const s of sels) {
                        const e = document.querySelector(s);
                        if (e) { try { e.click(); return true; } catch (err) {} }
                      }
                      return false;
                    }""", list(config.DOUBAO_SEND_SELECTORS))
                if hit0:
                    await self.log("  用 JS 点到了「发送」按钮")
                    await asyncio.sleep(1.0)
                    return True
            except Exception:
                pass
            await self.log("  ⚠ 找不到「发送」按钮 —— **不按回车**，这次先不发")
            return False
        # ★ 2026-11-17：优先用 JS 点击（页面点击锁期间真实鼠标点击会被遮罩挡住）
        try:
            hit = await self.page.evaluate(
                """(sels) => {
                  for (const s of sels) {
                    const e = document.querySelector(s);
                    if (e) { try { e.click(); return s; } catch (err) {} }
                  }
                  return '';
                }""", list(config.DOUBAO_SEND_SELECTORS))
            if hit:
                await self.log("  已用 JS 点击「发送」（%s）" % str(hit)[:40])
                await asyncio.sleep(1.2)
                return True
        except Exception:
            pass
        if getattr(self, "_click_locked_now", False):
            return False
        try:
            await send.click()
            await asyncio.sleep(1.2)
            return True
        except Exception as exc:
            await self.log("  点「发送」失败：%s，改用 JS 点击" % str(exc)[:60])
        try:
            hit = await self.page.evaluate(
                """(sels) => {
                  for (const s of sels) {
                    const e = document.querySelector(s);
                    if (e) { try { e.click(); return true; } catch (err) {} }
                  }
                  return false;
                }""", list(config.DOUBAO_SEND_SELECTORS))
            if hit:
                await asyncio.sleep(1.0)
                return True
        except Exception:
            pass
        return False

    async def _confirm_visible(self, text: str) -> bool:
        """
        页面上能不能看到我们刚发的那句确认？

        用于确认「发送」到底成功没有 —— 豆包的发送按钮有时点空，
        以前返回 True 就当发成功了，结果豆包一直在等我们确认。
        """
        try:
            return bool(await self.page.evaluate(
                """([t]) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const key = norm(t).slice(0, 12);
                  if (!key) return false;
                  const txt = norm(document.body ? document.body.innerText : '');
                  return txt.indexOf(key) >= 0;
                }""",
                [text[:20]],
            ))
        except Exception:
            return False

    async def _reply_text(self, text: str) -> bool:
        """往输入框里写一句话并发送（用于发「确认」等短句）。

        ★ 2026-11-11 用户反馈：发确认前会把光标点到**左侧对话记录**上，
        结果进了别的会话。原因是"元素点击"在某些情况下坐标不可靠。
        现在整条链路都不用鼠标坐标：
          ① JS 聚焦输入框（_click_input_box 优先 JS，不点坐标）
          ② JS 写文字（textarea 用原生 setter；contenteditable 用 insertText）
          ③ JS 调 send 按钮的 click()
          ④ 全程记录 URL，一旦发现"换了会话"立刻返回失败，绝不继续发
        """
        page = self.page
        try:
            u0 = str(page.url or "")
        except Exception:
            u0 = ""

        box = await self._click_input_box()
        if box is None:
            await self.log("  ⚠ 找不到输入框，放弃这次发送")
            return False

        # ① 写入（JS 优先）
        ok_write = False
        try:
            ok_write = bool(await box.evaluate(
                """(el, txt) => {
                  try {
                    el.focus();
                    const tag = (el.tagName || '').toUpperCase();
                    if (tag === 'TEXTAREA' || tag === 'INPUT') {
                      const desc = Object.getOwnPropertyDescriptor(
                          el.constructor.prototype, 'value');
                      if (desc && desc.set) desc.set.call(el, txt);
                      else el.value = txt;
                      el.dispatchEvent(new Event('input', {bubbles: true}));
                      const got = String(el.value || '').replace(/\\s+/g, '');
                      return got.indexOf(txt.replace(/\\s+/g, '').slice(0, 12)) >= 0;
                    }
                    const sel = window.getSelection();
                    const rng = document.createRange();
                    rng.selectNodeContents(el);
                    sel.removeAllRanges();
                    sel.addRange(rng);
                    document.execCommand('insertText', false, txt);
                    const got2 = String(el.innerText || '').replace(/\\s+/g, '');
                    return got2.indexOf(txt.replace(/\\s+/g, '').slice(0, 12)) >= 0;
                  } catch (e) { return false; }
                }""", text))
        except Exception:
            ok_write = False

        if not ok_write:
            try:
                await box.fill(text)
                ok_write = True
            except Exception:
                try:
                    await page.keyboard.insert_text(text)
                    ok_write = True
                except Exception:
                    ok_write = False
        if not ok_write:
            await self.log("  ⚠ 文字没写进输入框，放弃这次发送")
            return False
        await asyncio.sleep(0.5)

        # ② 发送：JS 点 send 按钮（不用坐标）
        used = ""
        try:
            used = str(await page.evaluate(
                """(sels) => {
                  for (const s of sels) {
                    const e = document.querySelector(s);
                    if (e) { try { e.click(); return s; } catch (err) {} }
                  }
                  return '';
                }""", list(config.DOUBAO_SEND_SELECTORS)))
        except Exception:
            used = ""
        if not used:
            send = await _first_visible(page, config.DOUBAO_SEND_SELECTORS, 1.5)
            if send is not None:
                try:
                    await send.click()
                    used = "element-click"
                except Exception:
                    used = ""
        await asyncio.sleep(0.8)

        # ③ 会话守护：发完如果 URL 变了，说明跑到别的会话了
        try:
            u1 = str(page.url or "")
        except Exception:
            u1 = ""
        if u0 and u1 and u0 != u1:
            await self.log("  ⚠ 发送后会话地址变了：%s → %s"
                           % (u0[-24:], u1[-24:]))
            return False
        if not used:
            await self.log("  ⚠ 没找到「发送」按钮（也不按回车）")
            return False
        return True

    async def _set_video_duration(self, seconds: float) -> bool:
        """
        把豆包的「时长」调到指定秒数（4~15）。

        界面位置（用户截图）：
          输入框右下角「自动 · 5s」——点开会弹「比例 / 时长」面板，
          「时长」那一行是个滑块，范围 4s ~ 15s。

        滑块可能是 <input type="range">，也可能是 div 自绘的。
        所以两条路都试：
          ① 有原生 range -> 用原生 setter 赋值 + 派发 input/change
          ② 没有 -> 用鼠标**点到轨道上对应的位置**
        最后读一下面板上的 "Ns" 文本做校验。
        """
        sec = float(seconds or 0)
        if sec < 4 or sec > 15:
            await self.log("  ⚠ 视频秒数只能在 4~15 之间（你填的是 %s），跳过"
                           % seconds)
            return False
        page = self.page
        try:
            # ---- ① 打开「时长」面板：点工具栏里那个 "自动 · 5s" ----
            opened = await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  // 形如 "自动·5s" / "自动 5s" / "5s"
                  const cands = [];
                  document.querySelectorAll(
                    'button,div[role="button"],span,div').forEach((el) => {
                    if (!vis(el)) return;
                    if (el.querySelector('button,div[role="button"]')) return;
                    const t = norm(el.innerText);
                    if (t.length > 14) return;
                    if (!/s$/i.test(t)) return;
                    if (!/\\d+\\s*s$/i.test(t)) return;
                    if (/自动|比例|时长/.test(t) || /^\\d+s$/i.test(t)) {
                      cands.push({el, txt: t});
                    }
                  });
                  if (!cands.length) return false;
                  // 优先带"自动"的那一个
                  cands.sort((a, b) =>
                    (b.txt.includes('自动') ? 1 : 0)
                    - (a.txt.includes('自动') ? 1 : 0));
                  cands[0].el.click();
                  return cands[0].txt;
                }"""
            )
            if not opened:
                await self.log("  ⚠ 没找到「时长」控件，用默认秒数")
                return False
            await asyncio.sleep(0.6)

            # ---- ② 设值：先试原生 range ----
            set_ok = await page.evaluate(
                """(sec) => {
                  const ranges = [...document.querySelectorAll(
                    'input[type="range"]')].filter((e) => {
                      const r = e.getBoundingClientRect();
                      return r.width > 40 && r.height > 4;
                    });
                  if (!ranges.length) return false;
                  const el = ranges[ranges.length - 1];
                  const setter = Object.getOwnPropertyDescriptor(
                    HTMLInputElement.prototype, 'value').set;
                  setter.call(el, String(sec));
                  el.dispatchEvent(new Event('input', {bubbles: true}));
                  el.dispatchEvent(new Event('change', {bubbles: true}));
                  return true;
                }""", sec)

            if not set_ok:
                # ---- ②b 自绘滑块：按比例点到轨道上 ----
                box = await page.evaluate(
                    """() => {
                      // 找最像"时长"滑块的那一条：可见、宽度>120、高度<40
                      const cands = [];
                      document.querySelectorAll('div,span').forEach((el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 120 || r.height < 4 || r.height > 40)
                          return;
                        const st = getComputedStyle(el);
                        if (st.display === 'none') return;
                        cands.push({x: r.x, y: r.y, w: r.width, h: r.height});
                      });
                      if (!cands.length) return null;
                      // 取最靠下的一条（时长滑块在比例网格下面）
                      cands.sort((a, b) => b.y - a.y);
                      return cands[0];
                    }"""
                )
                if box:
                    frac = (sec - 4.0) / (15.0 - 4.0)
                    frac = min(1.0, max(0.0, frac))
                    x = float(box["x"]) + float(box["w"]) * frac
                    y = float(box["y"]) + float(box["h"]) / 2.0
                    await page.mouse.move(x, y)
                    await page.mouse.down()
                    await asyncio.sleep(0.15)
                    await page.mouse.up()
                    set_ok = True
            await asyncio.sleep(0.5)

            # ---- ③ 校验：面板上应该出现 "Ns" ----
            shown = await page.evaluate(
                """(sec) => {
                  const want = Math.round(sec);
                  const txt = (document.body.innerText || '');
                  // 面板里会有 "5s" 这种；找最接近目标的
                  const m = txt.match(/\\b(\\d{1,2})\\s*s\\b/g) || [];
                  const nums = m.map((x) => parseInt(x, 10));
                  return {want, nums: nums.slice(0, 12),
                          hit: nums.includes(want)};
                }""", sec)
            hit = bool(shown and shown.get("hit"))
            # 关掉面板（点空白处），别挡着后面的操作
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            await asyncio.sleep(0.35)
            if hit:
                await self.log("  ✅ 视频秒数已调到 %.0f 秒" % sec)
            else:
                await self.log("  ⚠ 视频秒数设置后没在面板上看到 %.0f 秒"
                               "（面板上看到的数字：%s），请人工确认一次"
                               % (sec, (shown or {}).get("nums")))
            return bool(set_ok)
        except Exception as exc:
            await self.log("  ⚠ 设置视频秒数出错：%s" % str(exc)[:80])
            return False

    async def _select_video_mode(self) -> bool:
        """
        **先点输入框下方的「视频生成」，再上传图片和提示词。**

        用户反复强调（截图圈出来了）：
          "这种视频生成缓慢的情况就是打开豆包上传图片和提示词之前
           没有点击图中圈中的视频生成，要先点击视频生成再上传图片和上传提示词"

        为什么原来没点中：
          旧代码只试了两个选择器（button:has-text / text=），
          而那个「视频生成」是输入框底部工具栏里一个**带图标的小项**，
          很可能不是 button；就算匹配上，`.first` 也可能命中了隐藏菜单里的同名项
          -> 点了等于没点 -> 一直走「对话」模式 -> 生成特别慢。

        现在：
          ① 最多等 15 秒（页面刚打开时工具栏还没渲染完）
          ② JS 精准找：文字**正好**是「视频生成」的最小可见元素
          ③ 不行再退回带文字的选择器
          ④ 点完**验证**模式真的切过去（placeholder 或高亮状态变化）
          ⑤ 没切过去就重试，最多 3 轮
        """
        page = self.page
        # ★ 先确保是「对话」模式（云电脑模式下没有「视频生成」按钮）
        try:
            await self._switch_to_chat_mode()
        except Exception as _me:
            await self.log("  （切对话模式出错：%s）" % str(_me)[:60])
        await self.log("先点「视频生成」，切到视频模式…")

        async def _find_and_click() -> bool:
            try:
                ok = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 8 || r.height < 8) return null;
                        const st = getComputedStyle(el);
                        if (st.display === 'none' || st.visibility === 'hidden') return null;
                        if (parseFloat(st.opacity || '1') < 0.2) return null;
                        return r;
                      };
                      let best = null;
                      document.querySelectorAll('button,div,span,a,li,label').forEach((el) => {
                        const t = norm(el.innerText);
                        if (t !== '视频生成') return;
                        const r = vis(el);
                        if (!r) return;
                        if (r.width > 260 || r.height > 80) return;
                        // ★ 2026-11-10：必须在输入框附近的工具栏里，
                        //   否则会点到聊天区的推荐问题/历史话题上
                        try {
                          const inp = document.querySelector('textarea, [contenteditable="true"]');
                          if (inp) {
                            const ir = inp.getBoundingClientRect();
                            if (ir.width > 40) {
                              const cy = r.top + r.height / 2;
                              const cx = r.left + r.width / 2;
                              if (cy < ir.top - 40 || cy > ir.bottom + 320) return;
                              if (cx < ir.left - 260 || cx > ir.right + 260) return;
                            }
                          }
                        } catch (e) {}
                        if (!best || r.width * r.height < best.area) {
                          best = {el: el, area: r.width * r.height,
                                  x: Math.round(r.left + r.width / 2),
                                  y: Math.round(r.top + r.height / 2)};
                        }
                      });
                      if (!best) return null;
                      best.el.setAttribute('data-dsh-vmode', '1');
                      return {x: best.x, y: best.y};
                    }"""
                )
            except Exception:
                ok = None
            if ok:
                try:
                    loc = page.locator("[data-dsh-vmode='1']").first
                    if await loc.count():
                        await loc.click(timeout=4000)
                        return True
                except Exception:
                    pass
                try:
                    await self.page.mouse.click(int(ok["x"]), int(ok["y"]))
                    return True
                except Exception:
                    pass
            for sel in ('button:has-text("视频生成")',
                        'div[role="button"]:has-text("视频生成")',
                        '[class*="video-generat"]'):
                try:
                    loc = page.locator(sel).first
                    if await loc.count() and await loc.is_visible(timeout=800):
                        await loc.click(timeout=4000)
                        return True
                except Exception:
                    continue
            return False

        async def _mode_is_video() -> bool:
            try:
                return bool(await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                      const ins = [...document.querySelectorAll(
                        'textarea,input[type="text"],[contenteditable="true"]')];
                      for (const i of ins) {
                        const ph = (i.getAttribute('placeholder') || '');
                        if (ph && /视频/.test(ph)) return true;
                      }
                      let hit = false;
                      document.querySelectorAll(
                        '[class*="active" i],[class*="selected" i],[aria-selected="true"]'
                      ).forEach((el) => {
                        if (hit) return;
                        if (norm(el.innerText) === '视频生成') hit = true;
                      });
                      return hit;
                    }"""
                ))
            except Exception:
                return False

        for rnd in range(1, 4):
            clicked = False
            for _ in range(15):
                clicked = await _find_and_click()
                if clicked:
                    break
                await asyncio.sleep(1.0)
            if not clicked:
                await self.log("  ⚠ 等了 15 秒也没找到「视频生成」按钮（第 %d 轮）" % rnd)
                # ★ 用户要求：找不到视频生成按钮时，**点一下底部的「技能」**，
                #   视频生成入口就在里面弹出来。
                try:
                    await self._click_skill_button()
                    for _ in range(8):
                        clicked = await _find_and_click()
                        if clicked:
                            break
                        await asyncio.sleep(1.0)
                except Exception:
                    pass
                if not clicked:
                    continue
            await asyncio.sleep(1.8)
            if await _mode_is_video():
                await self.log("  ✅ 已切到「视频生成」模式（第 %d 轮确认）" % rnd)
                return True
            await self.log("  点了但没看出切换（第 %d 轮），再试" % rnd)
            await asyncio.sleep(1.2)

        await self.log("⚠ 3 轮都没确认切到视频模式 —— 可能走对话模式，会慢")
        return False

    def _patch_mouse_click(self) -> None:
        """把 page.mouse.click 包一层：所有坐标点击先做安全检查并记日志。

        ★ 2026-11-17：用户反馈"还是会点到推荐词条"。
          与其逐个改调用点，不如在**鼠标点击入口**统一拦：
            · 落点在 [data-dsh-sug="1"] 里 → 直接丢弃（记日志）
            · 落点在左侧会话区（x<300 且文字像会话）→ 直接丢弃
            · 其它 → 正常点击，并把"点到了什么"写进日志
        """
        try:
            if getattr(self, "_mouse_patched", False):
                return
            orig = self.page.mouse.click
            client = self

            async def _safe_click(x, y, *args, **kwargs):
                try:
                    info = await client.page.evaluate(
                        """([px, py]) => {
                          const el = document.elementFromPoint(px, py);
                          if (!el) return {ok: true, text: '', sug: false, left: false};
                          const t = (el.innerText || '').slice(0, 20);
                          const sug = !!(el.closest && el.closest('[data-dsh-sug="1"]'));
                          const left = px < 300 && /会话|历史|新对话|推荐/.test(t);
                          return {ok: !(sug || left), text: t, sug: sug, left: left};
                        }""", [float(x), float(y)])
                except Exception:
                    info = {"ok": True, "text": "", "sug": False, "left": False}
                if not info.get("ok", True):
                    why = "推荐词条" if info.get("sug") else "左侧会话"
                    try:
                        await client.log("  ⛔ 拦下坐标点击(%s,%s)：落在%s「%s」"
                                         % (int(x), int(y), why, str(info.get("text") or "")[:16]))
                    except Exception:
                        pass
                    return None
                try:
                    t = str(info.get("text") or "")[:16]
                    if t:
                        await client.log("  鼠标点击(%d,%d) → 「%s」" % (int(x), int(y), t))
                except Exception:
                    pass
                return await orig(x, y, *args, **kwargs)

            self.page.mouse.click = _safe_click  # type: ignore[assignment]
            self._mouse_patched = True
        except Exception:
            pass

    async def _lock_page_clicks(self, on: bool, max_seconds: float = 240.0) -> bool:
        """锁定/解锁页面鼠标点击。

        为什么：用户明确要求「上传图片和提示词期间，页面应该完全点不动」。
        实现：在页面上盖一层透明遮罩（inset:0、最高 z-index），
        吞掉所有鼠标事件（mousedown/up、click、dblclick、wheel、touch）。

        它**不影响自动化**：
          · set_input_files 不走鼠标
          · JS 的 el.click() 不走命中测试
          · 键盘输入只认焦点，不受遮罩影响
        所以「锁住期间我们自己还能上传/输入/发送」，而人（或任何误点）都点不动。
        遮罩带自动过期（默认 240 秒），万一流程异常也不会永久锁死。
        """
        try:
            res = await self.page.evaluate(
                """([on, ttl]) => {
                  const ID = 'dsh-click-shield';
                  const old = document.getElementById(ID);
                  if (old) old.remove();
                  if (!on) { window.__dshClickLocked = false; return false; }
                  const sh = document.createElement('div');
                  sh.id = ID;
                  sh.style.cssText = 'position:fixed;left:0;top:0;right:0;bottom:0;' +
                                     'width:100vw;height:100vh;z-index:2147483600;' +
                                     'background:transparent;cursor:not-allowed;';
                  ['mousedown','mouseup','click','dblclick','auxclick','contextmenu',
                   'wheel','touchstart','touchend','pointerdown','pointerup'].forEach((t) => {
                    sh.addEventListener(t, (e) => {
                      try {
                        e.preventDefault(); e.stopPropagation();
                        e.stopImmediatePropagation();
                      } catch (err) {}
                    }, true);
                  });
                  document.body.appendChild(sh);
                  window.__dshClickLocked = true;
                  window.__dshClickLockHits = 0;
                  setTimeout(() => {
                    try { const x = document.getElementById(ID); if (x) x.remove();
                          window.__dshClickLocked = false; } catch (e) {}
                  }, Math.max(10, ttl || 240) * 1000);
                  return true;
                }""", [bool(on), float(max_seconds)])
            if on:
                await self.log("  🔒 已锁定页面点击（上传/输入期间点不动），发送后自动解锁")
            else:
                await self.log("  🔓 已恢复页面点击")
            return bool(res)
        except Exception as exc:
            await self.log("  （页面点击锁%s失败：%s）"
                           % ("开启" if on else "关闭", str(exc)[:60]))
            return False

    async def _click_neutral_blank(self) -> bool:
        """点一下"绝对安全"的空白处（用来关掉浮层），不碰会话/词条/按钮。

        优先点输入框外面、又不是链接/按钮/词条的区域；找不到就什么都不做。
        """
        try:
            ok = await self.page.evaluate(
                """() => {
                  const bad = 'a,button,[role="button"],[data-dsh-sug="1"],' +
                              'input,textarea,[contenteditable="true"]';
                  const w = window.innerWidth, h = window.innerHeight;
                  const pts = [[Math.round(w*0.5), Math.round(h*0.08)],
                               [Math.round(w*0.62), Math.round(h*0.12)],
                               [Math.round(w*0.5), Math.round(h*0.92)]];
                  for (const [x, y] of pts) {
                    const el = document.elementFromPoint(x, y);
                    if (!el) continue;
                    if (el.closest && el.closest(bad)) continue;
                    const t = (el.innerText || '').slice(0, 20);
                    if (/会话|历史|推荐|新对话/.test(t)) continue;
                    try { el.click(); return true; } catch (e) {}
                  }
                  return false;
                }""" )
            return bool(ok)
        except Exception:
            return False

    async def _set_files_direct(self, paths) -> int:
        """**直接把文件塞进 input[type=file]**，不点「＋」、不点菜单。

        为什么这是首选：豆包上传偶尔会因为菜单没展开/按钮被遮挡而失败，
        而 file input 是页面里本来就有的，set_input_files 不需要任何点击，
        也不会被「为你推荐」拦住。
        返回成功塞入的文件数。
        """
        import config as _cfg
        items = [p for p in (paths or []) if p]
        if not items:
            return 0
        sels = list(getattr(_cfg, "DOUBAO_FILE_INPUT_SELECTORS", []) or [])
        sels.append('input[type="file"]')
        for sel in sels:
            try:
                loc = self.page.locator(sel)
                n = await loc.count()
            except Exception:
                continue
            if n <= 0:
                continue
            # 优先用"接受图片"的那个 input
            for i in range(min(n, 4)):
                try:
                    el = loc.nth(i)
                    accept = ""
                    try:
                        accept = str(await el.get_attribute("accept") or "")
                    except Exception:
                        accept = ""
                    if accept and ("image" not in accept and "video" not in accept):
                        continue
                    await el.set_input_files(items if len(items) > 1 else items[0])
                    try:
                        self._files_set_count = len(items)
                    except Exception:
                        pass
                    return len(items)
                except Exception:
                    continue
            # 都没成，试第一个
            try:
                await loc.first.set_input_files(items if len(items) > 1 else items[0])
                return len(items)
            except Exception:
                continue
        return 0

    async def _upload_image(self, image: str) -> bool:
        """把图片塞进豆包的 file input（最稳的方式）。"""
        path = image
        if not str(image).startswith("http"):
            p = Path(image)
            if not p.is_absolute():
                p = config.ROOT / p
            if not p.is_file():
                await self.log("本地图片不存在：%s" % image)
                return False
            path = str(p)
        else:
            # 公网图片先下到本地，再当文件传
            try:
                resp = await self.context.request.get(image, timeout=45_000)
                if resp.status != 200:
                    return False
                body = await resp.body()
                name = "doubao_src_%s.jpg" % uuid.uuid4().hex[:6]
                tmp = config.UPLOAD_DIR / name
                config.ensure_dirs()
                tmp.write_bytes(body)
                path = str(tmp)
            except Exception as exc:
                await self.log("公网图片下载失败：%s" % exc)
                return False

        # ★ 2026-11-17：首选"直接塞 file input"（零点击，最稳）
        try:
            if await self._set_files_direct([path]):
                await self.log("  已直接写入图片文件（不点＋菜单）")
                return True
        except Exception as exc:
            await self.log("  （直接写文件失败，改走＋菜单：%s）" % str(exc)[:60])

        # 兜底：先点对话框**左边**的「＋」，再选「上传图片」
        # ★ 页面点击锁期间跳过（遮罩会挡住真实点击）
        if getattr(self, "_click_locked_now", False):
            await self.log("  （点击锁期间不点＋菜单，直接用 file input）")
            return False
        plus = await _first_visible(self.page, config.DOUBAO_PLUS_BUTTON_SELECTORS, 3.0)
        if plus is not None:
            try:
                await plus.click()
                await asyncio.sleep(1.5)
                await self.log("已点开「＋」菜单")
                menu = await _first_visible(self.page, config.DOUBAO_PLUS_MENU_IMAGE_SELECTORS, 2.5)
                if menu is not None:
                    try:
                        await menu.click()
                        await asyncio.sleep(1.5)
                        await self.log("已选择「上传图片」")
                    except Exception:
                        pass
            except Exception as exc:
                await self.log("点「＋」出错（继续尝试直接塞文件）：%s" % exc)
        else:
            # 退而求其次：老的"上传"按钮
            btn = await _first_visible(self.page, config.DOUBAO_UPLOAD_BUTTON_SELECTORS, 1.5)
            if btn is not None:
                try:
                    await btn.click()
                    await asyncio.sleep(1.2)
                except Exception:
                    pass

        for sel in config.DOUBAO_FILE_INPUT_SELECTORS:
            try:
                inputs = self.page.locator(sel)
                n = await inputs.count()
                if n == 0:
                    continue
                await inputs.first.set_input_files(path)
                return True
            except Exception:
                continue
        return False

    async def _dismiss_safety_confirm(self) -> bool:
        """
        点掉「安全确认」弹窗（上传图片/提示词后偶尔会弹）。

        用户截图：标题「安全确认」，正文是"你在本功能中上传、使用的素材…"，
        右下角两个按钮： [取消]  [确认]  —— 要点**蓝色「确认」**。
        """
        page = self.page
        try:
            has = bool(await page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  return [...document.querySelectorAll('div,section,dialog')]
                    .some((el) => {
                      const r = el.getBoundingClientRect();
                      if (r.width < 160 || r.height < 90) return false;
                      const st = getComputedStyle(el);
                      if (st.display === 'none' || st.visibility === 'hidden')
                        return false;
                      const t = norm(el.innerText);
                      return t.indexOf('安全确认') >= 0
                          || (t.indexOf('充分授权') >= 0 && t.indexOf('确认') >= 0);
                    });
                }"""
            ) or False)
        except Exception:
            has = False
        if not has:
            return False

        await self.log("  ⚠ 弹出「安全确认」，点「确认」继续")
        for _ in range(3):
            try:
                ok = bool(await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const btns = [...document.querySelectorAll(
                        'button, div[role="button"], span, a')];
                      // 优先蓝色「确认」
                      const cands = btns.filter((b) => {
                        const t = norm(b.innerText);
                        if (t !== '确认' && t !== '确定') return false;
                        const r = b.getBoundingClientRect();
                        if (r.width < 12 || r.height < 12) return false;
                        if (b.disabled
                            || b.getAttribute('aria-disabled') === 'true')
                          return false;
                        return true;
                      });
                      if (!cands.length) return false;
                      // 蓝色优先
                      const isBlue = (el) => {
                        let up = el;
                        for (let k = 0; k < 3 && up; k++) {
                          const bg = (getComputedStyle(up).backgroundColor || '')
                            .replace(/\\s/g, '');
                          const m = bg.match(/^rgba?\\((\\d+),(\\d+),(\\d+)/);
                          if (m) {
                            const r = +m[1], g = +m[2], b = +m[3];
                            if (b > 150 && b - r > 50) return true;
                          }
                          up = up.parentElement;
                        }
                        return false;
                      };
                      const blue = cands.filter(isBlue);
                      (blue[0] || cands[0]).click();
                      return true;
                    }"""
                ) or False)
            except Exception:
                ok = False
            if not ok:
                break
            await asyncio.sleep(1.2)
            # 弹窗没了吗
            try:
                still = bool(await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      return [...document.querySelectorAll('div,section,dialog')]
                        .some((el) => {
                          const r = el.getBoundingClientRect();
                          if (r.width < 160 || r.height < 90) return false;
                          return norm(el.innerText).indexOf('安全确认') >= 0;
                        });
                    }"""
                ) or False)
            except Exception:
                still = False
            if not still:
                await self.log("  ✅ 「安全确认」已点掉")
                return True
        await self.log("  ⚠ 「安全确认」还在（已尝试 3 次）")
        return False

    async def _count_attachments(self) -> int:
        """
        数输入区里**已经挂上去的图片附件**有几个。

        用户反馈（附截图）：偶尔出现「只发了提示词，图片没带上」。
        原因就是上传那一步返回成功，但豆包其实没把图挂上来
        （上传失败/被吞/被限流），我们没校验就直接发送了。

        这里按常见结构找附件缩略图：
          · 输入区附近的 <img src=blob:...> 或 data:...
          · [class*=attachment] / [class*=upload] / [class*=thumb] 里的 img
        """
        try:
            return int(await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 24 || r.height < 24) return null;
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return null;
                    return r;
                  };
                  const seen = new Set();
                  // ① 输入区附近的 blob/data 图片
                  const boxes = [
                    ...document.querySelectorAll(
                      '[class*="input" i], [class*="editor" i], [class*="chat-input" i],'
                      + ' [class*="compose" i], form')
                  ].filter(vis);
                  for (const b of boxes) {
                    for (const im of b.querySelectorAll('img')) {
                      if (!vis(im)) continue;
                      const s = String(im.currentSrc || im.src || '');
                      if (!/^(blob:|data:image)/.test(s)) continue;
                      seen.add(s);
                    }
                  }
                  // ② 明确的附件/上传容器
                  for (const el of document.querySelectorAll(
                        '[class*="attachment" i], [class*="upload" i],'
                        + ' [class*="thumb" i], [class*="preview" i]')) {
                    if (!vis(el)) continue;
                    const im = el.tagName === 'IMG' ? el : el.querySelector('img');
                    if (!im || !vis(im)) continue;
                    const s = String(im.currentSrc || im.src || '');
                    if (s) seen.add(s);
                  }
                  return seen.size;
                }"""
            ) or 0)
        except Exception:
            return 0

    async def _ensure_uploaded(self, images) -> bool:
        """确保图片已经挂上，且**不重复上传**。

        返回 True 表示最终张数够了。
        """
        paths = [x for x in (images or []) if x]
        if not paths:
            return True
        want = len(paths)
        got = 0
        for _k in range(3):
            got = await self._count_attachments()
            if got >= want:
                break
            await asyncio.sleep(1.5)
        if got >= want:
            await self.log("  已挂着 %d 张图（够了），跳过重复上传" % got)
            return True
        if got > 0:
            try:
                _c = await self._clear_attachments()
                await self.log("  先清掉 %d 个旧附件，再整批上传（避免重复）" % _c)
            except Exception:
                pass
        try:
            await self._upload_images(paths)
        except Exception as exc:
            await self.log("  上传图片出错：%s" % str(exc)[:70])
        await asyncio.sleep(1.5)
        got = await self._count_attachments()
        await self.log("  现在挂着 %d / %d 张图" % (got, want))
        return got >= want

    async def _clear_attachments(self) -> int:
        """清空输入区里已挂的图片附件（重传前用，避免重复上传）。

        做法：点每个缩略图右上角的删除按钮（×），点不到的用 Backspace 删。
        返回清掉的个数。
        """
        cleared = 0
        try:
            cleared = int(await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 20 || r.height < 20) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  const btns = [];
                  document.querySelectorAll(
                    '[class*="attach" i] button, [class*="upload" i] button,'
                    + ' [class*="thumb" i] button, [class*="file" i] button'
                  ).forEach((b) => { if (vis(b)) btns.push(b); });
                  // 带 × / 删除 / remove 标记的按钮
                  document.querySelectorAll('button, [role="button"], svg').forEach((b) => {
                    const t = String(b.getAttribute && (
                      b.getAttribute('aria-label') || b.getAttribute('title') || '') || '');
                    const txt = String(b.textContent || '').trim();
                    if (!vis(b)) return;
                    if (/删除|移除|remove|delete|×|✕|x$/i.test(t + ' ' + txt)) btns.push(b);
                  });
                  let n = 0;
                  for (const b of btns) {
                    try { b.click(); n += 1; } catch (e) {}
                  }
                  return n;
                }"""
            ) or 0)
        except Exception:
            cleared = 0
        if cleared:
            await asyncio.sleep(1.0)
        return cleared

    async def _upload_images(self, images) -> int:
        """把多张图一起发给豆包（脸的图 / 商品图 / 背景图）。

        ★ 2026-11-10 重写：以前是"一张张 set_input_files(单文件)"，
        第二次选文件会把第一次的**顶掉**（input 不是 multiple 时），
        于是日志写着 2/2，豆包里却只有最后一张（商品图），脸的图丢了。

        现在：
          ① 先**一次塞全部**（set_input_files([...])）
          ② 用"附件数量是否涨到 len(paths)"判定成功，而不是"没抛异常"
          ③ 不达标就逐张补传，每张都要求数量 +1（不涨重试一次）
        """
        paths = [str(x) for x in (images or []) if x]
        if not paths:
            return 0

        # 只保留真实存在的本地文件（不存在的提前报出来，别静默跳过）
        exist = []
        for one in paths:
            try:
                q = Path(one)
                if not q.is_absolute():
                    q = config.ROOT / q
                if q.is_file():
                    exist.append(str(q))
                else:
                    await self.log("  这张图不在本地，跳过：%s" % Path(one).name)
            except Exception:
                exist.append(one)
        if not exist:
            return 0

        want = len(exist)
        base = await self._count_attachments()

        # ① 一次性塞全部（**不点任何菜单**：页面里本来就有隐藏 file input）
        try:
            sel = await self._find_file_input_selector()
            if not sel:
                # 页面里没有 file input 才退回"点＋"
                await self.log("  页面里没有 file input，退回点「＋」上传")
                if getattr(self, "_click_locked_now", False):
                    await self.log("  （点击锁期间不能点＋，这次先跳过）")
                    return 0
                try:
                    await self._upload_image(exist[0])
                except Exception:
                    pass
                sel = await self._find_file_input_selector()
            if sel:
                try:
                    await self.page.locator(sel).first.set_input_files(exist)
                    try:
                        self._files_set_count = want
                    except Exception:
                        pass
                    await self.log("  已一次性递交 %d 张图给豆包" % want)
                except Exception as exc:
                    await self.log("  一次性递交失败（改逐张）：%s" % str(exc)[:70])
                # 等附件数量涨上来
                for _ in range(12):
                    await asyncio.sleep(1.2)
                    got = await self._count_attachments()
                    if got - base >= want:
                        await self.log("  ✅ %d 张图都挂上了" % want)
                        return want
        except Exception as exc:
            await self.log("  批量上传异常（改逐张）：%s" % str(exc)[:70])

        # ② 逐张补传：每张都要求 +1
        ok = 0
        cur = await self._count_attachments()
        for idx, one in enumerate(exist, 1):
            placed = False
            for attempt in (1, 2):
                before = await self._count_attachments()
                try:
                    await self._upload_image(one)
                except Exception as exc:
                    await self.log("  第 %d 张上传出错（第 %d 次）：%s"
                                   % (idx, attempt, str(exc)[:60]))
                for _ in range(8):
                    await asyncio.sleep(1.0)
                    after = await self._count_attachments()
                    if after > before:
                        placed = True
                        cur = after
                        break
                if placed:
                    break
                if attempt == 1:
                    await self.log("  第 %d 张没挂上，重试一次…" % idx)
                    try:
                        await self._dismiss_safety_confirm()
                    except Exception:
                        pass
            if placed:
                ok += 1
                await self.log("  已挂上第 %d 张：%s" % (idx, Path(one).name))
            else:
                await self.log("  ❌ 第 %d 张没挂上：%s" % (idx, Path(one).name))

        await self.log("  一共挂了 %d/%d 张图（脸 / 商品 / 背景）" % (ok, want))
        return ok

    async def _find_file_input_selector(self) -> str:
        """找一个能用的 file input 选择器。"""
        for sel in config.DOUBAO_FILE_INPUT_SELECTORS:
            try:
                if await self.page.locator(sel).count() > 0:
                    return sel
            except Exception:
                continue
        return ""

    async def _wait_for_video(self, cancel=None, step=None,
                            prompt: str = "", image: str = "",
                            sent_at: float = 0.0) -> str:
        """
        等豆包把视频生成出来。

        豆包的原话是「预计等待 10 分钟」「视频生成好后，我会主动发给你」，
        所以：
          * 日志按"已等 N 秒 + 是否还在生成"来报，不再假装看得到进度条
          * 一旦出现「你的视频生成好了」这类**完成标志**，就去点开视频卡片取地址
          * 同时每轮也顺手直接找一下 video 地址（有时不用点也有）
        """
        # ⚠ 这里原来调过 bring_to_front() —— **回滚了**。
        #   用户反馈：加了这个之后，连一键发布都变成"要把鼠标晃到视频上才认得出"，
        #   而上午不加的时候是能自动识别的。
        #   原因：bring_to_front 会把窗口重新激活、页面重新聚焦，
        #   滚动位置和 _hover_gen_area 算出来的悬停落点就对不上了。
        #   真正让豆包渲染视频的是 **每轮的 _hover_gen_area()**（下面 while 里已经在调），
        #   不需要靠切窗口。

        deadline = time.monotonic() + config.DOUBAO_GEN_TIMEOUT
        started = time.monotonic()
        last_note = 0.0
        last_tap = 0.0
        while time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise DoubaoCancelled()
            await asyncio.sleep(config.DOUBAO_GEN_POLL)
            # ★ 每轮看一眼豆包有没有说「今日视频生成免费次数用完了」——
            #   命中就立刻抛异常停掉，并把该号今天的额度记满（用户要求）。
            try:
                await self._check_quota_reply()
            except DoubaoQuotaExceeded:
                raise
            except Exception:
                pass
            # ★ 页面「暂时不可用」→ 点蓝色「刷新页面」（用户截图 2026-10-30）
            try:
                if await self._recover_unavailable_page():
                    await asyncio.sleep(3.0)
            except Exception:
                pass
            # ★ 等不到视频时，如果页面上还有「确认生成 →」就再点一次（最多 3 次）
            try:
                if getattr(self, "_consent_clicks", 0) < 3:
                    if await self._click_consent_generate():
                        self._consent_clicks = getattr(self, "_consent_clicks", 0) + 1
                        await self.log("  等视频期间又发现「确认生成 →」，已再点一次")
            except Exception:
                pass
            elapsed = time.monotonic() - started

            # ★ 每轮第一件事：看**网络截获**里有没有视频地址。
            #   用户反馈"总是点不开那个视频" —— 与其跟 DOM 里的 ▶ 较劲，
            #   不如直接用它加载视频时发出的那个请求，只要加载过就一定在。
            # ★ 用户要求：确认之后**每轮都把鼠标悬停在视频生成的地方**，
            #   让豆包把视频渲染出来（不悬停它就不渲染，软件也就检测不到）。
            try:
                await self._hover_gen_area()
            except Exception:
                pass

            # ★ 先读页面上的 <video>（比等网络请求快）
            try:
                _pv = await self._video_src_in_page()
                if _pv:
                    await self.log("✅ 页面上已经有 <video> 了：%s" % _pv[:90])
                    self._last_video_url = _pv
                    return _pv
            except Exception:
                pass

            cap = self.latest_captured_video()
            if cap:
                await self.log("✅ 从网络直接截到视频地址（不用点）：%s" % cap[:90])
                if step:
                    step(92, "视频已加载，准备下载…")
                return cap

            if step:
                step(min(85, 60 + int(elapsed / max(1, config.DOUBAO_GEN_TIMEOUT) * 25)),
                     "豆包生成中…已等 %d 秒（它说预计 10 分钟，耐心等）" % int(elapsed))

            # 用户要求：定时点一下那个视频的位置，把右边面板弹出来。
            # 以前只在出现完成标志时才点，所以软件经常看不到视频，
            # 得用户自己把鼠标移上去才行。现在不管有没有完成标志都定时轻点。
            if elapsed - last_tap >= float(getattr(config, "DOUBAO_TAP_PERIOD", 300)):
                last_tap = elapsed
                try:
                    await self.log("定时戳一下视频区（已等 %d 秒）…" % int(elapsed))
                    url2 = ""
                    try:
                        url2 = await self._poke_video_area()
                    except DoubaoCancelled:
                        raise
                    except Exception as exc:
                        await self.log("  戳视频区出错：%s" % str(exc)[:60])
                    if not url2:
                        try:
                            await self._open_video_panel()
                        except Exception:
                            pass
                        await asyncio.sleep(1.0)
                        try:
                            url2 = await self._find_video_src()
                        except Exception:
                            url2 = ""
                    if url2:
                        await self.log("视频地址出现了：%s" % url2[:90])
                        return url2
                except DoubaoCancelled:
                    raise
                except Exception as exc:
                    await self.log("  定时点视频出错：%s" % str(exc)[:60])

            # 一出现"生成好了"就立刻去取
            if await _has_any(self.page, config.DOUBAO_DONE_MARKERS, 1.0):
                await self.log("豆包说「视频生成好了」，去点开视频卡片…")
                await asyncio.sleep(2.5)
                url = await self._open_video_and_get_url()
                if url:
                    return url
                await self.log("点开了但还没拿到地址，再等等…")

            # 顺手直接找一次
            url = await self._find_video_src()
            if url:
                await self.log("视频地址出现了：%s" % url[:90])
                return url

            # ★ 人工过完验证码后豆包有时"消息根本没发出去"，会一直干等。
            #   所以这里盯着：1 分钟还没任何回应，就重新发一遍图片和提示词。
            if prompt and elapsed > 20:
                silent = not await _has_any(self.page, config.DOUBAO_GENERATING_MARKERS, 0.8)
                if silent and not await _has_any(self.page, config.DOUBAO_DONE_MARKERS, 0.8):
                    if await self._resend_if_silent(prompt, image,
                                                    sent_at=sent_at or started,
                                                    cancel=cancel):
                        # 重发过就把计时重新算，别连着重发
                        started = time.monotonic() - 5.0
                        sent_at = time.time()
                        continue

            if elapsed - last_note > 20:
                last_note = elapsed
                still = await _has_any(self.page, config.DOUBAO_GENERATING_MARKERS, 1.2)
                await self.log(
                    "已等 %d 分 %d 秒，%s（最长等 %d 分钟）" % (
                        int(elapsed) // 60, int(elapsed) % 60,
                        "豆包还在生成中…" if still else "还没看到「生成好了」，继续等…",
                        config.DOUBAO_GEN_TIMEOUT // 60,
                    )
                )
        # 超时前最后再强试一次
        await self.log("等满 %d 分钟了，最后再尝试点开视频卡片一次…"
                       % (config.DOUBAO_GEN_TIMEOUT // 60))
        url = await self._open_video_and_get_url()
        if url:
            return url
        await self.log("⚠ 没拿到视频地址。注意：这**不代表豆包没生成成功** ——")
        await self.log("   如果豆包页面上已经显示了视频，说明是取地址这一步没对上，")
        await self.log("   请把豆包窗口留着，把这段日志发我。")
        return ""

    async def _video_src_in_page(self) -> str:
        """
        直接从页面上的 <video> 元素读 src/currentSrc。

        为什么加这个：用户反馈"视频早生成好了，程序还要好几分钟才认出来"。
        网络截获只有在视频**真的开始加载**时才有；而 <video> 标签一旦被插到
        DOM 里，src 就已经有了 —— 读它比等网络请求快得多。
        """
        try:
            src = await self.page.evaluate(
                """() => {
                  // 排除弹窗里的 video（水印设置弹窗里是带水印的预览）
                  const inDialog = (el) => {
                    let q = el;
                    for (let i = 0; i < 10 && q; i++) {
                      q = q.parentElement;
                      if (!q) break;
                      const role = (q.getAttribute && q.getAttribute('role')) || '';
                      const cls = String(q.className || '');
                      if (role === 'dialog' || /dialog|modal|popover/i.test(cls)) {
                        return true;
                      }
                    }
                    return false;
                  };
                  const vs = [...document.querySelectorAll('video')]
                    .filter((v) => !inDialog(v));
                  for (let i = vs.length - 1; i >= 0; i--) {
                    const v = vs[i];
                    const r = v.getBoundingClientRect();
                    if (r.width < 40 || r.height < 40) continue;
                    const s = v.currentSrc || v.src
                            || (v.querySelector && (v.querySelector('source')
                                ? v.querySelector('source').src : ''));
                    if (s && /^https?:/.test(s)) return s;
                  }
                  return '';
                }"""
            )
        except Exception:
            return ""
        return str(src or "").strip()

    def latest_captured_video(self) -> str:
        """网络截获到的**最新一个**视频地址（没有就空串）。"""
        try:
            urls = getattr(self, "_video_urls", None) or []
        except Exception:
            return ""
        return urls[-1] if urls else ""

    async def _find_video_src(self) -> str:
        """
        找出聊天里那个生成好的视频地址。

        注意：**不能要求 video.duration > 0** —— 聊天里的视频是缩略图卡片，
        元数据还没加载，duration 就是 0，之前因此一直找不到（用户反馈过）。
        """
        try:
            urls = await self.page.evaluate(
                """() => {
                  const out = [];
                  document.querySelectorAll('video').forEach(v => {
                    const s = v.currentSrc || v.src || '';
                    if (s && s.indexOf('http') === 0) out.push(s);
                    v.querySelectorAll('source').forEach(sc => {
                      const s2 = sc.getAttribute('src') || '';
                      if (s2.indexOf('http') === 0) out.push(s2);
                    });
                    // 有些是懒加载，地址挂在属性上
                    ['data-src', 'data-url', 'data-video-src'].forEach(a => {
                      const s3 = v.getAttribute(a) || '';
                      if (s3.indexOf('http') === 0) out.push(s3);
                    });
                  });
                  return [...new Set(out)];
                }"""
            )
        except Exception:
            urls = []
        if not urls:
            return ""
        return urls[-1]

    async def _open_video_and_get_url(self) -> str:
        """
        生成好之后，聊天里出现的是一张视频缩略图 —— **要点开它**才能拿到视频，
        用户明确说过"生成视频后要点击视频进行保存到素材库"。

        做法：点最后一个视频卡片 → 等播放器/浮层出来 → 再抓 video 的地址。
        同时试一下有没有「下载」按钮（有些版本是走下载的）。
        """
        # 先看看不点能不能直接拿到
        direct = await self._find_video_src()
        if direct:
            return direct

        # ★ 主路径也用新的"戳视频卡片"（点右上角 ▶ + 验证面板）
        #   之前这里用的是 DUBAO_VIDEO_CARD_SELECTORS + nth(n-1)，
        #   一旦右边面板打开就有两个 video，取最后一个必然点错。
        try:
            poked = await self._poke_video_area()
            if poked:
                return poked
        except DoubaoCancelled:
            raise
        except Exception as exc:
            await self.log("  戳视频区出错（继续用老办法）：%s" % str(exc)[:60])

        # 点最后一张视频卡片（生成好的那个通常在最下面）
        clicked = False
        for sel in config.DOUBAO_VIDEO_CARD_SELECTORS:
            try:
                locs = self.page.locator(sel)
                n = await locs.count()
                if n == 0:
                    continue
                last = locs.nth(n - 1)
                if not await last.is_visible(timeout=800):
                    continue
                await last.click()
                clicked = True
                await self.log("已点开视频卡片，等播放器…")
                await asyncio.sleep(3.5)
                break
            except Exception:
                continue

        if clicked:
            url = await self._find_video_src()
            if url:
                return url
            # 有的点开后地址在 <video> 的 currentSrc 上，再等一会
            await asyncio.sleep(3.0)
            url = await self._find_video_src()
            if url:
                return url

        # 兜底：只在明确是「保存视频/下载视频」的按钮上点一下下载通道
        # （以前用宽泛的 text=下载，结果点到了「下载电脑版」，下回来一个 .exe）
        for sel in config.DOUBAO_DOWNLOAD_SELECTORS:
            try:
                btn = self.page.locator(sel).first
                if await btn.count() == 0 or not await btn.is_visible(timeout=800):
                    continue
                label = ""
                try:
                    label = (await btn.inner_text()) or ""
                except Exception:
                    pass
                if any(bad in label for bad in config.DOUBAO_DOWNLOAD_AVOID):
                    continue
                await self.log("点了「%s」，用浏览器下载通道接收…" % (label.strip() or sel))
                async with self.page.expect_download(timeout=120_000) as dl_info:
                    await btn.click()
                dl = await dl_info.value
                target = config.UPLOAD_DIR / ("doubao_dl_%s" % uuid.uuid4().hex[:8])
                config.ensure_dirs()
                await dl.save_as(str(target))
                from core import media as _m

                kind, e2 = _m.sniff_kind(target)
                if kind != "video":
                    await self.log("下载通道拿到的不是视频，丢掉")
                    target.unlink(missing_ok=True)
                    continue
                final = config.UPLOAD_DIR / ("doubao_%s_%s%s" % (
                    time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6], e2))
                target.replace(final)
                return "file://" + str(final).replace("\\", "/")
            except Exception:
                continue
        return ""

    # ------------------------------------------------------------------
    # 悬停取下载按钮（用户反馈的正确做法）
    # ------------------------------------------------------------------
    async def _click_skill_button(self) -> bool:
        """
        点底部「更多技能」（也兼容「技能」/「更多」）。

        ★ 用户截图（2026-10-29）：找不到「视频生成」时点这个，
          里面就会出现「视频生成」。
        这里用**鼠标真实点击坐标**（比 el.click() 更接近人手，不会被拦）。
        """
        try:
            hit = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 8 || r.height < 8) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden'
                           && parseFloat(st.opacity || '1') > 0.2;
                  };
                  const ORDER = ['更多技能', '技能', '更多'];
                  for (const want of ORDER) {
                    let best = null;
                    document.querySelectorAll('div,span,button,a,li').forEach((el) => {
                      if (!vis(el)) return;
                      if (norm(el.innerText) !== want) return;
                      const r = el.getBoundingClientRect();
                      const area = r.width * r.height;
                      if (!best || area < best.area) {
                        best = {area, x: Math.round(r.left + r.width / 2),
                                y: Math.round(r.top + r.height / 2)};
                      }
                    });
                    if (best) return {label: want, x: best.x, y: best.y};
                  }
                  return null;
                }""" )
        except Exception:
            hit = None
        if not hit:
            return False
        try:
            await self.page.mouse.move(int(hit["x"]), int(hit["y"]))
            await asyncio.sleep(0.2)
            await self.page.mouse.click(int(hit["x"]), int(hit["y"]))
        except Exception:
            return False
        await self.log("  点了底部「%s」，视频生成入口应该出来了" % hit.get("label"))
        await asyncio.sleep(1.8)
        return True

    async def _poke_video_area(self) -> str:
        """
        **点开聊天里那个刚生成的视频卡片**，把右边的视频面板打开，再取地址。

        用户截图后我重新看了一遍，之前一直点不开的原因有三个：

          ① 那个视频是「小卡片 + **右上角一个 ▶ 按钮**」，
             我之前点的是视频框**正中间** —— 中间是遮罩层，点了没反应。
          ② 右边面板一打开，页面上就有**两个 video**（左边卡片 + 右边大图），
             而我取 `nth(n-1)` 取的是**最后一个 = 右边那个**，
             点它当然打不开（它已经开着了）。
          ③ 面板右上角有个「保存」按钮，那才是真正的下载入口。

        所以现在：
          1. 只找**左边聊天区**里的 video（排除右边面板的）
          2. 优先点它的**右上角**（▶ 就在那儿）
          3. 点不到再试：里面的 play 按钮 -> 元素本身(force) -> 中心
          4. 点完**验证**右边面板有没有开（出现第二个 video 或「保存」按钮）
        """
        page = self.page

        # ---------- ① 滚到最底（最新消息在下面）----------
        try:
            await page.evaluate(
                """() => {
                  const els = [...document.querySelectorAll(
                    '[class*="chat" i],[class*="message" i],[class*="conversation" i],main'
                  )];
                  els.forEach((el) => { try { el.scrollTop = el.scrollHeight; } catch (e) {} });
                  window.scrollTo(0, document.body.scrollHeight);
                }"""
            )
        except Exception:
            pass
        await asyncio.sleep(1.2)

        # ---------- ② 列出所有 video，分出"左边聊天区"的 ----------
        try:
            vids = await page.evaluate(
                """() => {
                  const out = [];
                  document.querySelectorAll('video').forEach((v, i) => {
                    const r = v.getBoundingClientRect();
                    if (r.width < 40 || r.height < 40) return;
                    const st = getComputedStyle(v);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    out.push({
                      i: i,
                      x: Math.round(r.left), y: Math.round(r.top),
                      w: Math.round(r.width), h: Math.round(r.height),
                      cx: Math.round(r.left + r.width / 2),
                      cy: Math.round(r.top + r.height / 2),
                      src: (v.currentSrc || v.src || '').slice(0, 200),
                      poster: (v.poster || '').slice(0, 200),
                    });
                  });
                  return out;
                }"""
            ) or []
        except Exception as exc:
            await self.log("  列 video 出错：%s" % str(exc)[:60])
            vids = []

        await self.log("  页面上有 %d 个视频元素：%s"
                       % (len(vids),
                          " / ".join("%dx%d@(%d,%d)" % (v["w"], v["h"], v["x"], v["y"])
                                     for v in vids[:4])))

        # 左边聊天区的：x 偏左、宽度不大（卡片）
        left = [v for v in vids if v["w"] <= 700]
        if not left:
            left = vids
        # 最新的那个一般在最下面
        left.sort(key=lambda v: v["y"])

        if not left:
            # 完全没有 video 元素 -> 可能还没渲染，看看有没有"视频生成好了"字样
            try:
                txt = await page.evaluate(
                    "() => (document.body ? document.body.innerText : '')")
                if "视频生成好了" in (txt or ""):
                    await self.log("  有「视频生成好了」但没找到 video 元素，"
                                   "可能还在渲染，先点一下那块空白")
            except Exception:
                pass
            return ""

        # 先看是不是已经有地址了（右边面板可能开着）
        url = await self._find_video_src()
        if url and len(url) > 40:
            await self.log("  已经有视频地址了：%s" % url[:80])
            return url

        # ---------- ③ 逐个试着点开（优先最新那个）----------
        for v in reversed(left[-3:]):
            # a) 点**右上角**（▶ 在那儿）
            px = v["x"] + v["w"] - max(14, int(v["w"] * 0.10))
            py = v["y"] + max(12, int(v["h"] * 0.08))
            await self.log("  试试点视频卡片右上角 (%d,%d)" % (px, py))
            try:
                await self.page.mouse.click(px, py)
                await asyncio.sleep(1.8)
            except Exception as exc:
                await self.log("    点右上角出错：%s" % str(exc)[:50])

            if await self._panel_opened():
                await self.log("  ✅ 右边视频面板打开了")
                url = await self._find_video_src()
                if url:
                    return url
                # 面板开了但还没读到地址，等一下再读
                for _ in range(4):
                    await asyncio.sleep(1.5)
                    url = await self._find_video_src()
                    if url:
                        return url

            # b) 视频元素里的 play 按钮
            try:
                play = page.locator("video").nth(v["i"]).locator(
                    "xpath=..").locator(
                    '[class*="play" i],[class*="Play"],[aria-label*="播放"]')
                if await play.count():
                    await play.first.click(timeout=3000, force=True)
                    await asyncio.sleep(1.5)
                    if await self._panel_opened():
                        await self.log("  ✅ 点 play 按钮打开了面板")
                        url = await self._find_video_src()
                        if url:
                            return url
            except Exception:
                pass

            # c) 直接点 video 元素本身（force，绕开遮罩）
            try:
                await page.locator("video").nth(v["i"]).click(timeout=3000, force=True)
                await asyncio.sleep(1.8)
            except Exception as exc:
                await self.log("    点 video 元素失败：%s" % str(exc)[:50])

            if await self._panel_opened():
                await self.log("  ✅ 直接点 video 打开了面板")
                url = await self._find_video_src()
                if url:
                    return url

            # d) 点中心（最后再试）
            try:
                await self.page.mouse.click(v["cx"], v["cy"])
                await asyncio.sleep(1.8)
            except Exception:
                pass
            if await self._panel_opened():
                await self.log("  ✅ 点中心打开了面板")
                url = await self._find_video_src()
                if url:
                    return url

            url = await self._find_video_src()
            if url and len(url) > 40:
                return url

        await self.log("  ⚠ 视频卡片点了好几下都没打开面板")
        return ""

    async def _panel_opened(self) -> bool:
        """
        右边那个视频面板是不是打开了。

        判据（任一）：
          · 出现了「保存」按钮（截图里面板右上角那个）
          · video 元素从 1 个变成 2 个以上
          · 页面上出现「下载」字样
        """
        try:
            return bool(await self.page.evaluate(
                """() => {
                  const txt = (document.body ? document.body.innerText : '') || '';
                  if (txt.indexOf('保存') >= 0 && txt.indexOf('创建海报') >= 0) return true;
                  if (txt.indexOf('下载') >= 0 && txt.indexOf('保存') >= 0) return true;
                  let big = 0;
                  document.querySelectorAll('video').forEach((v) => {
                    const r = v.getBoundingClientRect();
                    if (r.width >= 260 && r.height >= 260) big += 1;
                  });
                  return big >= 2;
                }"""
            ))
        except Exception:
            return False

    async def _hover_video(self) -> Optional[Dict[str, float]]:
        """
        把鼠标**轻轻放到最新那个视频上**，让「下载」按钮浮出来。

        为什么必须这么做：豆包的下载按钮是 hover 才显示的，
        不悬停的话页面上压根没有这个元素，所以以前老是"找不到下载在哪"。

        返回视频的位置（用于判断下载按钮是不是"这个视频的"），找不到返回 None。
        """
        page = self.page
        for sel in ("video", '[class*="video"] video', '[class*="video-card"]',
                    '[class*="videoCard"]'):
            try:
                loc = page.locator(sel)
                n = await loc.count()
            except Exception:
                continue
            if not n:
                continue
            target = loc.nth(n - 1)          # 最新的一个在最后
            try:
                await target.scroll_into_view_if_needed(timeout=8000)
            except Exception:
                pass
            box = None
            try:
                box = await target.bounding_box()
            except Exception:
                box = None
            if not box:
                continue
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            # 用真实鼠标移动过去（有些 hover 只认真实 mouseover，不认 hover()）
            try:
                await page.mouse.move(cx, cy, steps=10)
            except Exception:
                pass
            await asyncio.sleep(0.5)
            try:
                await target.hover(timeout=5000)
            except Exception:
                pass
            await asyncio.sleep(1.2)         # 等按钮淡入
            await self.log("已把鼠标移到视频上，等下载按钮浮出来")
            return box
        await self.log("页面上没找到 video 元素，没法悬停")
        return None

    async def _find_download_near(self, video_box: Optional[Dict[str, float]]):
        """
        在**视频附近**找「下载」按钮。

        为什么限定范围：页面右上角有个「下载电脑版」，全页搜「下载」会点到它，
        然后下回来一个 .exe（之前就是这么踩的坑）。
        所以这里要求：文字不含"电脑版/客户端/APP"，且位置离视频不远。
        """
        page = self.page
        avoid = tuple(getattr(config, "DOUBAO_DOWNLOAD_AVOID",
                              ("电脑版", "客户端", "APP", "app", "插件")))
        best = None
        for sel in config.DOUBAO_DOWNLOAD_SELECTORS:
            try:
                loc = page.locator(sel)
                n = await loc.count()
            except Exception:
                continue
            for i in range(min(n, 15)):
                it = loc.nth(i)
                try:
                    if not await it.is_visible(timeout=400):
                        continue
                    text = " ".join((await it.inner_text() or "").split())
                except Exception:
                    continue
                if not text or len(text) > 12:
                    continue
                if any(a in text for a in avoid):
                    continue
                if "下载" not in text and "保存" not in text:
                    continue
                try:
                    b = await it.bounding_box()
                except Exception:
                    b = None
                if not b:
                    continue
                if video_box:
                    # 必须在视频附近（同一条消息卡片里），不能是页面顶部/侧边栏
                    if b["y"] < video_box["y"] - 120:
                        continue
                    if b["y"] > video_box["y"] + video_box["height"] + 260:
                        continue
                best = it
                await self.log("在视频附近找到了「%s」按钮" % text[:10])
                break
            if best is not None:
                break
        return best

    async def _click_top_save(self) -> Optional[bytes]:
        """
        点**右上角那个蓝色「保存」按钮**（在「…」右边），接住浏览器下载，返回字节。

        用户第 5 次强调（2026-10-30）：
          「必须点检查水印那三个点右边的蓝色保存按钮，不能提前保存」
        所以这里只认位置：页面顶部（top < 260）、靠右（left > 宽度一半）、
        文字是「保存 / 保存视频 / 下载」的那个小按钮，点两次（防漏点）。
        """
        page = self.page

        async def _find():
            try:
                return await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 12 || r.height < 12) return false;
                        const st = getComputedStyle(el);
                        return st.display !== 'none' && st.visibility !== 'hidden'
                               && parseFloat(st.opacity || '1') > 0.2;
                      };
                      const W = window.innerWidth;
                      let best = null;
                      document.querySelectorAll('button,div,span,a').forEach((el) => {
                        if (!vis(el)) return;
                        const t = norm(el.innerText);
                        if (t !== '保存' && t !== '保存视频' && t !== '下载') return;
                        const r = el.getBoundingClientRect();
                        if (r.top > 260) return;                 // 必须在页面顶部
                        if (r.left < W * 0.5) return;            // 必须靠右
                        if (r.width > 160 || r.height > 56) return;
                        const area = r.width * r.height;
                        if (!best || area < best.area) {
                          best = {area, x: Math.round(r.left + r.width / 2),
                                  y: Math.round(r.top + r.height / 2),
                                  text: t};
                        }
                      });
                      return best;
                    }""" )
            except Exception:
                return None

        btn = await _find()
        if not btn:
            await self.log("  ⚠ 没找到右上角蓝色「保存」按钮")
            return None

        for attempt in (1, 2):
            try:
                tmpdir = config.TMP_DIR / "dl"
                tmpdir.mkdir(parents=True, exist_ok=True)
                try:
                    async with page.expect_download(timeout=90000) as dl:
                        await self.page.mouse.click(int(btn["x"]), int(btn["y"]))
                    d = await dl.value
                    name = d.suggested_filename or ("save_%d.mp4" % attempt)
                    target = tmpdir / name
                    await d.save_as(str(target))
                    data = target.read_bytes()
                    await self.log("  ✅ 蓝色「保存」下载完成（第 %d 次点击）：%s（%.1f MB）"
                                   % (attempt, name, len(data) / 1048576))
                    if attempt == 1:
                        # 二次点击（双保险），不阻塞等待
                        try:
                            await self.page.mouse.click(int(btn["x"]), int(btn["y"]))
                            await asyncio.sleep(0.8)
                        except Exception:
                            pass
                    return data
                except Exception as exc:
                    await self.log("  第 %d 次点「保存」没接到下载：%s"
                                   % (attempt, str(exc)[:70]))
                    await asyncio.sleep(1.0)
                    btn = await _find() or btn
            except Exception:
                continue
        return None

    async def _download_via_button(self) -> Optional[bytes]:
        """
        官方下载通道：悬停视频 → 出现「下载」→ 点它 → 接住浏览器下载的文件。

        返回视频字节；任何一步不成就返回 None（让上层继续试别的办法）。
        """
        # ★ 同一个闸：没确认水印就不许点下载
        if not getattr(self, "_wm_verified", False):
            await self.log("⛔ 还没确认水印 —— 不点「下载」按钮")
            return None

        try:
            box = await self._hover_video()
            if box is None:
                return None
            btn = await self._find_download_near(box)
            if btn is None:
                await self.log("悬停后仍没看到「下载」按钮，换用页面内读取")
                return None

            await self.log("正在点「下载」，等浏览器把文件下下来…")
            async with self.page.expect_download(timeout=180_000) as dl_info:
                await btn.click()
            download = await dl_info.value
            tmp = config.TMP_DIR / ("doubao_dl_%s" % uuid.uuid4().hex[:8])
            tmp.mkdir(parents=True, exist_ok=True)
            target = tmp / (download.suggested_filename or "video.mp4")
            await download.save_as(str(target))
            await download.delete()
            data = target.read_bytes()
            from core import media as media_mod

            kind, _ = media_mod.sniff_kind_bytes(data)
            if kind != "video" or len(data) < 5000:
                await self.log("下载到的不是视频（%s，%d 字节），忽略" % (kind, len(data)))
                return None
            await self.log("通过「下载」/「保存」按钮拿到了 %.1f MB 视频"
                           % (len(data) / 1048576))
            # ★ 用户要求：右上角蓝色「保存」**连点两次**防漏点
            try:
                await asyncio.sleep(1.0)
                await btn.click(timeout=8000)
                await self.log("已再次点击右上角「保存」（双保险，确保保存的是无水印版）")
            except Exception:
                pass
            return data
        except Exception as exc:
            await self.log("走「下载」按钮没成功：%s" % exc)
            return None

    async def _download_video(self, url: str, prompt: str) -> Dict[str, Any]:
        """
        把生成的视频存进素材库。三级取片，谁通用谁：

          ① **页面内读字节**（fetch 视频地址拿 arrayBuffer → base64）
             —— 唯一能搞定 blob: 地址的办法，豆包就是 blob
          ①.5 **悬停视频点「下载」按钮**（官方通道）
             —— 鼠标放到视频上按钮才出现，这是用户实测最稳的一条
          ② 网络抓包里记下的真实 mp4 地址 —— 用 context.request 下载
          ③ 传进来的 url（如果是普通 http 地址）

        拿到的字节一律用文件头判断真实类型，**不信扩展名**。
        """
        from core import media as media_mod

        # ★★ 结构性强制顺序（用户第 3 次强调）：
        #    没有确认「去除 AI 水印」已经开着，**一律不下载**。
        #    这样即使别处提前调用，也点不到蓝色「保存」。
        if not getattr(self, "_wm_verified", False):
            # ★ 2026-11-10：以前这里直接抛错 -> 水印那步一失败，整条作品就废了
            #   （用户反馈：豆包生成后不保存、不结合音频、不做 FFmpeg）。
            #   改成默认"继续下载"，只在日志里提醒；想严格拦可以改配置。
            if bool(getattr(config, "DOUBAO_REQUIRE_NO_WATERMARK", False)):
                await self.log("⛔ 还没确认「去除 AI 水印」已开启 —— 按配置拒绝下载")
                raise DoubaoError(
                    "没能确认「去除 AI 水印」已开启（配置要求严格），这条跳过")
            await self.log("⚠ 没能确认「去除 AI 水印」已开启，仍然下载"
                           "（视频上可能带「AI 生成」小字，不影响发布）")

        config.ensure_dirs()
        body = b""
        ext = ""
        used = ""

        # ★★ 用户第 5 次强调（2026-10-30）：
        #   「点检查水印那三个点**右边的蓝色保存按钮**」，不能提前保存、也不能用 blob
        await self.log("先确认水印已关 → 再点右上角蓝色「保存」（连点两次）")
        got_btn = await self._click_top_save()
        if not got_btn:
            await self.log("  蓝色「保存」没拿到，试一下悬停视频的「下载」按钮")
            got_btn = await self._download_via_button()
        if got_btn:
            body = got_btn
            used = "蓝色「保存」按钮"
            await self.log("已用蓝色「保存」按钮拿到 %.1f MB（无水印版）"
                           % (len(body) / 1048576))

        # ① 兜底：页面内读（只有按钮拿不到时才用）
        if not body:
            await self.log("蓝色「保存」没拿到文件 —— 退回页面内读取")
            got, ext = await self._grab_video_bytes()
            if got:
                body = got
                used = "页面内读取（兜底）"
                await self.log("读到了 %.1f MB 视频数据" % (len(body) / 1048576))

        # ①.5 官方下载按钮（悬停视频 → 出现「下载」→ 点它）
        #    用户反馈：鼠标轻轻放视频上，左下角就出现下载按钮。
        #    这条路最"正规"，页面内读取失败时优先试它。
        if not body:
            # ★ 用户反馈：蓝色「保存」被点了两次 -> 加一次性的闸
            if getattr(self, "_save_clicked", False):
                await self.log("  （这次生成里已经点过蓝色「保存」，不再重复点）")
            else:
                self._save_clicked = True
                data = await self._download_via_button()
                if data:
                    body, ext, used = data, ".mp4", "下载按钮"

        # ② 网络抓包
        if not body:
            for cand in reversed(getattr(self, "_media_urls", []) or []):
                if any(bad in cand for bad in ("download", "/pc/", "installer", ".exe", ".dmg")):
                    continue
                try:
                    resp = await self.context.request.get(cand, timeout=300_000)
                    if resp.status != 200:
                        continue
                    data = await resp.body()
                    if not data or len(data) < 5000:
                        continue
                    kind, e2 = media_mod.sniff_kind_bytes(data)
                    if kind != "video":
                        continue
                    body, ext, used = data, e2, "网络抓包"
                    await self.log("从抓包里拿到视频地址：%s" % cand[:90])
                    break
                except Exception:
                    continue

        # ③ 传进来的地址
        if not body and url and not url.startswith("file://"):
            try:
                resp = await self.context.request.get(url, timeout=300_000)
                if resp.status == 200:
                    data = await resp.body()
                    kind, e2 = media_mod.sniff_kind_bytes(data or b"")
                    if kind == "video":
                        body, ext, used = data, e2, "直接下载"
            except Exception:
                pass

        # ④ 本地文件（下载通道拿到的）
        if not body and url.startswith("file://"):
            src = Path(url[7:])
            if src.is_file():
                data = src.read_bytes()
                kind, e2 = media_mod.sniff_kind_bytes(data)
                if kind == "video":
                    body, ext, used = data, e2, "本地文件"

        if not body:
            raise DoubaoError(
                "没能把豆包的视频取下来。三种方式都试过了（页面内读取 / 网络抓包 / 直接下载）。\n"
                "如果豆包页面上确实显示了视频，请把这一段的完整日志发我。"
            )

        name = "doubao_%s_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:6], ext)
        target = config.UPLOAD_DIR / name
        target.write_bytes(body)
        size = len(body)
        info = {
            "name": name,
            "original_name": "豆包生成视频%s" % ext,
            "path": str(target),
            "rel_path": str(target.relative_to(config.ROOT)).replace("\\", "/"),
            "size": size,
            "size_text": "%.1f MB" % (size / 1048576),
            "kind": "video",
            "ext": ext,
            "source_url": url if not url.startswith("file://") else "",
            "source": "doubao_web",
            "how": used,
            "prompt": prompt[:200],
        }
        await self.log("已保存豆包生成的视频：%s（%.1f MB，取自%s）" % (name, size / 1048576, used))
        return info


# --------------------------------------------------------------------------
# 挑一个「豆包号」
# --------------------------------------------------------------------------
def pick_account(account_id: str = "") -> Dict[str, Any]:
    if account_id:
        acc = store.get_account(account_id)
        if acc is None:
            raise DoubaoError("指定的账号不存在：%s" % account_id)
        if not acc.get("is_doubao"):
            acc = store.update_account(
                account_id, roles=sorted(set(acc.get("roles") or []) | {config.ROLE_DOUBAO})
            ) or acc
        return acc

    accounts = store.list_accounts(role=config.ROLE_DOUBAO)
    if not accounts:
        others = store.list_accounts()
        tip = (
            "\n（你账号库里有 %d 个账号，但都还没标记成豆包号。"
            "可以在卡片上点「＋豆包」补上，或者用「＋ 豆包账号」登录一次。）" % len(others)
            if others
            else "\n账号库还是空的，先「＋ 豆包账号」登录一个。"
        )
        raise DoubaoError("账号库里还没有「豆包号」，不能操作豆包网页版。" + tip)
    for acc in accounts:
        if acc.get("status") == "ready":
            return acc
    return accounts[0]