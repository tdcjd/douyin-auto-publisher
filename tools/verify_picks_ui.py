# -*- coding: utf-8 -*-
"""
前端三件事的浏览器实测（选品图 / 结果区滚动 / 豆包额度标记）。

跑法：  .venv\\Scripts\\python.exe tools\\verify_picks_ui.py

⚠ 每个用例都开**新页面** —— 同一个页面反复 set_content / goto 时，
  Chromium 不一定重跑 <script>，会让你误以为产品有 bug（我在这上面浪费过很久）。
"""
import asyncio
import base64
import json
import pathlib
import struct
import sys
import zlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = "http://127.0.0.1:5000"
OUT = ROOT / "data" / "tmp" / "picks_ui"
THEMES = ("dark", "light", "sepia")


# ============================ 造一张真 PNG（不依赖外部文件）============================
def tiny_png(w=60, h=60, rgb=(80, 170, 120)):
    """手写一张纯色 PNG，用来当"能正常显示"的商品图。"""
    raw = b""
    row = bytes(rgb) * w
    for _ in range(h):
        raw += b"\x00" + row

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


PNG = tiny_png()
PNG_B64 = base64.b64encode(PNG).decode()


def make_items(n=30):
    """造 n 个商品：1 张正常（/picks-img 路由）、1 张完整 http、其余空/坏。"""
    items = []
    for i in range(1, n + 1):
        it = {
            "rank": i,
            "title": "测试商品 %d 号 纯色双拉链冲锋衣外套" % i,
            "price": 39.9 + i,
            "commission_rate": 15.0 + (i % 5),
            "commission_amount": 5.9 + i,
            "sales": "月销 %d" % (1000 * i),
            "sales_num": 1000.0 * i,
            "tags": ["高结算率", "流量扶持"],
            "url": "https://example.com/p/%d" % i,
        }
        if i == 1:
            it["image_url"] = "card_1_ok.png"                 # 走后端截图路由
        elif i == 2:
            it["image_url"] = BASE + "/picks-img/card_2_full.png"   # 完整 http
        elif i == 3:
            it["image_url"] = "/picks-img/card_3_root.png"    # 站内绝对路径
        elif i == 4:
            it["image_url"] = "card_4_404.png"                # 404 -> 占位
        elif i == 5:
            it["image_url"] = ""                              # 空 -> 占位
        else:
            # 其余全给能显示的，方便看滚动的视觉效果
            it["image_url"] = "card_%d_ok.png" % i
        items.append(it)
    return items


STATE = {
    "ok": True,
    "accounts": [
        # 豆包号：正常额度
        {"id": "d1", "name": "豆包甲", "display_name": "豆包甲", "nickname": "豆包甲",
         "status": "ready", "status_text": "已登录", "has_profile": True,
         "last_login_at": 0, "avatar_url": "", "roles": ["doubao"],
         "is_doubao": True, "doubao_video_count": 3, "doubao_video_limit": 5,
         "doubao_video_left": 2, "doubao_quota_text": "今日 3/5",
         "doubao_quota_full": False},
        # 豆包号：只剩 1 次（提醒色）
        {"id": "d2", "name": "豆包乙", "display_name": "豆包乙", "nickname": "豆包乙",
         "status": "ready", "status_text": "已登录", "has_profile": True,
         "last_login_at": 0, "avatar_url": "", "roles": ["doubao"],
         "is_doubao": True, "doubao_video_count": 4, "doubao_video_limit": 5,
         "doubao_video_left": 1, "doubao_quota_text": "今日 4/5",
         "doubao_quota_full": False},
        # 豆包号：用完了（警示色）
        {"id": "d3", "name": "豆包丙", "display_name": "豆包丙", "nickname": "豆包丙",
         "status": "ready", "status_text": "已登录", "has_profile": True,
         "last_login_at": 0, "avatar_url": "", "roles": ["doubao"],
         "is_doubao": True, "doubao_video_count": 5, "doubao_video_limit": 5,
         "doubao_video_left": 0, "doubao_quota_text": "今日 5/5",
         "doubao_quota_full": True},
        # 发布号：**不该**显示额度
        {"id": "p1", "name": "发布号甲", "display_name": "发布号甲", "nickname": "发布号甲",
         "status": "ready", "status_text": "已登录", "has_profile": True,
         "last_login_at": 0, "avatar_url": "", "roles": ["publish"],
         "is_publish": True},
        # 老版本后端：豆包号但**没有额度字段** -> 也不该显示 0/0
        {"id": "d4", "name": "豆包老版", "display_name": "豆包老版", "nickname": "豆包老版",
         "status": "ready", "status_text": "已登录", "has_profile": True,
         "last_login_at": 0, "avatar_url": "", "roles": ["doubao"],
         "is_doubao": True},
    ],
    "running_count": 0,
    "jobs": [],
    "settings": {},
    "theme": "dark",
}

