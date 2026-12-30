# -*- coding: utf-8 -*-
"""
验证选品卡片上的「复制链接 / 一键发布」两个按钮。

跑法（要先起服务）：
    .venv\\Scripts\\python.exe tools\\verify_picks_publish.py

测什么：
  · 每张卡片上两个按钮都在
  · 「复制链接」真的写进剪贴板 + 有 toast
  · url 为空时两个按钮都被拦下：有提示、不跳页、不新增组
  · 「一键发布」-> 组数 +1、新组链接对、**已存在的组一个字都没变**
  · 真的切到了一键成片页
  · 点按钮**不会**同时弹出卡片小菜单（捕获阶段拦截生效）
  · 封面图 /uploads/ 404 时会退到 /picks-img/
  · 整页 0 个 JS 报错
  · 三主题截图 + 对比度自检（并证明自检本身有效）
"""
import asyncio
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ⚠ 必须先于 playwright 把 TEMP 指到一个**可写的**目录。
# 这台机器上子进程继承不到系统 TEMP，Playwright 又硬要用它来建
# playwright-artifacts-XXXX，结果 `EPERM: mkdtemp` 直接起不来浏览器。
_TMP = ROOT / "data" / "tmp" / "pwtemp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_TMP)
os.environ["TMP"] = str(_TMP)
os.environ["TMPDIR"] = str(_TMP)

OUT = ROOT / "data" / "tmp" / "picks_publish"
OUT.mkdir(parents=True, exist_ok=True)

BASE = "http://127.0.0.1:5000/"

PASS = []
FAIL = []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("  %s %s%s" % ("[OK]  " if cond else "[FAIL]", name,
                         ("  " + str(extra)) if extra else ""))


URL_A = "https://buyin.jinritemai.com/x?commodity_id=111"
URL_B = "https://buyin.jinritemai.com/x?commodity_id=222"


def items():
    """三条商品：前两条有链接，第三条**没有**（用来测拦截）"""
    return [
        {"pick_id": "p1", "title": "奥符曼男童加绒套装", "price": 49.9,
         "commission_rate": 20, "commission_amount": 9.9, "sales_num": 2251,
         "sales": "月销 2,251", "tags": ["童装"], "url": URL_A,
         "image_url": "shot_a.png"},
        {"pick_id": "p2", "title": "儿童三防冲锋套装", "price": 128.8,
         "commission_rate": 50, "commission_amount": 64.4, "sales_num": 2092,
         "sales": "月销 2,092", "tags": ["户外"], "url": URL_B,
         "image_url": "shot_b.png"},
        {"pick_id": "p3", "title": "还没拿到链接的商品", "price": 99.9,
         "commission_rate": 13, "commission_amount": 12.9, "sales_num": 7338,
         "sales": "月销 7,338", "tags": ["女装"], "url": "",
         "image_url": "shot_c.png"},
    ]


# 对比度小工具（注入页面用）
CONTRAST_JS = r"""
window.__lum = function (c) {
  const m = String(c).match(/rgba?\(([^)]+)\)/);
  if (!m) return 0;
  const p = m[1].split(',').map((x) => parseFloat(x.trim()));
  const f = (v) => { v = v / 255; return v <= 0.03928 ? v / 12.92
                                                       : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(p[0]) + 0.7152 * f(p[1]) + 0.0722 * f(p[2]);
};
window.__ratio = function (fg, bg) {
  const a = window.__lum(fg), b = window.__lum(bg);
  const hi = Math.max(a, b), lo = Math.min(a, b);
  return (hi + 0.05) / (lo + 0.05);
};
/* 把 el 的文字色和"实际背景色"算出来（一路往上找不透明的底色） */
window.__btnContrast = function (sel) {
  const el = document.querySelector(sel);
  if (!el) return null;
  const cs = getComputedStyle(el);
  let bg = cs.backgroundColor;
  let node = el;
  const opaque = (c) => c && !/rgba\([^)]*,\s*0\s*\)/.test(c) && c !== 'transparent';
  while (node && !opaque(bg)) {
    node = node.parentElement;
    if (!node) break;
    bg = getComputedStyle(node).backgroundColor;
  }
  if (!opaque(bg)) bg = 'rgb(255,255,255)';
  const fs = parseFloat(cs.fontSize) || 13;
  const bold = (parseInt(cs.fontWeight, 10) || 400) >= 700;
  // 大字号：>=18.66px，或 >=14px 且加粗
  const large = fs >= 18.66 || (fs >= 14 && bold);
  return {color: cs.color, bg: bg, size: fs, bold: bold, large: large,
          ratio: Math.round(window.__ratio(cs.color, bg) * 100) / 100};
};
"""


