# -*- coding: utf-8 -*-
"""选品车抓取（2026-10-28 新功能）

用户给的步骤：
  ① 用「大百应号」打开百应
  ② 鼠标移到顶部「选品」→ 点弹出里的「选品车」
  ③ 从列表**从上往下**取 N 个商品
  ④ **点击商品名称**（不是勾选）→ 进商品决策页
  ⑤ 在决策页**再点一下商品名称** → 进最后那张商品详情页
  ⑥ 在详情页截取【商品图】+ 复制【商品链接】
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Dict, List, Optional

import config

CART_ENTRY = "选品车"
CART_URL = "https://buyin.jinritemai.com/dashboard/merch-picking-cart"


async def _click_text(page, text: str, scope: str = "div,span,a,li,button") -> bool:
    """点页面上文字正好是 text 的最小可见元素。"""
    try:
        return bool(await page.evaluate(
            """(args) => {
              const [target, scopeSel] = args;
              const norm = (s) => (s || '').replace(/\\\\s+/g, '').trim();
              const vis = (el) => {
                const r = el.getBoundingClientRect();
                if (r.width < 10 || r.height < 10) return false;
                const st = getComputedStyle(el);
                return st.display !== 'none' && st.visibility !== 'hidden';
              };
              let best = null;
              document.querySelectorAll(scopeSel).forEach((el) => {
                if (!vis(el)) return;
                if (norm(el.innerText) !== norm(target)) return;
                const r = el.getBoundingClientRect();
                const area = r.width * r.height;
                if (!best || area < best.area) {
                  best = {area, x: Math.round(r.left + r.width / 2),
                          y: Math.round(r.top + r.height / 2)};
                }
              });
              if (!best) return false;
              best.el = null;
              window.__dshCartPt = best;
              return true;
            }""", [text, scope]))
    except Exception:
        return False


async def _click_sidebar_cart(page) -> bool:
    """点左侧菜单里的「选品车」（最可靠：侧边栏一直都在）。"""
    try:
        hit = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
              let best = null;
              document.querySelectorAll('a,div,span,li').forEach((el) => {
                if (norm(el.innerText) !== '选品车') return;
                const r = el.getBoundingClientRect();
                if (r.width < 20 || r.height < 12) return;
                if (r.left > 320) return;          // 只认左侧栏
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden') return;
                const area = r.width * r.height;
                if (!best || area < best.area) {
                  best = {area, x: Math.round(r.left + r.width / 2),
                          y: Math.round(r.top + r.height / 2)};
                }
              });
              window.__dshCartPt = best;
              return !!best;
            }""")
        if not hit:
            return False
        pt = await page.evaluate("() => window.__dshCartPt || null")
        if not pt:
            return False
        await page.mouse.click(int(pt["x"]), int(pt["y"]))
        await asyncio.sleep(3.5)
        return await is_cart_page(page)
    except Exception:
        return False


PICKS_URL = ("https://buyin.jinritemai.com/dashboard/merch-picking-library"
             "?enter_from=buyin_daren_home_v2_promotion_palace")