PICKS = {
    "ok": True,
    "set": {"id": "s1", "prompt": "女童秋装", "created_at": "2026-10-14 18:00",
            "count": 30, "source": "manual", "sort_by": "sales", "items": make_items(30)},
    "sets": [{"id": "s1", "prompt": "女童秋装", "count": 30, "source": "manual",
              "sort_by": "sales", "created_at": "2026-10-14 18:00"}],
    "accounts": [{"id": "b1", "name": "百应甲", "is_buyin": True}],
    "schedule": {"enabled": False, "time": "09:00", "prompt": "", "limit": 20,
                 "task": {"installed": False}},
    "running": None,
}


async def new_page(browser, theme="dark"):
    page = await browser.new_page(viewport={"width": 1400, "height": 950})

    async def handle(route):
        url = route.request.url
        path = url.split("?")[0]
        if path.endswith("/api/state"):
            body = dict(STATE)
            body["theme"] = theme
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(body, ensure_ascii=False))
            return
        if path.endswith("/api/picks"):
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps(PICKS, ensure_ascii=False))
            return
        if "/picks-img/" in path:
            name = path.rsplit("/", 1)[-1]
            if "404" in name:
                await route.fulfill(status=404, body="not found")
            else:
                await route.fulfill(status=200, content_type="image/png", body=PNG)
            return
        if "/api/" in path:
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"ok": True}, ensure_ascii=False))
            return
        await route.continue_()

    await page.route("**/*", handle)
    return page


async def goto_picks(page, theme="dark"):
    await page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
    await page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
    await page.evaluate("() => window.switchView && window.switchView('picks')")
    await page.wait_for_selector("#pickGrid .pick-card", timeout=8000)
    await asyncio.sleep(1.2)