async def scenario(pw, name, fn, *, stub_pipeline=True):
    """每个用例开一个**全新页面** —— 同一个页面反复 set_content 时
    Chromium 不会重跑 <script>，会让你误以为产品有 bug。"""
    print()
    print("=" * 70)
    print(name)
    print("=" * 70)
    b = await pw.chromium.launch(channel="chrome", headless=True)
    ctx = await b.new_context(
        viewport={"width": 1440, "height": 1000},
        permissions=["clipboard-read", "clipboard-write"])
    page = await ctx.new_page()
    errs = []
    page.on("pageerror", lambda e: errs.append("PAGEERROR: " + str(e)))
    page.on("console",
            lambda m: errs.append("CONSOLE: " + m.text) if m.type == "error" else None)

    state = {"items": items(), "imgHits": []}

    async def route_picks(route):
        await route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True, "sets": [], "accounts": [], "schedule": {},
                             "set": {"id": "t1", "prompt": "童装", "items": state["items"],
                                     "created_at": "2026-10-15 10:00:00",
                                     "source": "manual"}}))

    async def route_pipeline(route):
        await route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"ok": True,
                             "accounts": {"publish": [], "buyin": [], "doubao": []},
                             "defaults": {}, "running": False, "progress": 0,
                             "jobs": []}))

    async def route_upload(route):
        state["imgHits"].append(("uploads", route.request.url))
        await route.fulfill(status=404, body="nope")

    async def route_picksimg(route):
        state["imgHits"].append(("picks-img", route.request.url))
        # 一张 1x1 的透明 png，够用了
        png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
               b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
               b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")
        await route.fulfill(status=200, content_type="image/png", body=png)

    await page.route("**/api/picks", route_picks)
    if stub_pipeline:
        await page.route("**/api/pipeline", route_pipeline)
    await page.route("**/uploads/**", route_upload)
    await page.route("**/picks-img/**", route_picksimg)

    await page.goto(BASE, wait_until="domcontentloaded")
    await asyncio.sleep(3)
    await page.click('[data-view="picks"]')
    await asyncio.sleep(1.6)

    await fn(page, state, errs)

    # ★ 整页 0 个 JS 报错（errs 一直在收集，之前忘了断言）
    real = [e for e in errs
            if 'favicon' not in e.lower()
            and 'ERR_FAILED' not in e
            and 'Failed to load resource' not in e]
    ok("整页 0 个 JS 报错", not real, (" | ".join(real))[:300] if real else "")

    await b.close()


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:

        # ==============================================================
        async def t1(page, state, errs):
            """两个按钮在不在 + 复制链接真的写进剪贴板"""
            n_card = await page.locator("#pickGrid .pick-card").count()
            n_copy = await page.locator("#pickGrid .pick-act-copy").count()
            n_pub = await page.locator("#pickGrid .pick-act-pub").count()
            ok("三张卡片都渲染了", n_card == 3, "n=%d" % n_card)
            ok("每张卡片都有「复制链接」", n_copy == 3, "n=%d" % n_copy)
            ok("每张卡片都有「一键发布」", n_pub == 3, "n=%d" % n_pub)

            t = await page.locator("#pickGrid .pick-act-copy").nth(0).inner_text()
            ok("「复制链接」按钮上有字", "复制链接" in t, repr(t))
            t2 = await page.locator("#pickGrid .pick-act-pub").nth(0).inner_text()
            ok("「一键发布」按钮上有字", "一键发布" in t2, repr(t2))

            # 第三条没链接 -> 该置灰
            off = await page.locator("#pickGrid .pick-card").nth(2) \
                .locator(".pick-act.is-off").count()
            ok("没链接的那张卡片两个按钮都置灰了", off == 2, "n=%d" % off)

            # ---- 复制链接：真写剪贴板 ----
            await page.evaluate("() => { navigator.clipboard.writeText('CLEARED'); }")
            await page.locator("#pickGrid .pick-act-copy").nth(0).click()
            await asyncio.sleep(0.8)
            clip = await page.evaluate(
                "async () => { try { return await navigator.clipboard.readText(); }"
                " catch (e) { return 'ERR:' + e.message; } }")
            ok("「复制链接」把链接写进了剪贴板", clip == URL_A, repr(clip)[:80])

            toast = await page.locator(".toasts").inner_text()
            ok("复制后有 toast 提示", "已复制" in toast, repr(toast[:60]))

            # ---- 点按钮不该弹卡片小菜单 ----
            menu_on = await page.evaluate(
                "() => { const m = document.getElementById('pickMenu');"
                " return !!(m && !m.classList.contains('hidden')); }")
            ok("点按钮**没有**同时弹出卡片小菜单", menu_on is False, "menu_on=%s" % menu_on)

            # 但卡片本身点一下，菜单还是该出来（别把老功能弄坏）
            await page.locator("#pickGrid .pick-card").nth(0).click()
            await asyncio.sleep(0.5)
            menu_on2 = await page.evaluate(
                "() => { const m = document.getElementById('pickMenu');"
                " return !!(m && !m.classList.contains('hidden')); }")
            ok("卡片本身点一下，小菜单照旧弹出（老功能没坏）", bool(menu_on2),
               "menu_on=%s" % menu_on2)
            await page.keyboard.press("Escape")
            await asyncio.sleep(0.3)

            await page.screenshot(path=str(OUT / "01_buttons_light.png"))

        await scenario(pw, "① 两个按钮在不在 + 复制链接真的进剪贴板", t1)

        # ==============================================================
        async def t2(page, state, errs):
            """一键发布：组数 +1、新组链接对、老组没被动过"""
            # 先造两组"已存在"的组，好证明它们不会被改
            await page.evaluate("""() => {
              const PL = window.PIPELINE;
              PL.groups().length = 0;          // 清空，从干净状态开始
              PL.addGroup();                    // 第 0 组
              PL.setGroup(0, {url: 'https://old.example/0', prompt: '老的提示词0'});
              PL.addGroup();                    // 第 1 组
              PL.setGroup(1, {url: 'https://old.example/1', prompt: '老的提示词1'});
            }""")
            before = await page.evaluate(
                "() => window.PIPELINE.groups().map((g) => ({url: g.url, prompt: g.prompt}))")
            ok("先造了 2 组", len(before) == 2, json.dumps(before, ensure_ascii=False))

            # 当前在选品页
            on_picks = await page.evaluate(
                "() => document.getElementById('viewPicks').classList.contains('is-active')")
            ok("点之前停在选品页", bool(on_picks))

            # ---- 点第 2 张卡片的「一键发布」----
            await page.locator("#pickGrid .pick-act-pub").nth(1).click()
            await asyncio.sleep(1.4)

            after = await page.evaluate(
                "() => window.PIPELINE.groups().map((g) => ({url: g.url, prompt: g.prompt}))")
            ok("组数从 2 变成 3（新增了一组）", len(after) == 3,
               "before=%d after=%d" % (len(before), len(after)))
            ok("新那一组（第 3 组）的链接是刚点那条商品的",
               len(after) > 2 and after[2]["url"] == URL_B,
               repr(after[2]["url"] if len(after) > 2 else None))
            ok("第 1 组一个字都没变",
               len(after) > 0 and after[0]["url"] == before[0]["url"]
               and after[0]["prompt"] == before[0]["prompt"],
               json.dumps(after[0] if after else {}, ensure_ascii=False))
            ok("第 2 组一个字都没变",
               len(after) > 1 and after[1]["url"] == before[1]["url"]
               and after[1]["prompt"] == before[1]["prompt"],
               json.dumps(after[1] if after else {}, ensure_ascii=False))

            # ---- 真的切到了一键成片页 ----
            on_pipe = await page.evaluate(
                "() => document.getElementById('viewPipeline').classList.contains('is-active')")
            ok("真的跳到了一键成片页面", bool(on_pipe))
            off_picks = await page.evaluate(
                "() => document.getElementById('viewPicks').classList.contains('is-active')")
            ok("选品页已经不是激活状态了", off_picks is False)

            # ---- 链接框（DOM）里也得看得到 ----
            dom_val = await page.evaluate(
                "() => { const i = document.querySelector('.pipe-url[data-gi=\"2\"]');"
                " return i ? i.value : null; }")
            ok("新那一组的链接**输入框**里也显示出来了", dom_val == URL_B, repr(dom_val))

            # 老组的输入框没被动
            dom0 = await page.evaluate(
                "() => { const i = document.querySelector('.pipe-url[data-gi=\"0\"]');"
                " return i ? i.value : null; }")
            ok("第 1 组的链接输入框还是老的值", dom0 == "https://old.example/0", repr(dom0))

            toast = await page.locator(".toasts").inner_text()
            ok("有 toast 告诉用户新增了哪一组", "新增第 3 组" in toast, repr(toast[:70]))

            await page.screenshot(path=str(OUT / "02_publish_jumped.png"))

        await scenario(pw, "② 一键发布：新增一组 + 填链接 + 老组不动", t2)

        # ==============================================================
        async def t3(page, state, errs):
            """url 为空：两个按钮都拦下，不跳页不新增组"""
            await page.evaluate("""() => {
              const PL = window.PIPELINE;
              PL.groups().length = 0;
              PL.addGroup();
              PL.setGroup(0, {url: 'https://old.example/keep'});
            }""")
            before_n = await page.evaluate("() => window.PIPELINE.groups().length")

            await page.evaluate("() => { navigator.clipboard.writeText('CLEARED'); }")

            # ---- 点没链接那条的「复制链接」----
            await page.locator("#pickGrid .pick-card").nth(2) \
                .locator(".pick-act-copy").click()
            await asyncio.sleep(0.7)
            clip = await page.evaluate(
                "async () => { try { return await navigator.clipboard.readText(); }"
                " catch (e) { return 'ERR'; } }")
            ok("没链接时「复制链接」**没有**写剪贴板", clip == "CLEARED", repr(clip))
            toast = await page.locator(".toasts").inner_text()
            ok("没链接时给了提示", "还没拿到链接" in toast, repr(toast[:70]))

            # ---- 点没链接那条的「一键发布」----
            await page.locator("#pickGrid .pick-card").nth(2) \
                .locator(".pick-act-pub").click()
            await asyncio.sleep(0.9)
            after_n = await page.evaluate("() => window.PIPELINE.groups().length")
            ok("没链接时**不新增组**", after_n == before_n,
               "before=%d after=%d" % (before_n, after_n))
            on_pipe = await page.evaluate(
                "() => document.getElementById('viewPipeline').classList.contains('is-active')")
            ok("没链接时**不跳页**", on_pipe is False)
            on_picks = await page.evaluate(
                "() => document.getElementById('viewPicks').classList.contains('is-active')")
            ok("还停在选品页", bool(on_picks))
            toast2 = await page.locator(".toasts").inner_text()
            ok("「一键发布」没链接时也给了提示", "还没拿到链接" in toast2, repr(toast2[:70]))

        await scenario(pw, "③ 没有链接：两个按钮都拦下，不跳页不新增组", t3)

        # ==============================================================
        async def t4(page, state, errs):
            """封面图：先试 /uploads/，404 退 /picks-img/"""
            await asyncio.sleep(1.5)
            hits = state["imgHits"]
            up = [h for h in hits if h[0] == "uploads"]
            pk = [h for h in hits if h[0] == "picks-img"]
            ok("封面图先请求了 /uploads/", len(up) >= 1, "n=%d" % len(up))
            ok("/uploads/ 挂了之后退了 /picks-img/", len(pk) >= 1, "n=%d" % len(pk))
            if pk:
                ok("退回的地址里带的是同一个文件名", "shot_a.png" in pk[0][1], pk[0][1][-40:])
            # 图最后还是出来了（占位不该出现）
            noimg = await page.locator("#pickGrid .pick-thumb.noimg").count()
            ok("退了备选之后图正常显示（不是占位）", noimg == 0, "noimg=%d" % noimg)

        await scenario(pw, "④ 封面图 /uploads/ -> /picks-img/ 兜底", t4)

        # ==============================================================
        async def t5(page, state, errs):
            """三主题截图 + 对比度自检（并证明自检有效）"""
            await page.evaluate(CONTRAST_JS)
            themes = ["dark", "light", "sepia"]
            worst = {}
            for th in themes:
                await page.evaluate(
                    "(t) => document.documentElement.setAttribute('data-theme', t)", th)
                await asyncio.sleep(0.9)
                await page.screenshot(path=str(OUT / ("03_theme_%s.png" % th)))

                r_copy = await page.evaluate(
                    "() => window.__btnContrast('.pick-act-copy')")
                r_pub = await page.evaluate(
                    "() => window.__btnContrast('.pick-act-pub')")
                for nm, r in (("复制链接", r_copy), ("一键发布", r_pub)):
                    if not r:
                        ok("[%s] %s 能取到样式" % (th, nm), False)
                        continue
                    need = 3.0 if r["large"] else 4.5
                    ok("[%s] %s 对比度 %.2f >= %.1f（%s）"
                       % (th, nm, r["ratio"], need, "大字" if r["large"] else "正文"),
                       r["ratio"] >= need, "%s on %s" % (r["color"], r["bg"]))
                    key = "%s/%s" % (th, nm)
                    worst[key] = r["ratio"]

            print()
            print("  ---- 证明这个对比度自检**真的能抓到问题** ----")
            # 故意塞一个低对比度的样式，看它报不报
            await page.evaluate("""() => {
              const s = document.createElement('style');
              s.id = 'lowcontrast';
              s.textContent = '.pick-act-copy{color:#0b0e14 !important;'
                            + 'background:#0a0c10 !important;border-color:#0a0c10 !important}';
              document.head.appendChild(s);
            }""")
            await asyncio.sleep(0.4)
            r_bad = await page.evaluate("() => window.__btnContrast('.pick-act-copy')")
            ok("故意塞低对比度后，自检报出的数字确实很低（说明自检有效）",
               bool(r_bad) and r_bad["ratio"] < 2.0,
               "ratio=%s" % (r_bad["ratio"] if r_bad else None))
            await page.evaluate(
                "() => { const e = document.getElementById('lowcontrast'); if (e) e.remove(); }")

            await page.evaluate(
                "() => document.documentElement.setAttribute('data-theme', 'dark')")
            await asyncio.sleep(0.4)

        await scenario(pw, "⑤ 三主题截图 + 对比度自检", t5)

    # ==============================================================
    print()
    print("=" * 70)
    print("  通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("   ✗ %s" % f)
    print("  截图目录：%s" % OUT)
    print("=" * 70)
    sys.exit(1 if FAIL else 0)


asyncio.run(main())