async def _has_cart_entry(page) -> bool:
    try:
        return bool(await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, '').trim();
              let ok = false;
              document.querySelectorAll('a,div,span,li').forEach((el) => {
                if (ok) return;
                if (norm(el.innerText) !== '选品车') return;
                const r = el.getBoundingClientRect();
                if (r.width > 20 && r.height > 10 && r.left < 360) ok = true;
              });
              return ok;
            }"""))
    except Exception:
        return False


async def open_cart(page, log, client=None) -> bool:
    """进「选品车」：先到选品广场（侧边栏才出现），再点左侧「选品车」。"""
    log("  打开「选品车」…")
    if await is_cart_page(page):
        log("  已经在选品车页面")
        return True
    # ① 直达地址（最好用，不依赖菜单）
    try:
        await page.goto(CART_URL, wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(5.0)
        if await is_cart_page(page):
            log("  ✅ 已进入选品车（直达地址）")
            return True
    except Exception as exc:
        log("  直达地址没打开：%s" % str(exc)[:60])
    # ① 侧边栏没有「选品车」→ 先回选品广场
    if not await _has_cart_entry(page):
        log("  先回到「选品广场」，侧边栏才会出现选品车")
        try:
            if client is not None:
                await client.goto_picking_hall()
            else:
                await page.goto(PICKS_URL, wait_until="domcontentloaded", timeout=60000)
                await asyncio.sleep(5.0)
        except Exception as exc:
            log("  回选品广场失败：%s" % str(exc)[:60])
        await asyncio.sleep(2.0)
    # ② 点左侧「选品车」
    if await _click_sidebar_cart(page):
        log("  ✅ 已进入选品车（左侧菜单）")
        return True
    # ① hover 顶部「选品」
    try:
        await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\\\s+/g, '').trim();
              for (const el of document.querySelectorAll('a,div,span,li')) {
                if (norm(el.innerText) === '选品') {
                  const r = el.getBoundingClientRect();
                  if (r.top < 120 && r.height < 60) {
                    el.dispatchEvent(new MouseEvent('mouseover', {bubbles: true}));
                    el.dispatchEvent(new MouseEvent('mouseenter', {bubbles: true}));
                    window.__dshNavPick = {x: r.left + r.width / 2,
                                           y: r.top + r.height / 2};
                    return;
                  }
                }
              }
            }""")
        await asyncio.sleep(1.0)
        pt = await page.evaluate("() => window.__dshNavPick || null")
        if pt:
            await page.mouse.move(int(pt["x"]), int(pt["y"]))
            await asyncio.sleep(1.0)
    except Exception:
        pass
    # ② 点「选品车」
    for _ in range(4):
        ok = await _click_text(page, CART_ENTRY)
        if ok:
            p2 = await page.evaluate("() => window.__dshCartPt || null")
            if p2:
                try:
                    await page.mouse.click(int(p2["x"]), int(p2["y"]))
                except Exception:
                    pass
            await asyncio.sleep(3.0)
            if await is_cart_page(page):
                log("  ✅ 已进入选品车")
                return True
        await asyncio.sleep(1.2)
    log("  ⚠ 没进到选品车 —— 看看截图")
    return False


async def is_cart_page(page) -> bool:
    try:
        return bool(await page.evaluate(
            """() => {
              const t = document.body ? document.body.innerText : '';
              const hasList = t.indexOf('商品信息') >= 0
                || t.indexOf('佣金率') >= 0
                || t.indexOf('全部商品') >= 0
                || t.indexOf('月销') >= 0
                || t.indexOf('好评') >= 0
                || t.indexOf('去带货') >= 0
                || t.indexOf('添加分组') >= 0;
              const hasCart = t.indexOf('选品车') >= 0;
              // 详情页也有「选品车」三个字（在侧边栏），所以必须同时有列表特征
              return hasCart && hasList;
            }"""))
    except Exception:
        return False


