# -*- coding: utf-8 -*-
"""专门确认：滚动条**真的占位且可见**（不只是能滚），并拍局部放大图。"""
import asyncio
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import verify_picks_ui as V   # 复用那里的假数据/路由

OUT = ROOT / "data" / "tmp" / "picks_ui"


async def main():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", # ⚠ 必须用 **有头**(headless=False) 浏览器：
        #   headless 下 Chrome 用 overlay 滚动条（实测宽 2px，几乎看不见），
        #   有头下才是常驻滚动条（实测 14px）—— 用户跑的是有头，
        #   只有有头模式的测量和截图才代表真实效果。
        headless=False)
        page = await V.new_page(browser)
        await V.goto_picks(page)

        m = await page.evaluate("""() => {
          const el = document.getElementById('pickScroll');
          const st = getComputedStyle(el);
          return {
            // offsetWidth - clientWidth = **滚动条实际占的宽度**
            // >0 说明是"经典滚动条"（一直占位、可见），不是 overlay 那种自动隐藏的
            scrollbarW: el.offsetWidth - el.clientWidth,
            offsetW: el.offsetWidth,
            clientW: el.clientWidth,
            scrollH: el.scrollHeight,
            clientH: el.clientHeight,
            overflowY: st.overflowY,
            scrollbarWidthCss: st.scrollbarWidth,
            scrollbarColor: st.scrollbarColor,
          };
        }""")
        print("=== 滚动条是否真的占位 ===")
        for k, v in m.items():
            print("  %-18s %s" % (k, v))
        ok = m["scrollbarW"] > 0
        print("  %s 滚动条占了 %d px（可见）" % ("✅" if ok else "❌", m["scrollbarW"]))

        # 滚到中间，让滑块位置明显
        await page.evaluate("""() => {
          const el = document.getElementById('pickScroll');
          el.scrollTop = Math.round((el.scrollHeight - el.clientHeight) / 2);
        }""")
        await asyncio.sleep(0.6)
        await page.hover("#pickScroll")
        await asyncio.sleep(0.5)

        # 拍整个滚动区的局部图（含右侧滚动条）
        box = await page.evaluate("""() => {
          const el = document.getElementById('pickScroll');
          const r = el.getBoundingClientRect();
          return {x: Math.max(0, Math.round(r.x)),
                  y: Math.max(0, Math.round(r.y)),
                  width: Math.round(r.width),
                  height: Math.round(r.height)};
        }""")
        print()
        print("  滚动区位置:", box)
        await page.screenshot(path=str(OUT / "scroll_area_dark.png"), clip=box)

        # 单独拍滚动条那一条（放大看）
        strip = {"x": box["x"] + box["width"] - 26, "y": box["y"],
                 "width": 26, "height": box["height"]}
        await page.screenshot(path=str(OUT / "scrollbar_strip_dark.png"), clip=strip)
        print("  已拍:", OUT / "scroll_area_dark.png")
        print("  已拍:", OUT / "scrollbar_strip_dark.png")

        # 三主题都确认一下滚动条占位
        print()
        for theme in ("light", "sepia"):
            p2 = await V.new_page(browser, theme)
            await V.goto_picks(p2, theme)
            w = await p2.evaluate(
                "() => { const e = document.getElementById('pickScroll');"
                " return e.offsetWidth - e.clientWidth; }")
            print("  [%s] 滚动条宽度 %d px %s" % (theme, w, "OK" if w > 0 else "FAIL"))
            await p2.close()

        await browser.close()
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