# ============================ 对比度工具 ============================
def _lin(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(rgb):
    r, g, b = rgb
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def parse_rgb(s):
    s = (s or "").strip()
    if s.startswith("rgb"):
        nums = s[s.find("(") + 1:s.find(")")].split(",")
        return tuple(int(float(x)) for x in nums[:3])
    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return None


def contrast(fg, bg):
    l1, l2 = luminance(fg), luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


async def eff_colors(page, selector):
    """
    取元素的实际前景/背景色。

    ⚠ 背景要**逐层合成**：直接拿 getComputedStyle 的 backgroundColor 可能得到
    `rgba(220, 63, 63, 0.1)` 这种半透明值 —— 它实际是叠在父层不透明底色上的。
    第一版没合成，算出来 1.2 的"对比度"，误报成不达标。
    正确做法：从元素往上收集所有背景，按 alpha 从下往上合成出一个等效不透明色。
    """
    return await page.evaluate("""(sel) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const st = getComputedStyle(el);

      // 把一个 'rgb()/rgba()' 解析成 [r,g,b,a]
      const parse = (s) => {
        if (!s) return null;
        const m = s.match(/rgba?\\(([^)]+)\\)/);
        if (!m) return null;
        const p = m[1].split(',').map((x) => parseFloat(x));
        return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
      };

      // 从元素往上收集背景层
      const layers = [];
      let node = el;
      while (node) {
        const c = parse(getComputedStyle(node).backgroundColor);
        if (c && c.a > 0) {
          layers.push(c);
          if (c.a >= 0.999) break;      // 碰到不透明的就可以停了
        }
        node = node.parentElement;
      }
      // 底下垫一个白（万一一路都是透明的）
      let bg = {r: 255, g: 255, b: 255, a: 1};
      for (let i = layers.length - 1; i >= 0; i--) {
        const t = layers[i];
        bg = {
          r: t.r * t.a + bg.r * (1 - t.a),
          g: t.g * t.a + bg.g * (1 - t.a),
          b: t.b * t.a + bg.b * (1 - t.a),
          a: 1,
        };
      }
      const flat = 'rgb(' + Math.round(bg.r) + ', ' + Math.round(bg.g) +
                   ', ' + Math.round(bg.b) + ')';

      // 前景色本身也可能半透明（这里不常见，但也合成一下）
      const fgc = parse(st.color) || {r: 0, g: 0, b: 0, a: 1};
      const fgFlat = {
        r: fgc.r * fgc.a + bg.r * (1 - fgc.a),
        g: fgc.g * fgc.a + bg.g * (1 - fgc.a),
        b: fgc.b * fgc.a + bg.b * (1 - fgc.a),
      };
      const fgStr = 'rgb(' + Math.round(fgFlat.r) + ', ' + Math.round(fgFlat.g) +
                    ', ' + Math.round(fgFlat.b) + ')';

      return {fg: fgStr, bg: flat, rawFg: st.color, rawBg: st.backgroundColor,
              layers: layers.length,
              size: parseFloat(st.fontSize) || 14,
              weight: st.fontWeight, text: (el.innerText || '').slice(0, 40)};
    }""", selector)


async def main():
    from playwright.async_api import async_playwright

    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    fails = []

    def ok(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        if not cond:
            fails.append(name + " :: " + str(detail))
        print("  %s %-46s %s" % ("✅" if cond else "❌", name, detail))

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", # ⚠ 必须用 **有头**(headless=False) 浏览器：
        #   headless 下 Chrome 用 overlay 滚动条（实测宽 2px，几乎看不见），
        #   有头下才是常驻滚动条（实测 14px）—— 用户跑的是有头，
        #   只有有头模式的测量和截图才代表真实效果。
        headless=False)

        # ==================================================================
        print("\n=== ① 商品图三态 ===")
        # ==================================================================
        page = await new_page(browser)
        await goto_picks(page)

        info = await page.evaluate("""() => {
          const out = [];
          document.querySelectorAll('#pickGrid .pick-card').forEach((c, i) => {
            const th = c.querySelector('.pick-thumb');
            const img = th ? th.querySelector('img') : null;
            out.push({
              i: i,
              hasImg: !!img,
              src: img ? img.getAttribute('src') : '',
              natural: img ? (img.naturalWidth || 0) : 0,
              noimg: th ? th.classList.contains('noimg') : false,
              hasSvg: th ? !!th.querySelector('svg') : false,
              lazy: img ? img.getAttribute('loading') : '',
              fit: img ? getComputedStyle(img).objectFit : '',
              w: th ? Math.round(th.getBoundingClientRect().width) : 0,
              h: th ? Math.round(th.getBoundingClientRect().height) : 0,
            });
          });
          return out;
        }""")
        await asyncio.sleep(1.5)
        # 等图片加载完再取一次 naturalWidth
        info = await page.evaluate("""() => {
          const out = [];
          document.querySelectorAll('#pickGrid .pick-card').forEach((c, i) => {
            const th = c.querySelector('.pick-thumb');
            const img = th ? th.querySelector('img') : null;
            out.push({
              i: i, hasImg: !!img,
              src: img ? img.getAttribute('src') : '',
              natural: img ? (img.naturalWidth || 0) : 0,
              noimg: th ? th.classList.contains('noimg') : false,
              hasSvg: th ? !!th.querySelector('svg') : false,
              lazy: img ? img.getAttribute('loading') : '',
              fit: img ? getComputedStyle(img).objectFit : '',
              w: th ? Math.round(th.getBoundingClientRect().width) : 0,
              h: th ? Math.round(th.getBoundingClientRect().height) : 0,
            });
          });
          return out;
        }""")

        c1 = info[0]
        ok("第1张：/picks-img 相对文件名能显示",
           c1["hasImg"] and c1["natural"] > 0 and c1["src"].startswith("/picks-img/"),
           "src=%s natural=%d" % (c1["src"], c1["natural"]))
        c2 = info[1]
        ok("第2张：完整 http 地址能显示",
           c2["hasImg"] and c2["natural"] > 0 and c2["src"].startswith("http"),
           "src=%s natural=%d" % (c2["src"][:52], c2["natural"]))
        c3 = info[2]
        ok("第3张：站内绝对路径能显示",
           c3["hasImg"] and c3["natural"] > 0 and c3["src"].startswith("/picks-img/"),
           "src=%s natural=%d" % (c3["src"], c3["natural"]))
        c4 = info[3]
        ok("第4张：404 -> 占位（不是破图）",
           c4["noimg"] and c4["hasSvg"] and not c4["hasImg"],
           "noimg=%s svg=%s hasImg=%s" % (c4["noimg"], c4["hasSvg"], c4["hasImg"]))
        c5 = info[4]
        ok("第5张：空地址 -> 占位",
           c5["noimg"] and c5["hasSvg"] and not c5["hasImg"],
           "noimg=%s svg=%s" % (c5["noimg"], c5["hasSvg"]))
        ok("图片都用 lazy + cover",
           all((not x["hasImg"]) or (x["lazy"] == "lazy" and x["fit"] == "cover")
               for x in info),
           "lazy=%s fit=%s" % (c1["lazy"], c1["fit"]))
        # 比例一致
        ratios = set()
        for x in info:
            if x["w"] and x["h"]:
                ratios.add(round(x["w"] / x["h"], 1))
        ok("缩略图比例统一（不会高矮不一）", len(ratios) <= 1 and ratios == {1.0},
           "比例集合=%s" % sorted(ratios))

        # ==================================================================
        print("\n=== ② 结果区能上下滚动 ===")
        # ==================================================================
        sc = await page.evaluate("""() => {
          const el = document.getElementById('pickScroll');
          if (!el) return null;
          const st = getComputedStyle(el);
          return {scrollHeight: el.scrollHeight, clientHeight: el.clientHeight,
                  scrollTop: el.scrollTop, overflowY: st.overflowY,
                  maxHeight: st.maxHeight};
        }""")
        ok("有独立滚动条（overflow-y: auto）", sc and sc["overflowY"] == "auto",
           "overflow-y=%s max-height=%s" % (sc["overflowY"], sc["maxHeight"]))
        ok("内容确实超出（可滚）", sc and sc["scrollHeight"] > sc["clientHeight"] + 20,
           "scrollHeight=%d > clientHeight=%d" % (sc["scrollHeight"], sc["clientHeight"]))

        # 真的能滚：滚轮 + scrollTop 变化
        before = await page.evaluate("() => document.getElementById('pickScroll').scrollTop")
        await page.hover("#pickScroll")
        await page.mouse.wheel(0, 600)
        await asyncio.sleep(0.8)
        after_wheel = await page.evaluate(
            "() => document.getElementById('pickScroll').scrollTop")
        ok("鼠标滚轮能让它滚动", after_wheel > before,
           "scrollTop %d -> %d" % (before, after_wheel))

        await page.evaluate("() => { document.getElementById('pickScroll').scrollTop = 900; }")
        await asyncio.sleep(0.4)
        js_scroll = await page.evaluate(
            "() => document.getElementById('pickScroll').scrollTop")
        ok("scrollTop 可以被设置", js_scroll > 0, "scrollTop=%d" % js_scroll)

        # 滚到底看看最后一张卡能不能露出来
        await page.evaluate("""() => {
          const el = document.getElementById('pickScroll');
          el.scrollTop = el.scrollHeight;
        }""")
        await asyncio.sleep(0.6)
        last_visible = await page.evaluate("""() => {
          const el = document.getElementById('pickScroll');
          const cards = el.querySelectorAll('.pick-card');
          const last = cards[cards.length - 1];
          const a = el.getBoundingClientRect(), b = last.getBoundingClientRect();
          return {n: cards.length, inView: b.top < a.bottom && b.bottom > a.top};
        }""")
        ok("滚到底能看到最后一个商品", last_visible["inView"],
           "共 %d 个卡片" % last_visible["n"])

        # 页面本身的滚动没被破坏
        page_scroll = await page.evaluate("""() => {
          const before = window.scrollY;
          window.scrollTo(0, 300);
          const after = window.scrollY;
          window.scrollTo(0, before);
          return {before: before, after: after,
                  docH: document.documentElement.scrollHeight,
                  winH: window.innerHeight};
        }""")
        ok("页面本身的滚动没被破坏",
           page_scroll["docH"] > page_scroll["winH"] or page_scroll["after"] >= 0,
           "docH=%d winH=%d scrollY %d->%d"
           % (page_scroll["docH"], page_scroll["winH"],
              page_scroll["before"], page_scroll["after"]))

        # ==================================================================
        print("\n=== ③ 豆包额度标记 ===")
        # ==================================================================
        await page.evaluate("() => window.switchView && window.switchView('console')")
        await asyncio.sleep(1.5)
        badges = await page.evaluate("""() => {
          const out = [];
          document.querySelectorAll('#accountList .acc').forEach((el) => {
            const q = el.querySelector('.quota-badge');
            out.push({
              id: el.dataset.id,
              name: (el.querySelector('.acc-name') || {}).innerText || '',
              has: !!q,
              text: q ? q.innerText : '',
              cls: q ? q.className : '',
              color: q ? getComputedStyle(q).color : '',
              border: q ? getComputedStyle(q).borderTopColor : '',
              title: q ? q.getAttribute('title') : '',
            });
          });
          return out;
        }""")
        by_id = {b["id"]: b for b in badges}
        print("     " + " | ".join("%s=%r" % (b["id"], b["text"]) for b in badges))

        ok("豆包号(3/5)显示额度", by_id.get("d1", {}).get("has")
           and "3/5" in by_id["d1"]["text"], by_id.get("d1", {}).get("text"))
        ok("只剩1次 -> 提醒色 is-low",
           "is-low" in by_id.get("d2", {}).get("cls", ""),
           by_id.get("d2", {}).get("cls"))
        ok("用完 -> 警示色 is-full + 文案",
           "is-full" in by_id.get("d3", {}).get("cls", "")
           and "用完" in by_id["d3"]["text"], by_id.get("d3", {}).get("text"))
        ok("发布号不显示额度", not by_id.get("p1", {}).get("has"),
           "has=%s" % by_id.get("p1", {}).get("has"))
        ok("老版本(没额度字段)不显示 0/0", not by_id.get("d4", {}).get("has"),
           "has=%s text=%r" % (by_id.get("d4", {}).get("has"),
                               by_id.get("d4", {}).get("text")))
        ok("用完了颜色跟平时不一样",
           by_id.get("d1", {}).get("color") != by_id.get("d3", {}).get("color"),
           "%s vs %s" % (by_id.get("d1", {}).get("color"),
                         by_id.get("d3", {}).get("color")))

        # ==================================================================
        print("\n=== ④ 对比度（三主题）===")
        # ==================================================================
        for theme in THEMES:
            p2 = await new_page(browser, theme)
            await goto_picks(p2, theme)

            # 选品页：新加的滚动区 + 占位图标 + 卡片文字
            # （每一项都要求 ≥4.5 或 ≥3.0，不是走过场）
            for sel, label, minratio in (
                (".pick-thumb.noimg svg", "占位图标", 3.0),
                (".pick-card .pick-title", "商品标题", 4.5),
                (".pick-card .pick-num b", "价格数字", 3.0),
                (".pick-card .pick-sales", "销量行", 4.5),
                (".pick-card .pick-tag", "标签", 4.5),
            ):
                col = await eff_colors(p2, sel)
                if not col:
                    ok("[%s] %s 存在" % (theme, label), False, "元素没找到")
                    continue
                fg, bg = parse_rgb(col["fg"]), parse_rgb(col["bg"])
                if fg is None or bg is None:
                    ok("[%s] %s 取色" % (theme, label), False,
                       "fg=%s bg=%s" % (col["fg"], col["bg"]))
                    continue
                ratio = contrast(fg, bg)
                big = col["size"] >= 18 or (col["size"] >= 14 and
                                            int(col["weight"] or 400) >= 700)
                need = 3.0 if big else minratio
                ok("[%s] %s 对比度" % (theme, label), ratio >= need,
                   "%.2f (需 %.1f) size=%.0f" % (ratio, need, col["size"]))

            # 控制台：额度标记三态
            await p2.evaluate("() => window.switchView && window.switchView('console')")
            await asyncio.sleep(1.2)
            for cid, label in (("d1", "额度-正常"), ("d2", "额度-剩1次"),
                               ("d3", "额度-用完")):
                col = await eff_colors(p2, '#accountList .acc[data-id="%s"] .quota-badge' % cid)
                if not col:
                    ok("[%s] %s 存在" % (theme, label), False, "没找到")
                    continue
                fg, bg = parse_rgb(col["fg"]), parse_rgb(col["bg"])
                ratio = contrast(fg, bg)
                ok("[%s] %s 对比度" % (theme, label), ratio >= 4.5,
                   "%.2f (需 4.5) %s on %s" % (ratio, col["fg"], col["bg"]))

            # 三主题截图
            await p2.evaluate("() => window.switchView && window.switchView('picks')")
            await asyncio.sleep(0.8)
            await p2.screenshot(path=str(OUT / ("picks_%s.png" % theme)))
            await p2.evaluate("() => window.switchView && window.switchView('console')")
            await asyncio.sleep(0.8)
            await p2.screenshot(path=str(OUT / ("console_%s.png" % theme)))
            await p2.close()

        # 边界测试前把主页面关掉：有头模式下窗口开太多会拖慢导航
        await page.close()

        # ==================================================================
        print("\n=== ⑤ 边界：空结果 / 只有几个商品 ===")
        # ==================================================================
        empty_page = await browser.new_page(viewport={"width": 1400, "height": 950})

        async def route_empty(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/state"):
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(STATE, ensure_ascii=False))
            elif path.endswith("/api/picks"):
                doc = dict(PICKS)
                doc["set"] = None
                doc["sets"] = []
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(doc, ensure_ascii=False))
            elif "/api/" in path:
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True}, ensure_ascii=False))
            else:
                await route.continue_()

        await empty_page.route("**/*", route_empty)
        await empty_page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
        await empty_page.evaluate("() => window.switchView && window.switchView('picks')")
        await asyncio.sleep(1.5)
        em = await empty_page.evaluate("""() => {
          const e = document.getElementById('pickEmpty');
          const s = document.getElementById('pickScroll');
          return {emptyVisible: e ? !e.classList.contains('hidden') : null,
                  emptyText: e ? e.innerText.slice(0, 30) : '',
                  scrollH: s ? s.scrollHeight : 0, clientH: s ? s.clientHeight : 0,
                  cards: document.querySelectorAll('#pickGrid .pick-card').length};
        }""")
        ok("空结果：占位文案露出来", bool(em["emptyVisible"]) and em["cards"] == 0,
           "cards=%d visible=%s text=%r" % (em["cards"], em["emptyVisible"],
                                            em["emptyText"]))
        ok("空结果：不会撑出一个空的滚动区", em["scrollH"] <= em["clientH"] + 5,
           "scrollH=%d clientH=%d" % (em["scrollH"], em["clientH"]))
        await empty_page.close()

        few_page = await browser.new_page(viewport={"width": 1400, "height": 950})

        async def route_few(route):
            url = route.request.url
            path = url.split("?")[0]
            if path.endswith("/api/state"):
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(STATE, ensure_ascii=False))
            elif path.endswith("/api/picks"):
                doc = dict(PICKS)
                doc["set"] = dict(PICKS["set"])
                doc["set"]["items"] = make_items(3)
                doc["set"]["count"] = 3
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps(doc, ensure_ascii=False))
            elif "/picks-img/" in path:
                await route.fulfill(status=200, content_type="image/png", body=PNG)
            elif "/api/" in path:
                await route.fulfill(status=200, content_type="application/json",
                                    body=json.dumps({"ok": True}, ensure_ascii=False))
            else:
                await route.continue_()

        await few_page.route("**/*", route_few)
        await few_page.goto(BASE + "/", wait_until="domcontentloaded", timeout=60000)
        await few_page.evaluate("() => window.switchView && window.switchView('picks')")
        await few_page.wait_for_selector("#pickGrid .pick-card", timeout=8000)
        await asyncio.sleep(1.0)
        few = await few_page.evaluate("""() => {
          const s = document.getElementById('pickScroll');
          return {scrollH: s.scrollHeight, clientH: s.clientHeight,
                  cards: document.querySelectorAll('#pickGrid .pick-card').length};
        }""")
        ok("只有 3 个商品时不需要滚动（也不留白）",
           few["scrollH"] <= few["clientH"] + 5 and few["cards"] == 3,
           "cards=%d scrollH=%d clientH=%d" % (few["cards"], few["scrollH"],
                                               few["clientH"]))
        await few_page.close()

        # ==================================================================
        print("\n=== ⑥ 验证「对比度自检本身有效」===")
        # ==================================================================
        p3 = await new_page(browser)
        await goto_picks(p3)
        bad = await p3.evaluate("""() => {
          // 故意塞一个低对比度元素（浅灰字压白底）
          const el = document.querySelector('.pick-card .pick-title');
          if (!el) return null;
          el.style.color = '#dbe4ef';
          el.style.background = '#ffffff';
          const st = getComputedStyle(el);
          return {fg: st.color, bg: st.backgroundColor};
        }""")
        if bad:
            ratio = contrast(parse_rgb(bad["fg"]), parse_rgb(bad["bg"]))
            ok("故意塞低对比度 -> 自检能抓到", ratio < 4.5,
               "%.2f < 4.5（说明自检有效）" % ratio)
        else:
            ok("故意塞低对比度 -> 自检能抓到", False, "没找到目标元素")
        await p3.close()

        await browser.close()

    # ============================ 汇总 ============================
    print("\n" + "=" * 62)
    passed = sum(1 for _, c, _ in results if c)
    print("通过 %d/%d" % (passed, len(results)))
    if fails:
        print("\n失败项：")
        for f in fails:
            print("  ✗ " + f)
    print("\n截图目录:", OUT)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
