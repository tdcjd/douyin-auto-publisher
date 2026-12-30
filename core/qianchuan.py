# -*- coding: utf-8 -*-
"""
巨量千川「全域投放」自动化（需求2）。

用户确认的规则：
  · 每组各自选一个千川号
  · 每发一个作品跑一次（独立功能里由队列调度）
  · 作品先发出去，千川失败不影响已发布的作品
  · 「已添加 x/30」到上限 -> 打标识 + 停
  · 净成交ROI 不填默认 99；投放日预算 不填默认 300
  · 计划名称 = 商品名称（不是页面默认名）
  · 登录失效 -> 标记需要重新登录 + 停

流程（按用户截图逐步确认）：
  ① 打开千川 -> 悬停「竞价投放」-> 点「全域投放」
  ② 「推商品」->「+ 投放商品」->「+ 添加商品」
  ③ 商品列表只勾第 1 个 -> 右下「确定」（同时读商品名）
  ④ 填净成交ROI（默认99）-> 填投放日预算（默认300）
  ⑤ 「自选投放素材」->「选择商品」-> 选刚加的商品
  ⑥ 「添加视频」-> 选第 1 个视频 -> 「确定」
  ⑦ 计划名称填商品名 -> 点「发布计划」
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, Optional

import config

TXT_ALL = ("全域投放", "全域推广")
TXT_TUI = ("推商品",)
TXT_CREATE = ("投放商品",)
TXT_ADD = ("添加商品",)
TXT_SELF = ("自选投放素材",)
TXT_PICK_GOODS = ("选择商品",)
TXT_ADD_VIDEO = ("添加视频",)
TXT_PUBLISH = ("发布计划",)
TXT_CONFIRM = ("确定", "确认")
TXT_ROI = ("净成交ROI", "ROI目标")
TXT_BUDGET = ("投放日预算", "日预算")
TXT_PLAN_NAME = ("计划名称",)


class QCError(Exception):
    """千川自动化失败（不影响已发布的作品）。"""


class QCNoRetry(QCError):
    """这类失败**不要从头重跑**（重跑也是白跑，还浪费你时间）。"""


class QCLoginExpired(QCError):
    """千川登录态失效。"""


class QCLimitReached(QCError):
    """「已添加 x/30」到上限。"""


JS_CLICK_BY_TEXT = """
([txts, n]) => {
  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
  const want = txts.map(norm);
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
  };
  const hits = [];
  document.querySelectorAll('div,span,a,button,li,label').forEach((el) => {
    if (!vis(el)) return;
    const t = norm(el.innerText);
    if (!t || t.length > 14) return;
    for (const w of want) {
      if (t === w || (t.indexOf(w) >= 0 && t.length <= w.length + 6)) {
        const inner = el.querySelector('div,span,a,button');
        if (inner && norm(inner.innerText) === t) return;
        hits.push(el);
        return;
      }
    }
  });
  if (hits.length <= n) return false;
  hits[n].click();
  return true;
}
"""

JS_SKIP_GUIDE = """
() => {
  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden'
      && st.opacity !== '0' && parseInt(st.zIndex || '0', 10) >= 0;
  };
  // ⚠ 绝不能点「取消/暂不/退出」 —— 那会触发「确定退出并放弃创建全域投放吗？」
  const WANT = ['跳过', '我知道了', '知道了', '以后再说'];
  const all = [...document.querySelectorAll('div,span,a,button,li')];
  for (const w of WANT) {
    // 取"文字正好是它"的最内层元素
    const hits = all.filter((el) => vis(el) && norm(el.innerText) === w);
    if (!hits.length) continue;
    // 优先那些在弹窗（z-index 高 / position fixed）里的
    hits.sort((a, b) => {
      const ca = getComputedStyle(a).position;
      const cb = getComputedStyle(b).position;
      const sa = (ca === 'fixed' || ca === 'absolute') ? 0 : 1;
      const sb = (cb === 'fixed' || cb === 'absolute') ? 0 : 1;
      if (sa !== sb) return sa - sb;
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      return ra.top - rb.top;
    });
    const r = hits[0].getBoundingClientRect();
    return {word: w, x: Math.round(r.left + r.width / 2),
            y: Math.round(r.top + r.height / 2)};
  }
  return null;
}
"""


JS_PICK_BY_HINT = """
([hints, tagFilter, maxLen]) => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').replace(/：/g, ':').trim();
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
  };
  const want = hints.map(norm);
  let hits = [...document.querySelectorAll(tagFilter || 'div,span,input,button')]
    .filter((el) => {
      if (!vis(el)) return false;
      const t = norm(el.innerText || el.value || el.placeholder || '');
      if (!t) return false;
      if (maxLen && t.length > maxLen) return false;
      return want.some((w) => t.indexOf(w) >= 0);
    });
  if (!hits.length) return null;
  hits.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    if (Math.abs(ra.top - rb.top) > 12) return ra.top - rb.top;
    return ra.left - rb.left;
  });
  const el = hits[0];
  const r = el.getBoundingClientRect();
  // 点最内层子元素（文字节点所在的 span），这样事件才落到正确目标
  const inner = el.querySelector('span,button,input') || el;
  const rr = inner.getBoundingClientRect();
  const ev = (ty) => new MouseEvent(ty, {bubbles: true, cancelable: true,
    clientX: rr.left + rr.width / 2, clientY: rr.top + rr.height / 2});
  inner.dispatchEvent(ev('mousedown'));
  inner.dispatchEvent(ev('mouseup'));
  inner.click();
  return {t: norm(el.innerText || el.value || el.placeholder || '').slice(0, 30),
          x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
}
"""


JS_FIRST_ROW_CHECKBOX = """
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden' && st.opacity !== '0';
  };
  // ① 找第一个商品缩略图（右侧面板里的大图）
  const thumbs = [...document.querySelectorAll('img,video')].filter((el) => {
    if (!vis(el)) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 60 && r.height >= 60
      && r.left > window.innerWidth * 0.30 && r.top > 120;
  });
  if (!thumbs.length) {
    return {ok: false, why: 'no-thumb', w: window.innerWidth};
  }
  thumbs.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    if (Math.abs(ra.top - rb.top) > 14) return ra.top - rb.top;
    return ra.left - rb.left;
  });
  const tr = thumbs[0].getBoundingClientRect();
  const cy = tr.top + tr.height / 2;

  // ② 找和这个缩略图**同一行**的小方框（复选框）
  const squares = [...document.querySelectorAll('input,span,div,i,label')]
    .filter((el) => {
      if (!vis(el)) return false;
      const r = el.getBoundingClientRect();
      if (r.width < 8 || r.width > 30) return false;
      if (Math.abs(r.width - r.height) > 6) return false;
      const c = r.top + r.height / 2;
      if (Math.abs(c - cy) > Math.max(30, tr.height * 0.5)) return false;
      // 在缩略图左边
      if (r.left > tr.left) return false;
      return st_ok(el);
    });
  function st_ok(el) {
    const st = getComputedStyle(el);
    return st.borderRadius !== '50%';
  }
  squares.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    return rb.left - ra.left;      // 最靠右（最贴近缩略图）的那个
  });
  if (squares.length) {
    const r = squares[0].getBoundingClientRect();
    return {ok: true, via: 'square',
            x: Math.round(r.left + r.width / 2),
            y: Math.round(r.top + r.height / 2)};
  }
  // ③ 没找到方框：直接点缩略图左边一点
  return {ok: true, via: 'row-left',
          x: Math.round(tr.left - 28), y: Math.round(cy)};
}
"""


JS_PICK_FIRST_PRODUCT = """
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  let boxes = [...document.querySelectorAll(
    'input[type=checkbox], .aux-checkbox, [class*=checkbox]'
  )].filter((el) => vis(el) && el.getBoundingClientRect().top > 120);
  if (!boxes.length) return false;
  boxes.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    if (Math.abs(ra.top - rb.top) > 12) return ra.top - rb.top;
    return ra.left - rb.left;
  });
  boxes[0].click();
  return true;
}
"""

JS_PICK_FIRST_VIDEO = """
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 40) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  const vids = [...document.querySelectorAll('video,img')].filter(vis);
  if (!vids.length) return false;
  vids.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    if (Math.abs(ra.top - rb.top) > 12) return ra.top - rb.top;
    return ra.left - rb.left;
  });
  vids[0].click();
  return true;
}
"""

JS_READ_FIRST_PRODUCT_TITLE = """
() => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').replace(/：/g, ':').trim();
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 10) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  const rows = [...document.querySelectorAll('div,li,tr')]
    .filter((el) => vis(el) && norm(el.innerText).indexOf('ID:') >= 0);
  if (!rows.length) return '';
  rows.sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    if (Math.abs(ra.top - rb.top) > 12) return ra.top - rb.top;
    return ra.left - rb.left;
  });
  const txt = norm(rows[0].innerText);
  return txt.split(/ID:|价格/)[0].trim().slice(0, 60);
}
"""

JS_FILL_NEAR_LABEL = """
([labels, val]) => {
  const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 20 || r.height < 10) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden';
  };
  const want = labels.map(norm);

  // ① 找标签（文字包含关键词、且不太长）
  let label = null;
  const cands = [...document.querySelectorAll('div,span,label,p')];
  for (const w of want) {
    for (const el of cands) {
      if (!vis(el)) continue;
      const t = norm(el.innerText);
      if (!t || t.length > 16) continue;
      if (t.indexOf(w) >= 0) { label = el; break; }
    }
    if (label) break;
  }
  if (!label) return {ok: false, why: 'no-label'};

  // ② 找所有文本框，选**离标签最近**的那个
  //    ⚠ 以前是按 DOM 往上找容器再取第一个 input ——
  //      容器一膨胀就取到了上面的 ROI 框，于是日预算填进了 ROI。
  const inputs = [...document.querySelectorAll(
    'input:not([type=checkbox]):not([type=radio]):not([type=hidden]), textarea'
  )].filter(vis);
  if (!inputs.length) return {ok: false, why: 'no-input'};

  const lr = label.getBoundingClientRect();
  const lx = lr.right, ly = lr.top + lr.height / 2;
  let best = null, bestD = 1e18;
  for (const el of inputs) {
    const r = el.getBoundingClientRect();
    const cx = r.left, cy = r.top + r.height / 2;
    const dy = Math.abs(cy - ly);
    if (dy > 60) continue;                       // 不在同一行附近，跳过
    const dx = Math.max(0, cx - lx);             // 只在标签右边找
    const d = dx + dy * 3;                       // 同一行优先
    if (d < bestD) { bestD = d; best = el; }
  }
  if (!best) return {ok: false, why: 'no-near-input'};

  const el = best;
  el.focus();
  el.click();
  const setter = Object.getOwnPropertyDescriptor(
    window.HTMLInputElement.prototype, 'value').set;
  setter.call(el, String(val));
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
  el.blur();
  return {ok: true, value: el.value};
}
"""


def _frames_of(page):
    """主页面 + 所有 iframe（千川右侧面板经常在 iframe 里）。"""
    out = [page]
    try:
        for f in page.frames:
            if f is not page and f not in out:
                out.append(f)
    except Exception:
        pass
    return out


async def _click_text(page, texts, *, nth: int = 0, timeout: int = 8000,
                      log: Optional[Callable] = None) -> bool:
    """
    按可见文字点元素（千川页面结构常变，按文字点最稳）。

    ★ 2026-10-26：千川的「推商品」标签/商品面板**可能在某层 iframe 里**，
      只在主页面找会「没找到「推商品」」。现在逐个 frame 试。
    """
    for _fr in _frames_of(page):
        try:
            loc = _fr.get_by_text(texts[0], exact=True)
            if await loc.count() > nth:
                await loc.nth(nth).click(timeout=timeout)
                return True
        except Exception:
            pass
        try:
            if await _fr.evaluate(JS_CLICK_BY_TEXT, [list(texts), int(nth)]):
                return True
        except Exception:
            pass
    return False


JS_CLOSE_IMAGE_MODAL = """
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 8 || r.height < 8) return false;
    const st = getComputedStyle(el);
    return st.display !== 'none' && st.visibility !== 'hidden'
      && st.opacity !== '0';
  };
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  // 找"大块居中"的弹窗容器（宽>360 且高>240，水平居中）
  const boxes = [...document.querySelectorAll('div,section')].filter((el) => {
    if (!vis(el)) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 360 || r.height < 240) return false;
    const cx = r.left + r.width / 2;
    return Math.abs(cx - window.innerWidth / 2) < r.width / 2 + 40;
  });
  for (const box of boxes) {
    const r = box.getBoundingClientRect();
    // 候选项：×、close、svg，位置在容器下半部分或右上角
    const cands = [...box.querySelectorAll('div,span,button,i,svg,a')]
      .filter((el) => {
        if (!vis(el) || el === box) return false;
        const rr = el.getBoundingClientRect();
        if (rr.width < 10 || rr.width > 60) return false;
        if (Math.abs(rr.width - rr.height) > 22) return false;
        const txt = norm(el.innerText || el.textContent);
        const cls = String(el.className && el.className.baseVal !== undefined
          ? el.className.baseVal : (el.className || ''));
        const looksClose = txt === '×' || txt === 'x' || txt === 'X'
          || txt === '✕' || txt === '✖'
          || /close/i.test(cls);
        if (!looksClose) return false;
        // 只认容器下部（用户截图：× 在图片下方中间）或右上角
        const inBottom = rr.top > r.top + r.height * 0.62;
        const inTopRight = rr.left > r.left + r.width * 0.82
          && rr.top < r.top + r.height * 0.25;
        return inBottom || inTopRight;
      });
    if (!cands.length) continue;
    // 优先"下部中间"那个
    cands.sort((a, b) => {
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      const da = Math.abs((ra.left + ra.width / 2) - (r.left + r.width / 2));
      const db = Math.abs((rb.left + rb.width / 2) - (r.left + r.width / 2));
      return da - db;
    });
    const t = cands[0].getBoundingClientRect();
    return {x: Math.round(t.left + t.width / 2),
            y: Math.round(t.top + t.height / 2),
            text: norm(box.innerText).slice(0, 24)};
  }
  return null;
}
"""


class QianchuanClient:
    def __init__(self, page, ctx, log, account_id: str = ""):
        self.page = page
        self.ctx = ctx
        self._log = log
        self.account_id = account_id
        self.product_title = ""

    def _pages(self):
        """这个账号上下文里的所有页面（含新开的标签页/窗口）。"""
        out = [self.page]
        try:
            for pg in self.ctx.pages:
                if pg not in out:
                    out.append(pg)
        except Exception:
            pass
        return out

    def _active_page(self):
        """
        挑"当前该操作"的页面。

        ★ 千川点「添加商品」经常**新开一个标签页/窗口**放商品列表，
          只在原来那一页里找永远找不到 —— 这就是"等了 8 秒还是空的"。
          这里优先选**非空白、URL 含 qianchuan** 的最新页面。
        """
        best = self.page
        try:
            cands = []
            for pg in self._pages():
                try:
                    u = str(pg.url or "")
                except Exception:
                    continue
                if not u or u == "about:blank":
                    continue
                if "qianchuan" in u or "oceanengine" in u:
                    cands.append(pg)
            if cands:
                best = cands[-1]      # 最新的那个
        except Exception:
            pass
        return best

    async def _sync_page(self, wait_new: float = 4.0):
        """等一下有没有新窗口冒出来，有就切过去。"""
        before = len(self._pages())
        for _ in range(int(wait_new / 0.4)):
            await asyncio.sleep(0.4)
            if len(self._pages()) > before:
                break
        pg = self._active_page()
        if pg is not self.page:
            try:
                await pg.bring_to_front()
            except Exception:
                pass
            await self.log("  切到新打开的页面：%s" % str(pg.url)[:70])
            self.page = pg
        return self.page

    async def _shot(self, tag: str) -> str:
        """
        截图存到 data/logs/，返回路径。

        用户问："你是找不到还是无法识别图片？"
        诚实回答：我看不到画面，只读文字。所以关键时刻**存一张截图**，
        你一眼就能确认页面到底停在哪儿，我也能对着它改。
        """
        try:
            out = config.LOG_DIR / ("qc_%s_%s.png"
                                    % (tag, time.strftime("%H%M%S")))
            out.parent.mkdir(parents=True, exist_ok=True)
            await self.page.screenshot(path=str(out), full_page=False)
            await self.log("  📷 截图：%s" % out)
            return str(out)
        except Exception as exc:
            await self.log("  （截图失败：%s）" % str(exc)[:50])
            return ""

    async def log(self, msg: str) -> None:
        self._log(msg)

    # ---------------- 登录 ----------------
    async def is_logged_in(self) -> bool:
        try:
            txt = await self.page.evaluate(
                "() => (document.body ? document.body.innerText : '').slice(0, 4000)")
        except Exception:
            return False
        txt = txt or ""
        if "登录" in txt and ("验证码" in txt or "扫码" in txt):
            return False
        return ("竞价投放" in txt) or ("投放" in txt and "数据" in txt) or ("ID:" in txt)

    async def ensure_login(self, cancel=None, interactive: bool = False) -> None:
        try:
            await self.page.goto(config.QC_HOME, wait_until="domcontentloaded",
                                 timeout=60_000)
        except Exception:
            pass
        for _ in range(6):
            if cancel is not None and cancel.is_set():
                raise QCError("已停止")
            await asyncio.sleep(2.5)
            if await self.is_logged_in():
                await self.log("  ✅ 千川已登录")
                return
        if interactive:
            await self.log("  ⚠ 千川没登录 —— 请点登录页底部的抖音按钮扫码…")
            for _ in range(100):
                if cancel is not None and cancel.is_set():
                    raise QCError("已停止")
                await asyncio.sleep(3)
                if await self.is_logged_in():
                    await self.log("  ✅ 千川扫码登录成功")
                    return
        raise QCLoginExpired("千川还没登录（请到账号页重新扫码）")

    # ---------------- 上限 ----------------
    async def _profile_from_menu(self):
        """点右上角头像，从弹出的菜单里读昵称 / 头像 / 账户ID（顶部读不到时的兜底）。"""
        page = self.page
        nick = av = aid = ""
        try:
            box = await page.evaluate(
                """() => {
                  const W = window.innerWidth;
                  let best = null;
                  document.querySelectorAll('div,span,img').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.top > 120 || r.left < W * 0.6) return;
                    if (r.width < 18 || r.width > 120 || r.height < 18 || r.height > 120) return;
                    const t = (el.innerText || '').trim();
                    const isImg = el.tagName === 'IMG';
                    if (!isImg && (!t || t.length > 20)) return;
                    if (!best || r.width > best.w) {
                      best = {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2), w: r.width};
                    }
                  });
                  return best;
                }""" )
            if box:
                await page.mouse.click(int(box["x"]), int(box["y"]))
                await asyncio.sleep(1.2)
                data = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                      const out = {};
                      const body = norm(document.body ? document.body.innerText : '');
                      const m = body.match(/ID[:：]?\\s*(\\d{6,})/);
                      if (m) out.advertiser_id = m[1];
                      const BAD = ['退出', '设置', '切换', '帮助', '消息', '通知',
                                   '账户', '余额', '充值', '返回', '首页'];
                      const cands = [...document.querySelectorAll('div,span')]
                        .filter((el) => {
                          const r = el.getBoundingClientRect();
                          if (r.width < 24 || r.height < 12) return false;
                          const t = norm(el.innerText);
                          if (!t || t.length < 2 || t.length > 20) return false;
                          if (t.indexOf('ID') >= 0) return false;
                          if (BAD.some((b) => t.indexOf(b) >= 0)) return false;
                          return true;
                        });
                      if (cands.length) out.nickname = norm(cands[0].innerText);
                      return out;
                    }""" )
                if isinstance(data, dict):
                    nick = str(data.get("nickname") or "")
                    aid = str(data.get("advertiser_id") or "")
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
        except Exception:
            pass
        return nick, av, aid

    async def _dismiss_qc_popups(self) -> int:
        """
        关掉千川常见的挡路弹窗：
          · 「2026千川乘方 · 投放宝典」 -> 点弹窗里/下方的 ×
          · 「以下全域投放授权已失效」  -> 点「我知道了」
          · 其它「我知道了 / 知道了」  -> 点掉
        返回关掉了几个。
        """
        page = self.page
        n = 0
        try:
            txt = await page.evaluate(
                """() => (document.body ? document.body.innerText : '')""") or ""
        except Exception:
            return 0

        # ① 「我知道了」类
        for label in ("我知道了", "知道了", "我知道了！", "我已知晓"):
            if label in txt:
                try:
                    loc = page.get_by_text(label, exact=True)
                    if await loc.count():
                        await loc.first.click(timeout=2500)
                        await asyncio.sleep(0.8)
                        await self.log("  已点弹窗「%s」" % label)
                        n += 1
                except Exception:
                    pass
                break

        # ② 投放宝典 / 乘方广告：点 × 关掉
        if any(k in txt for k in ("投放宝典", "千川乘方", "立即查看")):
            clicked = False
            for sel in ("div[role=dialog] button", ".semi-modal-close",
                        ".byted-modal-close", "[class*=close]"):
                try:
                    locs = page.locator(sel)
                    cnt = await locs.count()
                    for k in range(min(cnt, 6)):
                        el = locs.nth(k)
                        try:
                            if not await el.is_visible():
                                continue
                            await el.click(timeout=2000)
                            clicked = True
                            break
                        except Exception:
                            continue
                    if clicked:
                        break
                except Exception:
                    continue
            if not clicked:
                try:
                    pos = await page.evaluate(
                        """() => {
                          const W = window.innerWidth, H = window.innerHeight;
                          return {x: Math.round(W / 2), y: Math.round(H - 60)};
                        }""" )
                    await page.mouse.click(int(pos["x"]), int(pos["y"]))
                    clicked = True
                except Exception:
                    pass
            if clicked:
                await asyncio.sleep(1.0)
                await self.log("  已关掉「投放宝典」弹窗（点了 ×）")
                n += 1
        return n

    async def _probe_name_extra(self) -> Dict[str, Any]:
        """
        再找一遍昵称：页面标题 / 「账户名称」那一行 / 右上角第一行短文字。
        （新加的千川号刚登录时页面还没渲染完，容易读不到）
        """
        out: Dict[str, Any] = {}
        page = self.page
        for _try in range(1, 4):
            try:
                d = await page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                      const out = {};
                      const body = norm(document.body ? document.body.innerText : '');

                      // ① 账户名称：xxx / 账户名：xxx / 昵称：xxx
                      const m = body.match(/账户名称[:：]?\\s*([^\\s，,。]{2,24})/)
                             || body.match(/账户名[:：]?\\s*([^\\s，,。]{2,24})/)
                             || body.match(/昵称[:：]?\\s*([^\\s，,。]{2,24})/);
                      if (m) out.nickname = m[1];

                      // ② 账户ID
                      const mi = body.match(/ID[:：]?\\s*(\\d{6,})/);
                      if (mi) out.advertiser_id = mi[1];

                      // ③ 页面标题里常带「xxx-巨量千川」
                      if (!out.nickname && document.title) {
                        const t = norm(document.title).split(/[-_|–]/)[0].trim();
                        if (t && t.length >= 2 && t.length <= 24
                            && t.indexOf('千川') < 0 && t.indexOf('登录') < 0) {
                          out.nickname = t;
                        }
                      }
                      return out;
                    }""" )
                if isinstance(d, dict):
                    for k, v in d.items():
                        if v and not out.get(k):
                            out[k] = v
                if out.get("nickname"):
                    break
            except Exception:
                pass
            await asyncio.sleep(2.0)
        return out

    async def capture_profile(self) -> Dict[str, Any]:
        """
        从千川页面读：**头像 URL + 昵称 + 账户ID（ID: 后面那串）**。

        用户反馈：千川号登录后头像和昵称识别不到。
        以前登录流程根本没去读页面，直接用了占位昵称。
        这里读右上角那块用户信息（头像 img + 昵称文字 + ID）。
        """
        info: Dict[str, Any] = {}
        # ★ 2026-11-01：先处理可能挡住的弹窗（投放宝典/授权失效），再读资料
        try:
            await self._dismiss_qc_popups()
        except Exception:
            pass
        try:
            data = await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').replace(/：/g, ':').trim();
                  const out = {};
                  // ① 账户ID：页面上 "ID: 1835xxx"
                  const body = norm(document.body ? document.body.innerText : '');
                  const m = body.match(/ID[:：]\\s*(\\d{6,})/);
                  if (m) out.advertiser_id = m[1];
                  // ② 头像：右上角区域里最大的圆形/方形小图
                  const imgs = [...document.querySelectorAll('img')].filter((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 18 || r.width > 80) return false;
                    if (Math.abs(r.width - r.height) > 8) return false;
                    if (r.top > 90) return false;               // 只在顶部
                    if (!el.src || el.src.indexOf('data:') === 0) return false;
                    return true;
                  });
                  if (imgs.length) {
                    imgs.sort((a, b) => b.getBoundingClientRect().width
                                        - a.getBoundingClientRect().width);
                    out.avatar = imgs[0].src;
                  }
                  // ③ 昵称：紧挨着头像右边的那段短文字
                  if (imgs.length) {
                    const ar = imgs[0].getBoundingClientRect();
                    const cands = [...document.querySelectorAll('div,span')]
                      .filter((el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 20 || r.height < 10) return false;
                        if (r.left < ar.right - 4) return false;
                        if (Math.abs((r.top + r.height / 2) - (ar.top + ar.height / 2)) > 26)
                          return false;
                        const t = norm(el.innerText);
                        return t && t.length >= 1 && t.length <= 16
                          && t.indexOf('ID') < 0 && t.indexOf('ID:') < 0;
                      });
                    if (cands.length) {
                      cands.sort((a, b) => {
                        const ra = a.getBoundingClientRect();
                        const rb = b.getBoundingClientRect();
                        return ra.left - rb.left;
                      });
                      out.nickname = norm(cands[0].innerText);
                    }
                  }
                  return out;
                }"""
            )
            if isinstance(data, dict):
                info.update({k: v for k, v in data.items() if v})

                # ★ 兜底：右上角整块文字（昵称） + 顶部最大的头像图
                if not (info.get("nickname") and info.get("avatar")):
                    try:
                        _extra = await self.page.evaluate("""() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
                          const out = {};
                          const blocks = [...document.querySelectorAll('div,span,a')]
                            .filter((el) => {
                              const r = el.getBoundingClientRect();
                              if (r.width < 60 || r.height < 16) return false;
                              if (r.top > 90 || r.left < window.innerWidth * 0.55) return false;
                              if (getComputedStyle(el).display === 'none') return false;
                              const t = norm(el.innerText);
                              return t.length >= 2 && t.length <= 40;
                            });
                          for (const el of blocks) {
                            const t = norm(el.innerText);
                            const first = t.split(' ')[0] || '';
                            if (first && first.indexOf('ID') < 0) { out.nickname = first; break; }
                          }
                          let best = null, bw = 0;
                          document.querySelectorAll('img').forEach((el) => {
                            const r = el.getBoundingClientRect();
                            if (r.top > 90 || r.width < 16 || r.width > 96) return;
                            if (!el.src || el.src.indexOf('data:') === 0) return;
                            if (r.width > bw) { bw = r.width; best = el.src; }
                          });
                          if (best) out.avatar = best;
                          return out;
                        }""")
                        if isinstance(_extra, dict):
                            for k, v in _extra.items():
                                if v and not info.get(k):
                                    info[k] = v
                    except Exception:
                        pass
        except Exception as exc:
            await self.log("  （读千川账号信息失败：%s）" % str(exc)[:60])
        # ★ 顶部读不到昵称/头像时，点开头像菜单再读一次
        try:
            if not (info.get("nickname") and info.get("avatar")):
                _n2, _a2, _i2 = await self._profile_from_menu()
                if _n2 and not info.get("nickname"):
                    info["nickname"] = _n2
                if _a2 and not info.get("avatar"):
                    info["avatar"] = _a2
                if _i2 and not info.get("advertiser_id"):
                    info["advertiser_id"] = _i2
        except Exception:
            pass
        # ★ 还没有昵称 → 再等一等、刷新一次、换几种方式读
        if not info.get("nickname"):
            for _round in range(1, 3):
                try:
                    await asyncio.sleep(2.5)
                    await self._probe_name_extra()
                    _ex = await self._probe_name_extra()
                    if _ex:
                        for k, v in _ex.items():
                            if v and not info.get(k):
                                info[k] = v
                    if info.get("nickname"):
                        break
                    await self.log("  （第 %d 次还没读到千川号名称，刷新页面再读）" % _round)
                    await self.page.reload(wait_until="domcontentloaded", timeout=60000)
                    await asyncio.sleep(4.0)
                except Exception:
                    pass

        # ★ 兜底：实在读不到就按账户ID起个名字，避免账号卡片是空的
        if not info.get("nickname"):
            _aid = str(info.get("advertiser_id") or "").strip()
            info["nickname"] = ("千川号" + _aid[-4:]) if _aid else "千川号"
            await self.log("  ⚠ 没读到千川号名称，先用「%s」占位（可在账号上改名）"
                           % info["nickname"])

        if info.get("nickname"):
            await self.log("  千川账号：%s" % info["nickname"])
        if info.get("advertiser_id"):
            await self.log("  账户ID：%s" % info["advertiser_id"])
        return info

    async def check_limit(self) -> bool:
        try:
            txt = await self.page.evaluate(
                "() => (document.body ? document.body.innerText : '')") or ""
        except Exception:
            return False
        import re

        m = re.search(r"已添加[：:\s]*(\d+)\s*/\s*(\d+)", txt)
        if not m:
            return False
        try:
            return int(m.group(1)) >= int(m.group(2))
        except Exception:
            return False

    # ---------------- 主流程 ----------------
    async def run_campaign_batch(self, roi: float = 0, budget: float = 0,
                                 douyin_nickname: str = "", cancel=None,
                                 dry_run: bool = False,
                                 count: int = 1) -> Dict[str, Any]:
        """
        一轮投 **count 个商品**：投完一个回到千川首页，再走一遍完整投放流程。

        每一轮会选「第 i 个商品」（i 从 0 开始），所以多个商品不会重复投同一个。
        """
        import asyncio as _a

        total = max(1, int(count or 1))
        done = []
        last = {}
        for i in range(total):
            if cancel is not None and cancel.is_set():
                break
            await self.log("")
            await self.log("======== 第 %d/%d 个商品 ========" % (i + 1, total))
            try:
                res = await self.run_campaign(roi=roi, budget=budget,
                                              douyin_nickname=douyin_nickname,
                                              cancel=cancel, dry_run=dry_run,
                                              product_index=i)
                done.append(res)
                last = res or {}
                await self.log("  ✅ 第 %d/%d 个完成：%s"
                               % (i + 1, total, (res or {}).get("product_title") or ""))
            except Exception as exc:
                await self.log("  ⚠ 第 %d/%d 个失败（继续下一个）：%s"
                               % (i + 1, total, str(exc)[:90]))
            if i + 1 < total:
                # ★ 回首页，重新走一遍流程
                try:
                    await self.log("  回千川首页，准备下一个商品…")
                    pg = self._active_page()
                    await pg.goto(config.QC_HOME,
                                  wait_until="domcontentloaded", timeout=60000)
                    await _a.sleep(4.5)
                    try:
                        await self._dismiss_qc_popups()
                    except Exception:
                        pass
                except Exception as exc:
                    await self.log("  ⚠ 回首页失败：%s" % str(exc)[:60])
        ok = len(done)
        out = dict(last or {})
        out.update({"ok": ok > 0, "count_done": ok, "count_total": total})
        await self.log("  本轮共完成 %d/%d 个商品" % (ok, total))
        return out

    async def run_campaign(self, roi: float = 0, budget: float = 0,
                           douyin_nickname: str = "",
                           cancel=None,
                           dry_run: bool = False,
                           product_index: int = 0) -> Dict[str, Any]:
        roi = float(roi or 0) or float(config.QC_ROI_DEFAULT)
        budget = float(budget or 0) or float(config.QC_BUDGET_DEFAULT)
        await self.log("  【千川】开始全域投放（ROI=%g，日预算=%g 元）"
                       % (roi, budget))

        def _ck():
            if cancel is not None and cancel.is_set():
                raise QCError("已停止")

        await self.ensure_login(cancel=cancel)

        # ★ 开跑前先清掉挡路弹窗（投放宝典 / 授权失效 / 我知道了）
        try:
            _dn = await self._dismiss_qc_popups()
            if _dn:
                await self.log("  （开跑前清掉了 %d 个弹窗）" % _dn)
                await asyncio.sleep(0.6)
        except Exception:
            pass

        # ① 悬停「竞价投放」->「全域投放」
        _ck()
        try:
            await self.page.get_by_text("竞价投放", exact=True).first.hover(timeout=6000)
            await asyncio.sleep(1.2)
        except Exception:
            try:
                await self.page.mouse.move(300, 48)
                await asyncio.sleep(0.8)
            except Exception:
                pass
        if not await _click_text(self.page, TXT_ALL, log=self.log):
            try:
                await self.page.get_by_text("竞价投放", exact=True).first.hover(
                    timeout=6000)
                await asyncio.sleep(1.5)
            except Exception:
                pass
            if not await _click_text(self.page, TXT_ALL, log=self.log):
                raise QCError("没点成「全域投放」")
        await asyncio.sleep(4.0)
        await self._dismiss_guide()
        await self.log("  ① 已进入全域投放")


        # ② 推商品 -> 投放商品 -> 添加商品
        _ck()
        await self._dismiss_exit_dialog()
        async def _click_retry(texts, what: str, tries: int = 4,
                               wait: float = 3.0) -> bool:
            """
            点一个步骤按钮，**多点几次、边滚边等**。

            用户反馈：报「没找到投放商品」——其实是页面还在加载就去找了。
            """
            for _i in range(1, tries + 1):
                if await _click_text(self.page, texts, log=self.log):
                    await self.log("  点了「%s」（第 %d 次）" % (what, _i))
                    return True
                # 滚一下再找（按钮可能在视口外）
                try:
                    await self.page.evaluate(
                        "() => { window.scrollBy(0, 300); "
                        "document.querySelectorAll('div').forEach("
                        "el => { if (el.scrollHeight > el.clientHeight + 200) "
                        "el.scrollTop += 300; }); }")
                except Exception:
                    pass
                await self.log("  第 %d 次没找到「%s」，等 %.0f 秒再看"
                               % (_i, what, wait))
                await asyncio.sleep(wait)
            try:
                await self._shot("step_%s_fail" % what)
            except Exception:
                pass
            return False

        if not await _click_retry(TXT_TUI, "推商品"):
            raise QCError("没找到「推商品」")
        await asyncio.sleep(2.5)
        await self._dismiss_guide()
        if not await _click_retry(TXT_CREATE, "投放商品"):
            raise QCError("没找到「投放商品」")
        await asyncio.sleep(2.5)
        await self._dismiss_guide()
        # ★ 用户要求（2026-11-02）：**先点「投放商品」进投放页，再选抖音号**
        if (douyin_nickname or "").strip():
            await self.log("  进入投放页后再选投放对象：%s" % douyin_nickname)
            try:
                from core import qc_big

                _okp = await qc_big.pick_douyin_by_nickname(
                    self._active_page(), douyin_nickname.strip(), self.log)
            except Exception as _pe:
                _okp = False
                await self.log("  选抖音号出错：%s" % str(_pe)[:60])
            if not _okp:
                # ★ 先看看是不是「确认要修改抖音号」弹窗没点掉导致的
                try:
                    if await self._confirm_change_douyin():
                        await asyncio.sleep(1.5)
                        _okp = True
                        await self.log("  点掉弹窗后继续")
                except Exception:
                    pass
            if not _okp:
                await self._shot("big_pick_douyin_fail")
                raise QCNoRetry("大千川号没选中要投放的小千川号「%s」"
                                % douyin_nickname)
            await self.log("  ✅ 已选中投放对象：%s" % douyin_nickname)
            # ★ 可能会弹「确认要修改抖音号吗？」→ 点蓝色「确认」
            try:
                if await self._confirm_change_douyin():
                    await asyncio.sleep(1.5)
            except Exception:
                pass

        # ★ 万一「确认要修改抖音号」弹窗还挂着，先点掉，否则添加商品点不到
        try:
            if await self._confirm_change_douyin():
                await asyncio.sleep(1.0)
        except Exception:
            pass

        if not await _click_retry(TXT_ADD, "添加商品"):
            raise QCError("没找到「添加商品」")
        await asyncio.sleep(2.0)
        await self._sync_page(4.0)        # ★ 商品面板可能在新标签页
        await self._dismiss_guide()
        await asyncio.sleep(1.0)
        await self.log("  ② 已打开商品选择弹窗")

        if await self.check_limit():
            raise QCLimitReached("千川「已添加」已达上限")

        # ③ 读商品名 + 勾第 1 个 -> 确定
        _ck()
        self.product_title = await self._read_first_product_title()
        if self.product_title:
            await self.log("  商品名称：%s" % self.product_title[:40])
        # ★ 用户说明（2026-11-02）：已投过的商品会从列表里消失，
        #   所以每一轮**都选列表里的第 1 个**才是对的（不要按序号跳）。
        if int(product_index or 0) > 0:
            await self.log("  已投过的商品会从列表消失 → 这一轮仍然选列表里的第 1 个")
        if not await self._pick_first_product():
            raise QCError("商品列表里没勾到商品")
        await asyncio.sleep(1.0)
        if not await _click_text(self.page, TXT_CONFIRM, log=self.log):
            raise QCError("商品弹窗里的「确定」没点到")
        await asyncio.sleep(3.0)
        await self._dismiss_guide()
        await self.log("  ③ 已添加第 1 个商品")

        # ④ ROI + 日预算（录制数据：第 1 个 input=ROI，第 2 个 input=预算）
        _ck()
        _rb = await self._fill_roi_budget(roi, budget)
        if _rb.get("roi") and _rb.get("budget"):
            await self.log("  ④ ROI=%g，日预算=%g ✅" % (roi, budget))
        else:
            await self.log("  ⚠ ROI/预算没填全（读回：%s）" % (_rb.get("values"),))

        await self._dismiss_guide()
        # ⑤ 自选投放素材（**必须点成功**，否则下面根本没有"选择商品"）
        _ck()
        await self._dismiss_exit_dialog()
        _card_ok = False
        for _c in range(1, 4):
            _card_ok = await self._click_self_material()
            if _card_ok:
                break
            await self.log("  ⚠ 第 %d 次点「自选投放素材」没生效，再点一次" % _c)
            await asyncio.sleep(1.5)
        if not _card_ok:
            await self._shot("self_material_fail")
            await self.log("  ❌ 没点上「自选投放素材」—— 下面不会出现「选择商品」")
            raise QCNoRetry("没点上「自选投放素材」")

        _material_ok = False
        if await self._pick_material_product():
            _material_ok = True
            await self.log("  ⑤ 已选投放素材商品")
        else:
            await self.log("  ❌ 素材商品没选中")

        # ⑥ 添加视频 —— **必须先选中素材商品**，否则按钮是灰的（用户强调）
        _ck()
        if not _material_ok:
            await self.log("  ⏭ 没选中素材商品，**不点「添加视频」**（点了也是空的）")
            await self.log("     这一条先停在这儿，**不会从头重跑**（重跑也白跑）")
            raise QCNoRetry("素材商品没选中，无法继续添加视频")
        if await self._add_video():
            await self.log("  ⑥ 已添加视频")
        else:
            await self.log("  ⚠ 没添加成功视频（继续，看能不能发布）")

        # ⑥.5 计划名称：把默认名**替换**成商品名（只这一步，不再加视频）
        if not self.product_title:
            try:
                self.product_title = await self._read_first_product_title()
            except Exception:
                pass
        if self.product_title:
            # ★ 计划名去重：同名会被平台拒，自动加 02/03…（最多 10 次）
            # ★ 2026-11-02 用户要求：计划名 = 小康-投放账号昵称-商品名
            _who = (douyin_nickname or "").strip() or (getattr(self, "_target_name", "") or "")
            _base_src = "%s-%s-%s" % ("小康", _who, self.product_title) if _who \
                else "%s-%s" % ("小康", self.product_title)
            _base = _base_src[:44]
            _set_ok = False
            for _n in range(1, 11):
                _try_name = _base if _n == 1 else ("%s%02d" % (_base[:46], _n))
                if await self._set_plan_name(_try_name[:50]):
                    _set_ok = True
                    if _n > 1:
                        await self.log("  计划名重名 → 已改成：%s" % _try_name[:50])
                    break
                await self.log("  ⚠ 第 %d 次设计划名没成功（%s）" % (_n, _try_name[:30]))
                await asyncio.sleep(0.6)
            if not _set_ok:
                await self.log("  ⚠ 计划名称没替换成功（页面仍是默认名，可能重名）")
        else:
            await self.log("  ⚠ 没读到商品名，计划名称保持页面默认")

        # ⑦ 发布计划（按钮在最下面，先滚到底）
        _ck()
        if dry_run:
            # ★ 演练模式：表单都填好了，但**不点发布**（不花钱）
            try:
                await self._shot("dry_run_ready")
            except Exception:
                pass
            await self.log("  🧪 演练模式：表单已填完（商品/ROI/预算/素材/视频/计划名），"
                           "**没有点「发布计划」**")
            await self.log("     确认无误后，把「演练模式」去掉再跑一次就会真发布")
            return {"ok": True, "dry_run": True, "roi": roi, "budget": budget,
                    "product_title": self.product_title, "report": {}}
        try:
            import asyncio as _aa
            _pgx = self._active_page()
            await _pgx.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            await _aa.sleep(1.0)
            await _pgx.evaluate(
                "() => { [...document.querySelectorAll('div')]"
                ".filter(el => el.scrollHeight > el.clientHeight + 200)"
                ".forEach(el => { el.scrollTop = el.scrollHeight; }); }")
            await _aa.sleep(1.0)
        except Exception:
            pass
        if not await _click_text(self._active_page(), TXT_PUBLISH, log=self.log):
            await self._shot("publish_fail")
            raise QCError("没找到「发布计划」（已截图）")
        await asyncio.sleep(4.0)
        await self.log("  ⑦ 已点「发布计划」")

        # ★ 用户截图（2026-10-27）：点发布后会弹
        #   「为保证全域投放的唯一性，温馨提示您…」对话框，
        #   右下角有蓝色「确认发布」。**弹了就点它，没弹就不管**。
        _confirmed = await self._click_confirm_publish()
        if _confirmed:
            await self.log("  ⑦.1 已点弹窗里的「确认发布」")
        else:
            await self.log("  ⑦.1 没有弹「确认发布」的框，继续")

        # ★ 确认发布没点上 = 计划没提交成功，直接报错（别让上层以为成功）
        if not _confirmed:
            try:
                _txt = await self._active_page().evaluate(
                    """() => (document.body ? document.body.innerText : '')""") or ""
            except Exception:
                _txt = ""
            _has_dlg = ("确认发布" in _txt) or ("全域投放的唯一性" in _txt)
            if _has_dlg:
                await self._shot("confirm_publish_stuck")
                raise QCError("「确认发布」弹窗没点掉，计划没提交（已截图）")

        # ★ 提交后先等 10 秒再读报表/关窗口
        await self._wait_before_close(10.0)

        report = {}
        try:
            report = await self.read_report()
        except Exception:
            report = {}
        return {"ok": True, "roi": roi, "budget": budget,
                "product_title": self.product_title, "report": report}

    # ---------------- 细节动作 ----------------
    async def _confirm_change_douyin(self) -> bool:
        """
        点掉「确认要修改抖音号吗？」里的蓝色「确认」。

        真实结构（用户录制第 6 步）：
            div.ovui-modal__footer > div.ovui-modal__footer-btn-box > button.ovui-button

        做法：遍历所有页面/所有 iframe → 在**弹窗 footer** 里找「确认/确定」按钮点它；
        都失败就对该页面按 **Enter**（弹窗默认按钮就是确认）。
        """
        import asyncio as _a

        async def _pairs():
            out = []
            for pg in self._pages():
                try:
                    for fr in pg.frames:
                        out.append((pg, fr))
                except Exception:
                    pass
            return out

        # ① 等弹窗出现（最多 10 秒）
        target = None
        for _i in range(12):
            for pg, fr in await _pairs():
                try:
                    txt = await fr.evaluate(
                        """() => (document.body ? document.body.innerText : '')""") or ""
                except Exception:
                    continue
                if "确认要修改抖音号" in txt or "清空已选商品" in txt:
                    target = (pg, fr)
                    break
            if target:
                break
            await _a.sleep(0.8)
        if not target:
            return False

        pg, fr = target
        await self.log("  弹出「确认要修改抖音号吗？」—— 点弹窗里的「确认」")

        async def _text() -> str:
            try:
                return str(await fr.evaluate(
                    """() => (document.body ? document.body.innerText : '')""") or "")
            except Exception:
                return ""

        # ② 弹窗 footer 里的主按钮（最准）
        for _try in range(1, 4):
            for sel in ("div.ovui-modal__footer button.ovui-button--primary",
                        "div.ovui-modal__footer button",
                        "div.oc-modal-wrap button.ovui-button--primary",
                        "div.ovui-modal button.ovui-button--primary"):
                try:
                    loc = fr.locator(sel)
                    cnt = await loc.count()
                    for k in range(cnt):
                        el = loc.nth(k)
                        try:
                            if not await el.is_visible():
                                continue
                            t = (await el.inner_text() or "").strip()
                            if t.replace(" ", "") not in ("确认", "确定", "确认修改"):
                                continue
                            await el.click(timeout=4000)
                            await _a.sleep(1.4)
                            if "确认要修改抖音号" not in (await _text()):
                                await self.log("  已点「确认」（弹窗按钮 %s）" % sel.split()[0])
                                return True
                        except Exception:
                            continue
                except Exception:
                    continue

            # ③ 任意「确认」按钮
            try:
                loc = fr.get_by_role("button", name="确认", exact=True)
                if await loc.count():
                    await loc.last.click(timeout=3000)
                    await _a.sleep(1.4)
                    if "确认要修改抖音号" not in (await _text()):
                        await self.log("  已点「确认」（角色按钮）")
                        return True
            except Exception:
                pass

            # ④ 回车（弹窗默认按钮就是确认）
            try:
                await pg.keyboard.press("Enter")
                await _a.sleep(1.4)
                if "确认要修改抖音号" not in (await _text()):
                    await self.log("  已按回车确认（弹窗默认按钮）")
                    return True
            except Exception:
                pass

            await _a.sleep(1.0)

        # ⑤ 最后再试一次：点弹窗最右下的按钮
        try:
            pos = await fr.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, '');
                  let best = null;
                  document.querySelectorAll('button').forEach((el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 20 || r.height < 14) return;
                    const t = norm(el.innerText);
                    if (t !== '确认' && t !== '确定') return;
                    if (!best || r.top > best.top || (r.top === best.top && r.left > best.left)) {
                      best = {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2), top: r.top};
                    }
                  });
                  return best;
                }""" )
            if pos:
                await pg.mouse.click(int(pos["x"]), int(pos["y"]))
                await _a.sleep(1.5)
                if "确认要修改抖音号" not in (await _text()):
                    await self.log("  已点最下面的「确认」按钮")
                    return True
        except Exception:
            pass

        await self.log("  ⚠ 「确认要修改抖音号」弹窗没点掉（已截图）")
        try:
            await self._shot("confirm_change_douyin_fail")
        except Exception:
            pass
        return False

    async def _frame_text(self, fr) -> str:
        try:
            return str(await fr.evaluate(
                """() => (document.body ? document.body.innerText : '')""") or "")
        except Exception:
            return ""

    async def _click_confirm_publish(self) -> bool:
        """
        点「发布计划」后弹的二次确认 → 点蓝色「确认发布」（**绝不点取消**）。

        ★ 2026-11-02 修：弹窗有时在 iframe 里、而且要等几秒才出来；
          以前只找 4 次（不到 7 秒）就放弃 → 结果窗口被关掉、计划没建成。
          现在：最多等 20 秒，遍历所有页面 + 所有 iframe，点完还校验弹窗消失。
        """
        import asyncio as _a

        async def _pairs():
            out = []
            for pg in self._pages():
                try:
                    for fr in pg.frames:
                        out.append((pg, fr))
                except Exception:
                    pass
            return out

        async def _has_dialog() -> bool:
            for pg, fr in await _pairs():
                try:
                    t = await fr.evaluate(
                        """() => (document.body ? document.body.innerText : '')""") or ""
                except Exception:
                    continue
                if "确认发布" in t or "全域投放的唯一性" in t:
                    return True
            return False

        # ① 最多等 20 秒，等弹窗出现
        for _w in range(20):
            if await _has_dialog():
                break
            await _a.sleep(1.0)

        # ② 点「确认发布」（多种方式，多轮）
        for _try in range(1, 5):
            for pg, fr in await _pairs():
                # a) 文字定位
                try:
                    loc = fr.get_by_text("确认发布", exact=True)
                    n = await loc.count()
                    for k in range(min(n, 3)):
                        el = loc.nth(k)
                        try:
                            if not await el.is_visible():
                                continue
                            await el.click(timeout=5000)
                            await _a.sleep(2.5)
                            await self.log("  点了弹窗里的「确认发布」")
                            return True
                        except Exception:
                            continue
                except Exception:
                    pass
                # b) 角色按钮
                try:
                    loc = fr.get_by_role("button", name="确认发布", exact=True)
                    if await loc.count():
                        await loc.first.click(timeout=5000)
                        await _a.sleep(2.5)
                        await self.log("  点了「确认发布」（按钮定位）")
                        return True
                except Exception:
                    pass
                # c) 坐标：点弹窗最右下的按钮
                try:
                    pos = await fr.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '');
                          let best = null;
                          document.querySelectorAll('button,div,span').forEach((el) => {
                            const r = el.getBoundingClientRect();
                            if (r.width < 30 || r.height < 18) return;
                            if (r.width > 320 || r.height > 80) return;
                            const t = norm(el.innerText);
                            if (t !== '确认发布') return;
                            if (!best || r.left > best.left) {
                              best = {x: Math.round(r.left + r.width / 2),
                                      y: Math.round(r.top + r.height / 2),
                                      left: r.left};
                            }
                          });
                          return best;
                        }""" )
                    if pos:
                        await pg.mouse.click(int(pos["x"]), int(pos["y"]))
                        await _a.sleep(2.5)
                        await self.log("  点了「确认发布」（坐标）")
                        return True
                except Exception:
                    pass
            await _a.sleep(1.5)

        await self.log("  ⚠ 没点到「确认发布」（计划可能没提交成功）")
        try:
            await self._shot("confirm_publish_fail")
        except Exception:
            pass
        return False

    async def _wait_before_close(self, seconds: float = 10.0) -> None:
        """关窗口前先等一会儿，让最后一次点击/提交请求走完（用户要求 10 秒）。"""
        import asyncio as _a

        try:
            await self.log("  等待 %.0f 秒再做下一步（避免提前关窗口）…" % seconds)
        except Exception:
            pass
        await _a.sleep(float(seconds))

    async def _click_skip_any(self, limit: int = 3) -> int:
        """
        点掉页面上所有可见的「跳过」（引导提示框）。

        用户截图：投放中途弹「所选抖音号有【联盟合作】标签…」，
        右下角是「跳过」+「下一步」 → **只点跳过，绝不点下一步**。
        """
        import asyncio as _a

        clicked = 0
        for _ in range(max(1, limit)):
            hit = None
            for _pg in self._pages():
                try:
                    hit = await _pg.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                          const vis = (el) => {
                            const r = el.getBoundingClientRect();
                            if (r.width < 24 || r.height < 16) return false;
                            const st = getComputedStyle(el);
                            return st.display !== 'none' && st.visibility !== 'hidden'
                              && st.opacity !== '0';
                          };
                          const cands = [...document.querySelectorAll(
                            'button,div,span,a,i')].filter((el) => {
                            if (!vis(el)) return false;
                            const t = norm(el.innerText || el.textContent);
                            return t === '跳过' || t === '跳过引导' || t === '略过';
                          });
                          if (!cands.length) return null;
                          cands.sort((a, b) => {
                            const ra = a.getBoundingClientRect();
                            const rb = b.getBoundingClientRect();
                            return (ra.width * ra.height) - (rb.width * rb.height);
                          });
                          const r = cands[0].getBoundingClientRect();
                          return {x: Math.round(r.left + r.width / 2),
                                  y: Math.round(r.top + r.height / 2),
                                  t: norm(cands[0].innerText)};
                        }""")
                except Exception:
                    hit = None
                if hit:
                    try:
                        await _pg.mouse.click(hit["x"], hit["y"])
                        clicked += 1
                        await self.log("  已点「跳过」关掉引导弹窗")
                    except Exception:
                        pass
                    break
            if not hit:
                break
            await _a.sleep(1.5)
        return clicked

    async def _dismiss_exit_dialog(self) -> bool:
        """
        万一弹出「确定退出并放弃创建全域投放吗？」—— 点**「再想想」**留下来。

        用户截图确认：这种框出现时不能点「仍要退出」，否则整个投放计划就废了。
        """
        import asyncio as _a

        for _pg in self._pages():
            for _fr in _frames_of(_pg):
                try:
                    info = await _fr.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
                          const vis = (el) => {
                            const r = el.getBoundingClientRect();
                            if (r.width < 8 || r.height < 8) return false;
                            const st = getComputedStyle(el);
                            return st.display !== 'none' && st.visibility !== 'hidden';
                          };
                          const txt = norm(document.body ? document.body.innerText : '');
                          if (txt.indexOf('放弃创建') < 0 && txt.indexOf('确定退出') < 0) {
                            return null;
                          }
                          const hits = [...document.querySelectorAll(
                            'button,div,span,a')].filter((el) =>
                            vis(el) && norm(el.innerText) === '再想想');
                          if (!hits.length) return null;
                          const r = hits[0].getBoundingClientRect();
                          return {x: Math.round(r.left + r.width / 2),
                                  y: Math.round(r.top + r.height / 2)};
                        }""")
                except Exception:
                    info = None
                if info:
                    try:
                        await _pg.mouse.click(info["x"], info["y"])
                        await _a.sleep(1.0)
                        await self.log("  ✅ 出现了「确定退出」框 —— 已点「再想想」留下")
                        return True
                    except Exception:
                        pass
        return False

    async def _dismiss_guide(self, times: int = 4) -> int:
        """
        关掉千川的引导弹窗（「跳过 / 我知道了」）。

        ★ 用户截图里那个蓝底引导框会挡住「添加商品」等按钮，
          必须点掉。以前用 el.click() 点不到（可能是遮罩层拦了事件），
          现在改成**按坐标用鼠标真点**，并且遍历所有页面。
        """
        clicked = 0

        # ★ 用户截图（2026-10-27 第二次）：投放过程中会弹「所选抖音号有【联盟合作】…」
        #   这种蓝底引导框，右下角有「跳过」。**必须点跳过**，否则挡住后面的按钮。
        try:
            skipped = await self._click_skip_any()
            if skipped:
                clicked += skipped
                await asyncio.sleep(1.2)
        except Exception:
            pass

        # ★ 用户截图（2026-10-27）：打开千川会弹「2026千川乘方『投放宝典』上线」
        #   这种**整张图片**的广告弹窗，右下/下方中间有个 ×，必须点掉。
        for _pg in self._pages():
            try:
                _c = await _pg.evaluate(JS_CLOSE_IMAGE_MODAL)
            except Exception:
                _c = None
            if _c:
                try:
                    await _pg.mouse.click(_c["x"], _c["y"])
                    clicked += 1
                    await asyncio.sleep(1.2)
                    await self.log("  已关掉图片弹窗（点下面的 ×）")
                except Exception as _ce:
                    await self.log("  关图片弹窗失败：%s" % str(_ce)[:50])

        for _ in range(max(1, times)):
            info = None
            for _pg in self._pages():
                try:
                    info = await _pg.evaluate(JS_SKIP_GUIDE)
                except Exception:
                    info = None
                if info:
                    try:
                        await _pg.mouse.click(info["x"], info["y"])
                        clicked += 1
                        await self.log("  已跳过引导弹窗（点「%s」）"
                                       % info.get("word", "跳过"))
                    except Exception:
                        # 退一步：JS 直接点
                        try:
                            await _pg.evaluate(JS_CLICK_BY_TEXT,
                                               [["跳过"], 0])
                            clicked += 1
                        except Exception:
                            pass
                    break
            if not info:
                break
            await asyncio.sleep(1.2)
        return clicked

    async def _read_first_product_title(self) -> str:
        """读第 1 个商品名称（收紧过滤，别把页头文字当商品名）。"""
        try:
            txt = str(await self.page.evaluate(
                """() => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ')
                    .replace(/：/g, ':').trim();
                  const BAD = ['竞价投放', '品牌投放', '首页', '学堂', '成长伙伴',
                               '全部', '破圈尖货'];
                  const rows = [...document.querySelectorAll('div,li,span')]
                    .filter((el) => {
                      const r = el.getBoundingClientRect();
                      if (r.width < 60 || r.height < 12) return false;
                      if (getComputedStyle(el).display === 'none') return false;
                      const t = norm(el.innerText);
                      if (t.indexOf('ID:') < 0) return false;
                      if (t.length > 120) return false;       // 太长不要
                      if (t.indexOf('价格') < 0) return false; // 商品行才有价格
                      for (const b of BAD) if (t.indexOf(b) >= 0) return false;
                      return true;
                    });
                  if (!rows.length) return '';
                  rows.sort((a, b) => {
                    const ra = a.getBoundingClientRect();
                    const rb = b.getBoundingClientRect();
                    if (Math.abs(ra.top - rb.top) > 12) return ra.top - rb.top;
                    return ra.left - rb.left;
                  });
                  const t = norm(rows[0].innerText);
                  return t.split(/ID:|价格/)[0].trim().slice(0, 60);
                }""") or "")
            return txt
        except Exception:
            return ""

    async def _fill_text(self, labels, value) -> bool:
        """
        给某个标签旁的输入框填值，**填完读回来核对**。

        用户反馈：ROI 填了 99 没错，但「300」（日预算）跑到了 ROI 框里。
        原因是按 DOM 往上找容器时取到了表单的第一个 input。
        现在改成"离标签最近的输入框"，并且填完读回值确认。
        """
        want = str(int(value)) if float(value).is_integer() else str(value)
        try:
            res = await self.page.evaluate(JS_FILL_NEAR_LABEL,
                                           [list(labels), want])
        except Exception as exc:
            await self.log("    填 %s 出错：%s" % (labels[0], str(exc)[:50]))
            return False
        if not res or not res.get("ok"):
            return False
        got = str(res.get("value") or "").replace(",", "").strip()
        # 允许 "300" vs "300.0" 这种差异
        try:
            same = abs(float(got) - float(want)) < 1e-6
        except Exception:
            same = (got == want)
        if not same:
            await self.log("    ⚠ 填 %s 后读回是「%s」（期望 %s），当没填上"
                           % (labels[0], got, want))
            return False
        return True

    async def _pick_product_at(self, index: int = 0) -> bool:
        """
        选商品列表里的**第 index 个**（0 起）。

        用户要求（2026-11-02）：一轮投多个商品 → 第 1 个投完回首页，
        第 2 轮就选列表里的第 2 个，避免重复投同一个商品。
        """
        import asyncio as _a

        if index <= 0:
            return await self._pick_first_product()

        await self.log("  这次选商品列表里的第 %d 个" % (index + 1))
        for _try in range(1, 4):
            try:
                pos = await self.page.evaluate(
                    """(idx) => {
                      const vis = (el) => {
                        const r = el.getBoundingClientRect();
                        return r.width > 20 && r.height > 20;
                      };
                      // 先按商品卡片收集（录制里是 div.product-info）
                      let cards = [...document.querySelectorAll('div.product-info')]
                        .filter(vis);
                      if (!cards.length) {
                        cards = [...document.querySelectorAll('img')].filter(vis);
                      }
                      if (cards.length <= idx) return {n: cards.length};
                      const el = cards[idx];
                      const r = el.getBoundingClientRect();
                      return {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2),
                              n: cards.length};
                    }""", int(index))
            except Exception:
                pos = {}
            if not pos or not pos.get("x"):
                await self.log("  ⚠ 商品列表里没有第 %d 个（只有 %s 个）"
                               % (index + 1, (pos or {}).get("n")))
                return await self._pick_first_product()

            try:
                await self.page.mouse.click(int(pos["x"]), int(pos["y"]))
                await _a.sleep(1.5)
            except Exception:
                pass

            # 校验「已添加」>=1
            try:
                ok = bool(await self.page.evaluate(
                    """() => {
                      if ([...document.querySelectorAll('input[type=checkbox]')]
                          .some((el) => el.checked)) return true;
                      const t = (document.body ? document.body.innerText : '')
                        .replace(/\\s+/g, ' ');
                      const m = t.match(/已添加\\s*[:\\s]*(\\d+)/);
                      return !!(m && parseInt(m[1], 10) >= 1);
                    }""" ))
            except Exception:
                ok = False
            if ok:
                await self.log("  ✅ 已选中第 %d 个商品" % (index + 1))
                return True
            await _a.sleep(1.2)

        await self.log("  ⚠ 第 %d 个没选中，改用第 1 个" % (index + 1))
        return await self._pick_first_product()

    async def _pick_first_product(self) -> bool:
        """
        勾第 1 个商品 —— **严格按录制第 2 步**：
          div.radio > div.oc-checkbox > label.ovui-checkbox > div.ovui-checkbox__inner
        所以点的是 **.ovui-checkbox__inner**（最里面那个小白框），不是 input。
        """
        import asyncio as _a

        # 按录制里的容器优先级尝试
        CANDIDATES = [
            "div.radio .ovui-checkbox__inner",
            "div.oc-checkbox label.ovui-checkbox .ovui-checkbox__inner",
            "div.ovui-option .ovui-option__action .ovui-checkbox__inner",
        ]
        for _try in range(1, 4):
            for sel in CANDIDATES:
                try:
                    loc = self.page.locator(sel)
                    cnt = await loc.count()
                    if not cnt:
                        continue
                    it = loc.first
                    await it.scroll_into_view_if_needed(timeout=3000)
                    await it.click(timeout=4000)
                    await self.log("  点了商品复选框：%s（第 %d 个元素）"
                                   % (sel, cnt))
                except Exception as exc:
                    await self.log("  点 %s 失败：%s" % (sel, str(exc)[:40]))
                    continue
                await _a.sleep(1.2)
                # 校验：已添加 / 复选框状态
                ok = False
                try:
                    ok = bool(await self.page.evaluate(
                        """() => {
                          const norm = (s) => (s || '').replace(/\\s+/g, ' ')
                            .replace(/：/g, ':').trim();
                          if ([...document.querySelectorAll(
                              'input[type=checkbox]')].some((el) => el.checked))
                            return true;
                          const t = norm(document.body ? document.body.innerText : '');
                          const m = t.match(/已添加\\s*[:\\s]*(\\d+)/);
                          return !!(m && parseInt(m[1], 10) >= 1);
                        }"""))
                except Exception:
                    ok = False
                if ok:
                    await self.log("  ✅ 商品已勾选")
                    return True
                await self.log("  ⚠ 点了 %s 但没勾上，换下一个选择器" % sel)
            await _a.sleep(1.2)
        # ★ 录制第 8 步：直接**点商品图片/整行**也能选中（复选框有时点不到）
        await self.log("  复选框没选上，改用「点商品图片/整行」…")
        try:
            pos = await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 30 && r.height > 30;
                  };
                  let best = null;
                  document.querySelectorAll('div.product-info, div.oc-image, img').forEach((el) => {
                    if (!vis(el)) return;
                    const r = el.getBoundingClientRect();
                    if (r.top < 60) return;
                    const area = r.width * r.height;
                    if (!best || area > best.area) {
                      best = {x: Math.round(r.left + r.width / 2),
                              y: Math.round(r.top + r.height / 2), area: area};
                    }
                  });
                  return best;
                }""" )
            if pos:
                await self.page.mouse.click(int(pos["x"]), int(pos["y"]))
                await _a.sleep(1.5)
                ok2 = False
                try:
                    ok2 = bool(await self.page.evaluate(
                        """() => {
                          if ([...document.querySelectorAll(
                              'input[type=checkbox]')].some((el) => el.checked))
                            return true;
                          const t = (document.body ? document.body.innerText : '')
                            .replace(/\\s+/g, ' ');
                          const m = t.match(/已添加\\s*[:\\s]*(\\d+)/);
                          return !!(m && parseInt(m[1], 10) >= 1);
                        }""" ))
                except Exception:
                    ok2 = False
                if ok2:
                    await self.log("  ✅ 商品已选中（点的图片/整行）")
                    return True
                await self.log("  ⚠ 点图片后还是没选上")
        except Exception as exc:
            await self.log("  点商品图片出错：%s" % str(exc)[:60])

        await self._shot("product_fail")
        return False

    async def _pick_first_video(self) -> bool:
        """点视频列表第一个（优先 div.oc-video-player）。"""
        try:
            return bool(await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 80 && r.height > 80
                      && getComputedStyle(el).display !== 'none';
                  };
                  let cards = [...document.querySelectorAll(
                    'div.oc-video-player, div[class*=video-player]')].filter(vis);
                  if (!cards.length) {
                    cards = [...document.querySelectorAll(
                      'video, img.ovui-image__img')].filter(vis);
                  }
                  if (!cards.length) return false;
                  cards.sort((a, b) => {
                    const ra = a.getBoundingClientRect();
                    const rb = b.getBoundingClientRect();
                    if (Math.abs(ra.top - rb.top) > 12) return ra.top - rb.top;
                    return ra.left - rb.left;
                  });
                  const inner = cards[0].querySelector('video,img') || cards[0];
                  const r = inner.getBoundingClientRect();
                  const ev = (ty) => new MouseEvent(ty, {bubbles: true,
                    cancelable: true, clientX: r.left + r.width / 2,
                    clientY: r.top + r.height / 2});
                  inner.dispatchEvent(ev('mousedown'));
                  inner.dispatchEvent(ev('mouseup'));
                  inner.dispatchEvent(ev('click'));
                  return true;
                }"""))
        except Exception:
            return False

    async def _click_self_material(self) -> bool:
        """
        勾「自选投放素材」—— **严格按录制第 6 步**：
          div.oc-switch-card-item > div.oc-checkbox.oc-checkbox--blue
            > label.ovui-checkbox > div.ovui-checkbox__inner
        点的是卡片里的 **.ovui-checkbox__inner**（那个蓝色小勾）。
        """
        import asyncio as _a

        for _try in range(1, 4):
            done = False
            for sel in ("div.oc-switch-card-item .oc-checkbox--blue "
                        "label.ovui-checkbox .ovui-checkbox__inner",
                        "div.oc-switch-card-item .oc-checkbox--blue"):
                try:
                    loc = self.page.locator(sel)
                    cnt = await loc.count()
                    if not cnt:
                        continue
                    # 第二个卡片才是「自选投放素材」
                    it = loc.nth(1) if cnt > 1 else loc.first
                    await it.scroll_into_view_if_needed(timeout=4000)
                    await it.click(timeout=5000)
                    done = True
                    await self.log("  点了「自选投放素材」的复选框（%s，共 %d 个）"
                                   % (sel, cnt))
                    break
                except Exception as exc:
                    await self.log("  点 %s 失败：%s" % (sel, str(exc)[:50]))
            if not done:
                await self.log("  ⚠ 第 %d 次没点到「自选投放素材」复选框" % _try)
                await _a.sleep(1.2)
                continue

            await _a.sleep(1.8)
            present = False
            try:
                present = bool(await self.page.evaluate(
                    "() => (document.body.innerText || '')"
                    ".indexOf('选择要添加素材的商品') >= 0"))
            except Exception:
                present = False
            if present:
                await self.log("  ✅ 下面出现了「选择要添加素材的商品」")
                return True
            await self.log("  ⚠ 第 %d 次勾了但没有出现「选择商品」" % _try)
            await _a.sleep(1.0)
        return False

    async def _click_cost_mode(self) -> bool:
        """点「控成本投放」（录制第 10 步；之前整段代码都没有这一步）。"""
        for _try in range(1, 4):
            try:
                pos = await self._active_page().evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, '');
                      let best = null;
                      document.querySelectorAll('div,label,span,button').forEach((el) => {
                        const r = el.getBoundingClientRect();
                        if (r.width < 30 || r.height < 12) return;
                        if (norm(el.innerText) !== '控成本投放') return;
                        const area = r.width * r.height;
                        if (!best || area < best.area) {
                          best = {x: Math.round(r.left + r.width / 2),
                                  y: Math.round(r.top + r.height / 2), area: area};
                        }
                      });
                      return best;
                    }""" )
                if pos:
                    await self._active_page().mouse.click(int(pos["x"]), int(pos["y"]))
                    await asyncio.sleep(1.2)
                    await self.log("  已点「控成本投放」")
                    return True
            except Exception:
                pass
            try:
                loc = self._active_page().get_by_text("控成本投放", exact=True)
                if await loc.count():
                    await loc.first.click(timeout=4000)
                    await asyncio.sleep(1.2)
                    await self.log("  已点「控成本投放」（文字）")
                    return True
            except Exception:
                pass
            await asyncio.sleep(1.0)
        await self.log("  ⚠ 没点到「控成本投放」（可能默认就是它）")
        return False

    async def _fill_roi_budget(self, roi: float, budget: float) -> Dict[str, Any]:
        """第 1 个 input=ROI，第 2 个=日预算（录制第 11、12 步）。"""
        out = {"roi": False, "budget": False, "values": []}
        # ★ 录制第 10 步：先点「控成本投放」
        try:
            await self._click_cost_mode()
        except Exception:
            pass
        try:
            info = await self._active_page().evaluate(
                """([roiVal, budVal]) => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 40 || r.height < 16) return false;
                    const st = getComputedStyle(el);
                    return st.display !== 'none' && st.visibility !== 'hidden';
                  };
                  let inputs = [...document.querySelectorAll('input.ovui-input')]
                    .filter(vis)
                    .filter((el) => el.getBoundingClientRect().top > 60);
                  if (inputs.length < 2) return {ok: false, count: inputs.length};
                  inputs.sort((a, b) =>
                    a.getBoundingClientRect().top - b.getBoundingClientRect().top);
                  const setVal = (el, v) => {
                    el.focus(); el.click();
                    const setter = Object.getOwnPropertyDescriptor(
                      window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, String(v));
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    el.blur();
                    return el.value;
                  };
                  return {ok: true, roi: setVal(inputs[0], roiVal),
                          budget: setVal(inputs[1], budVal),
                          count: inputs.length};
                }""",
                [str(int(roi)) if float(roi).is_integer() else str(roi),
                 str(int(budget)) if float(budget).is_integer() else str(budget)],
            )
        except Exception as exc:
            await self.log("  填 ROI/预算出错：%s" % str(exc)[:60])
            info = {}
        info = info or {}
        out["values"] = [info.get("roi"), info.get("budget")]
        out["roi"] = bool(info.get("ok"))
        out["budget"] = bool(info.get("ok"))
        await self.log("  ROI/预算 填完读回：%s / %s（共 %s 个输入框）"
                       % (info.get("roi"), info.get("budget"), info.get("count")))
        return out

    async def _pick_material_product(self) -> bool:
        """
        素材商品选择 —— **严格按录制第 7、8 步**：
          第 7 步：div.ovui-select > div.ovui-input__wrapper > div > svg  ← 点下拉箭头
          第 8 步：div.ovui-option > div.ovui-option__action
                     > label.ovui-checkbox > div.ovui-checkbox__inner   ← 点选项里的勾
        """
        import asyncio as _a

        for _try in range(1, 4):
            # ① 点下拉（第 7 步：箭头 svg）
            #   ★ 关键：页面顶部还有一个「选择抖音号」的 ovui-select，
            #     取第一个就会点错（用户截图证实）。这里必须选
            #     **「选择要添加素材的商品」标题下方** 的那个下拉。
            opened = False
            title_y = -1.0
            try:
                t = self.page.get_by_text("选择要添加素材的商品", exact=False).first
                if await t.count():
                    await t.scroll_into_view_if_needed(timeout=3000)
                    bb = await t.bounding_box()
                    if bb:
                        title_y = bb["y"]
            except Exception:
                title_y = -1.0
            await self.log("  「选择要添加素材的商品」标题位置 y=%.0f" % title_y)

            for sel in ("div.ovui-select", "div.oc-select"):
                try:
                    loc = self.page.locator(sel)
                    cnt = await loc.count()
                    if not cnt:
                        continue
                    target = None
                    for k in range(min(cnt, 10)):
                        it = loc.nth(k)
                        bb = await it.bounding_box()
                        if not bb:
                            continue
                        # 只接受标题下方的下拉（留 10px 容差）
                        if title_y >= 0 and bb["y"] < title_y + 5:
                            continue
                        target = it
                        await self.log("  选中第 %d 个下拉（y=%.0f，标题 y=%.0f）"
                                       % (k, bb["y"], title_y))
                        break
                    if target is None:
                        continue
                    await target.scroll_into_view_if_needed(timeout=4000)
                    # 优先点箭头 svg，其次点控件本身
                    clicked = False
                    try:
                        svg = target.locator("svg")
                        if await svg.count():
                            await svg.first.click(timeout=4000)
                            clicked = True
                    except Exception:
                        clicked = False
                    if not clicked:
                        await target.click(timeout=5000)
                    opened = True
                    await self.log("  点开了素材商品下拉（%s）" % sel)
                    break
                except Exception as exc:
                    await self.log("  点 %s 失败：%s" % (sel, str(exc)[:40]))
            if not opened:
                await self.log("  ⚠ 第 %d 次没点开素材商品下拉" % _try)
                await _a.sleep(1.2)
                continue

            await _a.sleep(1.8)

            # ② 点选项里的勾（第 8 步）
            picked = False
            for sel in ("div.ovui-option .ovui-option__action "
                        "label.ovui-checkbox .ovui-checkbox__inner",
                        "div.ovui-option .ovui-checkbox__inner",
                        "div.ovui-option[class*=md] label.ovui-checkbox"):
                try:
                    loc = self.page.locator(sel)
                    cnt = await loc.count()
                    if not cnt:
                        continue
                    await loc.first.scroll_into_view_if_needed(timeout=3000)
                    await loc.first.click(timeout=4000)
                    picked = True
                    await self.log("  点了选项复选框（%s，共 %d 个）" % (sel, cnt))
                    break
                except Exception as exc:
                    await self.log("  点 %s 失败：%s" % (sel, str(exc)[:40]))
            if not picked:
                await self.log("  ⚠ 第 %d 次没点到商品选项" % _try)

            await _a.sleep(1.5)

            # ③ 校验：下拉里不再是「请选择」
            txt_now = ""
            try:
                txt_now = str(await self.page.evaluate(
                    """() => {
                      const norm = (s) => (s || '').replace(/\\s+/g, ' ')
                        .replace(/：/g, ':').trim();
                      const sels = [...document.querySelectorAll('div.ovui-select')];
                      for (const s of sels) {
                        const t = norm(s.innerText);
                        if (t && t.indexOf('请选择') < 0 && t.length >= 6) return t;
                      }
                      return '';
                    }""") or "")
            except Exception:
                txt_now = ""
            if txt_now:
                await self.log("  ✅ 素材商品已选中：%r" % txt_now[:30])
                return True
            await self.log("  ⚠ 第 %d 次没选上（下拉还是请选择）" % _try)
            await _a.sleep(1.2)
        await self._shot("material_fail")
        return False

    async def _add_video(self) -> bool:
        """
        添加视频 —— **只做一次**（用户要求）。

        顺序：点「添加视频」→ 点一下视频 → 点右下角蓝色「确定」→ 结束。
        不再重试、不再点第二次视频（点第二次=取消）。
        """
        import asyncio as _a

        # ① 点「添加视频」
        try:
            it = self.page.get_by_text("添加视频", exact=True).first
            await it.scroll_into_view_if_needed(timeout=4000)
            await it.click(timeout=5000)
            await self.log("  点了「添加视频」")
        except Exception as exc:
            await self.log("  点「添加视频」失败：%s" % str(exc)[:50])
            return False
        await _a.sleep(3.5)

        # ② 只点一下视频
        try:
            card = self.page.locator(
                "div.oc-create-material-card-content").first
            if await card.count() == 0:
                card = self.page.locator(
                    "div.oc-create-material-card-wrapper").first
            await card.scroll_into_view_if_needed(timeout=3000)
            await card.click(timeout=4000)
            await self.log("  点了视频（就这一下）")
        except Exception as exc:
            await self.log("  点视频失败：%s" % str(exc)[:50])
        await _a.sleep(1.2)

        # ③ 右下角蓝色「确定」
        done = False
        for sel in ("div.oc-create-material-submit-bar-wrapper button",
                    "div.oc-drawer-footer button.ovui-button--primary",
                    "div.oc-drawer-footer button"):
            try:
                btn = self.page.locator(sel)
                if await btn.count() == 0:
                    continue
                await btn.last.scroll_into_view_if_needed(timeout=3000)
                await btn.last.click(timeout=5000)
                done = True
                await self.log("  点了右下角「确定」")
                break
            except Exception as exc:
                await self.log("  点 %s 失败：%s" % (sel, str(exc)[:40]))
        if not done:
            try:
                await self.page.get_by_text("确定", exact=True).last.click(timeout=4000)
                done = True
                await self.log("  点了「确定」（按文字）")
            except Exception:
                pass
        await _a.sleep(2.0)

        try:
            ok = bool(await self.page.evaluate(
                """() => {
                  const t = (document.body.innerText || '');
                  return /视频\\([1-9]\\d*\\)/.test(t);
                }"""))
        except Exception:
            ok = False
        await self.log("  %s 添加视频结果：%s"
                       % ("✅" if (done and ok) else "⚠", "成功" if ok else "未见视频(1)"))
        return bool(done and ok)

    async def _set_plan_name(self, name: str) -> bool:
        """
        把「计划名称」输入框里的**默认名替换成商品名**。

        用户截图：默认值是 "2026-10-26_商品全域投放_17:54:55"，
        我以前的写法是直接改 value —— React 组件不认，所以名字没变。
        现在：定位那个输入框 → 点进去 → Ctrl+A 全选 → 输入商品名 → 读回校验。
        """
        import asyncio as _a

        # 找到那个输入框的索引（值含"商品全域投放"或日期）
        idx = -1
        try:
            idx = int(await self.page.evaluate(
                """() => {
                  const vis = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 80 && r.height > 16
                      && getComputedStyle(el).display !== 'none';
                  };
                  const ins = [...document.querySelectorAll('input.ovui-input')]
                    .filter(vis);
                  for (let i = 0; i < ins.length; i++) {
                    const v = String(ins[i].value || '');
                    if (v.indexOf('商品全域投放') >= 0
                        || /\\d{4}-\\d{2}-\\d{2}/.test(v)) return i;
                  }
                  return -1;
                }""") or -1)
        except Exception:
            idx = -1
        await self.log("  计划名称输入框位置：第 %s 个 ovui-input" % idx)

        for _try in range(1, 4):
            try:
                if idx >= 0:
                    inp = self.page.locator("input.ovui-input").nth(idx)
                else:
                    inp = self.page.locator("input.ovui-input").last
                await inp.scroll_into_view_if_needed(timeout=3000)
                await inp.click(timeout=4000)
                await _a.sleep(0.3)
                # 全选再输入（这样原值被真正替换）
                try:
                    await inp.press("Control+a")
                except Exception:
                    pass
                try:
                    await inp.fill("")
                except Exception:
                    pass
                await inp.type(name, delay=15)
                await _a.sleep(0.6)
                try:
                    await inp.press("Tab")
                except Exception:
                    pass
                await _a.sleep(0.8)
                cur = (await inp.input_value() or "").strip()
                await self.log("  计划名称读回：%r" % cur[:40])
                if cur == name or name[:12] in cur:
                    await self.log("  ✅ 计划名称已替换成商品名")
                    return True
            except Exception as exc:
                await self.log("  第 %d 次填计划名称出错：%s" % (_try, str(exc)[:50]))
            await _a.sleep(1.0)
        return False

    async def read_report(self) -> Dict[str, Any]:
        """读一次报表（消耗/支付ROI/成交金额）。页面文本，只能抓大概。"""
        try:
            txt = await self.page.evaluate(
                "() => (document.body ? document.body.innerText : '')") or ""
        except Exception:
            return {}
        import re

        out: Dict[str, Any] = {}
        for key, pat in (("cost", r"整体消耗[（(]元[)）]?\s*[:\s]*([0-9,.]+)"),
                         ("roi", r"整体支付ROI\s*[:\s]*([0-9,.]+)"),
                         ("gmv", r"整体成交金额[（(]元[)）]?\s*[:\s]*([0-9,.]+)")):
            m = re.search(pat, txt)
            if m:
                out[key] = m.group(1)
        return out