async def rows(page) -> List[Dict[str, Any]]:
    """选品车列表里每一行的商品名 + 坐标（从上到下）。"""
    try:
        got = await page.evaluate(
            """() => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const out = [];
              const seen = new Set();
              // 优先按表格行解析（选品车是标准表格）
              document.querySelectorAll('tr').forEach((tr) => {
                const t = norm(tr.innerText);
                if (t.length < 12) return;
                // ★ 只认数据行：必须有「去带货」或「添加分组」（表头都没有）
                if (t.indexOf('去带货') < 0 && t.indexOf('添加分组') < 0) return;
                const r0 = tr.getBoundingClientRect();
                if (r0.height < 40 || r0.width < 300) return;
                // 行里最长的那个叶子文字 = 商品名
                let best = null, bestLen = 0;
                tr.querySelectorAll('a,span,div,p').forEach((el) => {
                  if (el.querySelector('a,span,div,p')) return;
                  const r = el.getBoundingClientRect();
                  if (r.width < 80 || r.height < 10) return;
                  if (r.left > 1000) return;
                  const s2 = (el.innerText || '').trim();
                  if (s2.length < 10 || s2.length > 90) return;
                  if (/^[0-9.,%¥ ]+$/.test(s2)) return;
                  if (/佣金|到手价|月销|好评|去带货|添加分组|删除|包邮|运费险/.test(s2)) return;
                  if (s2.length > bestLen) {
                    bestLen = s2.length;
                    best = {t: s2, x: Math.round(r.left + Math.min(120, r.width / 2)),
                            y: Math.round(r.top + r.height / 2),
                            top: Math.round(r.top)};
                  }
                });
                if (!best) return;
                // ★★ 真正的商品 ID 就在行的 data-row-key 上（实测）
                best.pid = tr.getAttribute('data-row-key') || '';
                // 这一行的商品图（第一张 http 图）
                let im = '';
                tr.querySelectorAll('img').forEach((el) => {
                  const src = el.src || '';
                  if (!im && src.startsWith('http')) im = src;
                });
                best.img = im;
                const key = Math.round(best.top / 8);
                if (seen.has(key)) return;
                seen.add(key);
                out.push(best);
              });
              out.sort((a, b) => a.top - b.top);
              return out;
            }""")
        return got or []
    except Exception:
        return []



def attach_cart_api(page) -> dict:
    """把选品车列表接口返回的商品收集起来。"""
    store = {"items": [], "seen": set(), "ids": []}

    async def _on_resp(resp):
        try:
            url = resp.url or ""
            # ★ 从请求 URL 里就能拿到商品 ID（实测 /pc/decision/promotion/data?promotion_id=…）
            for m in re.finditer(r"[?&](?:promotion_id|product_id|commodity_id)=(\d{10,})", url):
                pid = m.group(1)
                if pid not in store["seen"]:
                    store["seen"].add(pid)
                    store["ids"].append(pid)
            if not any(k in url for k in ("cart", "merch-picking", "promotion")):
                return
            ctype = (resp.headers or {}).get("content-type", "")
            if "json" not in ctype:
                return
            data = await resp.json()
        except Exception:
            return

        def walk(node, depth=0):
            if depth > 8 or node is None:
                return
            if isinstance(node, dict):
                pid = (node.get("product_id") or node.get("commodity_id")
                       or node.get("promotion_id") or node.get("id"))
                title = node.get("title") or node.get("product_name") or node.get("name")
                if pid and title and str(pid).isdigit() and len(str(pid)) >= 8:
                    spid = str(pid)
                    if spid not in store["seen"]:
                        store["seen"].add(spid)
                        img = (node.get("image") or node.get("img")
                               or node.get("cover") or node.get("image_url") or "")
                        if isinstance(img, dict):
                            img = img.get("url") or ""
                        if isinstance(img, list) and img:
                            img = img[0] if isinstance(img[0], str) else ""
                        store["items"].append({"product_id": spid,
                                               "title": str(title)[:80],
                                               "image": str(img or "")})
                for v in node.values():
                    walk(v, depth + 1)
            elif isinstance(node, list):
                for v in node[:200]:
                    walk(v, depth + 1)

        walk(data)

    _cnt = {"n": 0}
    async def _count(r):
        _cnt["n"] += 1
        await _on_resp(r)
    try:
        page.on("response", lambda r: asyncio.ensure_future(_count(r)))
    except Exception as exc:
        print("  [debug] 挂监听失败:", exc)
    return store


def decision_url(pid: str) -> str:
    return ("https://buyin.jinritemai.com/dashboard/merch-picking-library/"
            "merch-promoting?id=%s&enter_from=%%E9%%80%%89%%E5%%93%%81%%E8%%BD%%A6"
            "&page_name=%%E9%%80%%89%%E5%%93%%81%%E8%%BD%%A6"
            "&decision_enter_from=pc.selection_square.selection_cart" % pid)


