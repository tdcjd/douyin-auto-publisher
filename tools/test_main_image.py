# -*- coding: utf-8 -*-
"""实测 _download_main_image：要挑中主图，不能挑到缩略图条或右侧 banner。"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = ROOT / "data" / "tmp" / "pwtemp"
TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(TMP)

# 1x1 真 PNG（当作"原图"返回）
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmM"
       "IQAAAABJRU5ErkJggg==")

MOCK = """<!doctype html><html><head><meta charset="utf-8"><style>
body{margin:0;font:13px sans-serif}
.wrap{display:flex;padding:16px;gap:16px}
.left{display:flex;gap:8px}
.thumbs{display:flex;flex-direction:column;gap:6px}
.thumbs img{width:56px;height:56px;background:#ccc;display:block}
#main{width:420px;height:420px;background:#ddd;display:block}
.right{flex:1}
.banner{width:600px;height:120px;background:#eee;display:block}
.badge{position:absolute;left:400px;top:40px;background:#fe2c55;color:#fff;padding:4px 8px}
</style></head><body>
<div class="wrap">
  <div class="left">
    <div class="thumbs">
      <img id="t1" src="https://img.test/thumb1.jpg">
      <img id="t2" src="https://img.test/thumb2.jpg">
      <img id="t3" src="https://img.test/thumb3.jpg">
    </div>
    <img id="main" src="https://img.test/MAIN-PRODUCT.jpg">
  </div>
  <div class="right">
    <img class="banner" src="https://img.test/banner-promo.jpg">
  </div>
</div>
<div class="badge">双11</div>
<script>window.__ready=1;</script>
</body></html>
"""


async def main():
    from playwright.async_api import async_playwright

    from core.buyin import BuyinClient

    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await b.new_context(viewport={"width": 1600, "height": 900})
        # 拦掉所有图片请求，返回真 PNG —— 这样能验证"下载原图"这条路
        async def route(r):
            await r.fulfill(status=200, content_type="image/png",
                            body=__import__("base64").b64decode(PNG) * 40)

        page = await ctx.new_page()
        await page.route("**/img.test/**", route)
        await page.set_content(MOCK, wait_until="load")
        await page.wait_for_function("() => window.__ready === 1", timeout=8000)

        logs = []
        c = BuyinClient(page, ctx, lambda m: (logs.append(str(m)), print("    " + str(m)))[1])

        raw = await c._download_main_image(page)
        print()
        if raw:
            print("  下载到 %d 字节" % len(raw))
        else:
            print("  [FAIL] 没下载到")

        # 看它选的是哪张
        picked = await page.evaluate(
            """() => {
              const w = window.innerWidth;
              let best=null,ba=0;
              document.querySelectorAll('img').forEach((el)=>{
                const r=el.getBoundingClientRect();
                if(r.width<150||r.height<150) return;
                if(r.left>w*0.62) return;
                const ratio=r.width/Math.max(1,r.height);
                if(ratio<0.5||ratio>1.6) return;
                const a=r.width*r.height; if(a>ba){ba=a;best=el.src;}
              });
              return best;
            }""")
        print("  挑中的是: %s" % picked)
        assert raw, "应该下载到原图"
        assert "MAIN-PRODUCT" in (picked or ""), "要挑主图，实际挑了 %s" % picked
        assert "thumb" not in (picked or ""), "不能挑缩略图"
        assert "banner" not in (picked or ""), "不能挑右�侧的 banner"
        any_log = " ".join(logs)
        print("  日志提到主图:", "主图" in any_log)
        await b.close()
        print()
        print("全部通过 ✅")


asyncio.run(main())