def haohuo_url(pid: str) -> str:
    return ("https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
            "?id=%s&origin_type=pc_buyin_selection_decision" % pid)


async def collect_items(page, limit: int, log, cancel=None, api=None,
                        reload_first: bool = True) -> List[Dict[str, Any]]:
    """打开选品车后，从接口把商品列表抓出来（最多 limit 条）。"""
    api = api if api is not None else attach_cart_api(page)
    if reload_first:
        try:
            await page.reload(wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(4.0)
        except Exception:
            pass
    # 触发一下列表刷新/滚动，确保接口被调用
    for _ in range(6):
        if len(api["items"]) >= limit:
            break
        try:
            await page.mouse.wheel(0, 900)
        except Exception:
            pass
        await asyncio.sleep(1.2)
        if cancel is not None and cancel.is_set():
            break
    items = (api["items"] or [])[:limit]
    ids = (api.get("ids") or [])[:limit]
    log("  接口里拿到 %d 个商品（ID %d 个）" % (len(items), len(ids)))
    if ids:
        # 标题按列表顺序配（接口里没标题时就用页面上的标题）
        titles = []
        try:
            titles = [r["t"] for r in (await rows(page))]
        except Exception:
            titles = []
        out = []
        for i, pid in enumerate(ids):
            out.append({"product_id": pid,
                        "title": (titles[i] if i < len(titles) else ""),
                        "image": ""})
        return out
    return items


async def hook_clipboard(page) -> None:
    """拦下页面的复制动作（很多站用 execCommand/textarea，读不到系统剪贴板）。"""
    try:
        await page.evaluate(
            """() => {
              if (window.__dshCopied) return;
              window.__dshCopied = [];
              try {
                const orig = navigator.clipboard.writeText.bind(navigator.clipboard);
                navigator.clipboard.writeText = (t) => {
                  window.__dshCopied.push(String(t));
                  return orig(t);
                };
              } catch (e) {}
              try {
                const oe = document.execCommand.bind(document);
                document.execCommand = (cmd, ...a) => {
                  if (String(cmd).toLowerCase() === 'copy') {
                    const sel = window.getSelection ? String(window.getSelection()) : '';
                    if (sel) window.__dshCopied.push(sel);
                  }
                  return oe(cmd, ...a);
                };
              } catch (e) {}
            }""")
    except Exception:
        pass


async def read_copied(page) -> str:
    try:
        got = await page.evaluate("() => (window.__dshCopied || []).slice(-6)")
    except Exception:
        got = []
    for t in reversed(got or []):
        t = str(t or '').strip()
        if t.isdigit() and len(t) >= 15:
            return t
    return ''


async def _copy_row_id(page, index: int, log) -> str:
    """点第 index 行的「ID」小标签，把商品 ID 复制出来。"""
    # 先给剪贴板权限 + 装上钩子
    try:
        await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    except Exception:
        pass
    # ★ 再单独对这个域授权一次（避免用旧窗口时没授权、弹「允许/屏蔽」气泡）
    try:
        await page.context.grant_permissions(
            ["clipboard-read", "clipboard-write"],
            origin="https://buyin.jinritemai.com")
    except Exception:
        pass
    await hook_clipboard(page)
    try:
        await page.evaluate("() => { navigator.clipboard.writeText(''); }")
    except Exception:
        pass
    sel = 'div[class*="idCopyTag"]'
    try:
        loc = page.locator(sel).nth(index)
        if not await loc.count():
            return ""
        await loc.scroll_into_view_if_needed(timeout=5000)
        await loc.click(timeout=8000)
    except Exception as exc:
        log("    点 ID 标签失败：%s" % str(exc)[:50])
        return ""
    await asyncio.sleep(0.6)
    _hit = await read_copied(page)
    if _hit:
        log("    读到商品 ID：%s" % _hit)
        return _hit
    for _ in range(4):
        try:
            txt = await page.evaluate(
                """async () => {
                  try {
                    if (navigator.clipboard && navigator.clipboard.readText) {
                      return await navigator.clipboard.readText();
                    }
                  } catch (e) {}
                  return '';
                }""")
            txt = str(txt or "").strip()
            if txt.isdigit() and len(txt) >= 15:
                log("    读到商品 ID：%s" % txt)
                return txt
        except Exception:
            pass
        await asyncio.sleep(0.5)
    log("    剪贴板里没读到 ID")
    return ""


async def _mark_row(page, index: int) -> dict:
    """把第 index 行的「标题」和「图片」标出来，返回标题文字。"""
    try:
        return await page.evaluate(
            """(idx) => {
              const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim();
              const trs = [...document.querySelectorAll('tr')].filter((tr) => {
                const t = norm(tr.innerText);
                return t.length > 12
                  && (t.indexOf('去带货') >= 0 || t.indexOf('添加分组') >= 0)
                  && tr.getBoundingClientRect().height > 40;
              });
              document.querySelectorAll('[data-dsh-row-title],[data-dsh-row-img]')
                .forEach((e) => { e.removeAttribute('data-dsh-row-title');
                                  e.removeAttribute('data-dsh-row-img'); });
              const tr = trs[idx];
              if (!tr) return null;
              // 标题：行里最长的叶子文字
              let titleEl = null, bestLen = 0;
              tr.querySelectorAll('a,span,div,p').forEach((el) => {
                if (el.querySelector('a,span,div,p')) return;
                const r = el.getBoundingClientRect();
                if (r.width < 80 || r.height < 10) return;
                if (r.left > 900) return;
                const t = (el.innerText || '').trim();
                if (t.length < 10 || t.length > 90) return;
                if (/佣金|到手价|月销|好评|去带货|添加分组|删除|包邮|运费险|^ID$/.test(t)) return;
                if (t.length > bestLen) { bestLen = t.length; titleEl = el; }
              });
              // 图片：行里最大的 img
              let imgEl = null, bestArea = 0;
              tr.querySelectorAll('img').forEach((el) => {
                const r = el.getBoundingClientRect();
                if (r.width < 40 || r.height < 40) return;
                const a = r.width * r.height;
                if (a > bestArea) { bestArea = a; imgEl = el; }
              });
              if (titleEl) titleEl.setAttribute('data-dsh-row-title', '1');
              if (imgEl) imgEl.setAttribute('data-dsh-row-img', '1');
              return {title: titleEl ? (titleEl.innerText || '').trim().slice(0, 60) : '',
                      hasImg: !!imgEl};
            }""", index)
    except Exception:
        return {}


async def _open_row(page, index: int, log) -> bool:
    """点第 index 行（先点标题，不行点图片）→ 等决策页。"""
    info = await _mark_row(page, index)
    if not info:
        return False
    log("  点这一行：%s" % (info.get("title") or "")[:30])
    # ① 点标题
    try:
        loc = page.locator("[data-dsh-row-title='1']").first
        if await loc.count():
            await loc.click(timeout=8000)
            if await _wait_decision(page, timeout=12):
                return True
    except Exception:
        pass
    # ② 点图片
    try:
        loc2 = page.locator("[data-dsh-row-img='1']").first
        if await loc2.count():
            await loc2.click(timeout=8000)
            return await _wait_decision(page, timeout=20)
    except Exception:
        pass
    # ③ 再试一次标题（多点几下）
    try:
        loc3 = page.locator("[data-dsh-row-title='1']").first
        if await loc3.count():
            await loc3.click(timeout=8000)
            return await _wait_decision(page, timeout=20)
    except Exception:
        pass
    return False


async def _click_title_by_text(page, title: str, log) -> bool:
    """按商品标题找到那一行里的链接并点击（比按坐标点更稳）。"""
    key = (title or "")[:18]
    if not key:
        return False
    try:
        hit = await page.evaluate(
            """(key) => {
              const els = [...document.querySelectorAll('a,span,div,p')];
              let best = null;
              for (const el of els) {
                if (el.querySelector('a,span,div,p')) continue;
                const t = (el.innerText || '').trim();
                if (!t || t.indexOf(key) < 0) continue;
                const r = el.getBoundingClientRect();
                if (r.width < 60 || r.height < 10) continue;
                if (!best || r.width * r.height > best.area) {
                  best = {area: r.width * r.height, el: el};
                }
              }
              if (!best) return null;
              const el = best.el;
              const a = el.closest('a') || el;
              el.scrollIntoView({block: 'center'});
              const r = a.getBoundingClientRect();
              return {x: Math.round(r.left + Math.min(80, r.width / 2)),
                      y: Math.round(r.top + r.height / 2), tag: a.tagName,
                      href: a.href || ''};
            }""", key)
    except Exception:
        hit = None
    if not hit:
        return False
    try:
        await page.mouse.click(int(hit["x"]), int(hit["y"]))
        return True
    except Exception:
        return False


async def _wait_decision(page, timeout: float = 12.0) -> bool:
    """等商品决策页出现（右上角有「复制链接」）。"""
    end = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < end:
        try:
            if await page.evaluate(
                    "() => (document.body.innerText || '').indexOf('复制链接') >= 0"):
                return True
        except Exception:
            pass
        await asyncio.sleep(0.8)
    return False


async def _click_product_name(page, log) -> bool:
    """点页面上「商品名称」（决策页里那个大标题）。"""
    try:
        ok = await page.evaluate(
            """() => {
              const vis = (el) => {
                const r = el.getBoundingClientRect();
                if (r.width < 100 || r.height < 14) return null;
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden') return null;
                return r;
              };
              let best = null;
              document.querySelectorAll('a,span,div,h1,h2,h3,p').forEach((el) => {
                if (el.querySelector('a,span,div,h1,h2,h3,p')) return;
                const r = vis(el);
                if (!r) return;
                if (r.top > 320) return;                  // 标题在页面顶部
                const t = (el.innerText || '').trim();
                if (t.length < 12 || t.length > 90) return;
                if (/复制链接|已加选品车|已加橱窗|申请样品|联系商家|去带货|佣金|到手价/.test(t)) return;
                const area = r.width * r.height;
                if (!best || area > best.area) {
                  best = {area, x: Math.round(r.left + Math.min(120, r.width / 2)),
                          y: Math.round(r.top + r.height / 2), t};
                }
              });
              if (!best) return null;
              return best;
            }""")
        if not ok:
            return False
        await page.mouse.click(int(ok["x"]), int(ok["y"]))
        log("    点了商品名称：%s" % str(ok.get("t"))[:40])
        return True
    except Exception:
        return False


async def _copy_link(page, log) -> str:
    """点「复制链接」并读剪贴板；读不到就返回空。"""
    # ★ 系统剪贴板在自动化里不可靠（可能读到用户之前复制的旧值），
    #   所以改成**拦截页面自己的复制动作**：点之前挂钩子，点之后读钩子里的值
    await hook_clipboard(page)
    try:
        await page.evaluate("() => { window.__dshCopied = []; }")
    except Exception:
        pass
    try:
        await _click_text(page, "复制链接")
        pt = await page.evaluate("() => window.__dshCartPt || null")
        if pt:
            await page.mouse.click(int(pt["x"]), int(pt["y"]))
        await asyncio.sleep(0.8)
    except Exception:
        pass
    # ① 先读钩子（最可靠）
    _hooked = await read_copied(page)
    if _hooked:
        return _hooked
    # ② 再读系统剪贴板
    try:
        txt = await page.evaluate(
            """async () => {
              try {
                if (navigator.clipboard && navigator.clipboard.readText) {
                  return await navigator.clipboard.readText();
                }
              } catch (e) {}
              const ta = document.querySelector('textarea,input');
              return ta ? (ta.value || '') : '';
            }""")
        txt = str(txt or "").strip()
        if txt.startswith("http"):
            return txt
    except Exception:
        pass
    return ""


async def scrape(client, limit: int, log, cancel=None,
                 set_title: str = "") -> Dict[str, Any]:
    """
    抓选品车前 limit 个商品（图 + 链接）—— 2026-10-29 实测通过：

      ① 选品车表格每行的 **data-row-key = 商品 ID**，行里还带**高清商品图 URL**
      ② 用这个 ID 打开「商品决策页」（已验证：决策页标题和这一行对得上）
      ③ 决策页右上角点「复制链接」→ 拿官方链接（拦截页面自己的复制动作）
      ④ 商品图直接用行里的高清图（决策页是视频播放器，没有大图可截）
      ⑤ 回选品车，处理下一个
    """
    page = client.page
    _url = str(getattr(config, "BUYIN_PICKCART_URL", "") or CART_URL)
    try:
        await page.goto(_url, wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(6.0)
    except Exception as exc:
        log("  打开选品车失败：%s" % str(exc)[:60])
        return {"items": [], "title": set_title}

    _rws = await rows(page)
    log("  选品车列表 %d 行" % len(_rws))
    items: List[Dict[str, Any]] = []
    for i in range(min(limit, len(_rws))):
        if cancel is not None and cancel.is_set():
            break
        r = _rws[i]
        pid = (r.get("pid") or "").strip()
        title = r.get("t") or ""
        img_url = r.get("img") or ""
        log("  [%d/%d] %s" % (i + 1, min(limit, len(_rws)), title[:34]))
        if not pid:
            log("    ⚠ 这一行没有商品 ID，跳过")
            continue
        # ---- 决策页：复制链接 ----
        url = ""
        try:
            await page.goto(decision_url(pid), wait_until="domcontentloaded",
                            timeout=60000)
            await asyncio.sleep(4.0)
            if await _wait_decision(page, timeout=15):
                url = await _copy_link(page, log)
            else:
                log("    ⚠ 决策页没加载出来")
        except Exception as exc:
            log("    打开决策页失败：%s" % str(exc)[:60])
        if not url:
            url = haohuo_url(pid)
            log("    用商品 ID 拼官方链接兜底")
        # ---- 商品图（用行里的高清图）----
        local_img = ""
        if img_url:
            try:
                from core import picks as picks_store
                picks_store.IMG_DIR.mkdir(parents=True, exist_ok=True)
                raw = await client._download_url(img_url)
                if raw:
                    name = "cart_%s_%s.jpg" % (pid[-8:], time.strftime("%H%M%S"))
                    fp = picks_store.IMG_DIR / name
                    fp.write_bytes(raw)
                    local_img = str(fp)
                    log("    商品图 %d KB" % (len(raw) // 1024))
            except Exception as exc:
                log("    下图失败：%s" % str(exc)[:50])
        items.append({"url": url, "image": local_img, "image_url": img_url,
                      "title": title, "product_id": pid})
        log("    ✅ %s" % url[:70])
        # ---- 回选品车 ----
        try:
            await page.goto(_url, wait_until="domcontentloaded", timeout=60000)
            await asyncio.sleep(4.0)
        except Exception:
            pass

    return {"items": items, "title": set_title}


async def _ensure_pickcart(page, log, client=None) -> bool:
    if await is_cart_page(page):
        return True
    return await open_cart(page, log, client)


async def _back_to_cart(page) -> None:
    """从详情页退回到选品车列表。"""
    for _ in range(3):
        try:
            await page.go_back(wait_until="domcontentloaded", timeout=20000)
        except Exception:
            pass
        await asyncio.sleep(1.2)
        if await is_cart_page(page):
            return
    try:
        await page.goto(str(getattr(config, "BUYIN_PICKCART_URL", "")
                            or "https://buyin.jinritemai.com/dashboard/"
                               "merch-picking-library/merch-promoting"),
                        wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(3.0)
    except Exception:
        pass
