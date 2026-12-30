# -*- coding: utf-8 -*-
"""实测：元素级截图的尺寸必须正好等于那张 img 元素本身。"""
import asyncio
import os
import pathlib
import struct
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
T = ROOT / "data" / "tmp" / "pwtemp"
T.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(T)

MOCK = """<!doctype html><html><head><meta charset="utf-8"><style>
body{margin:0;font:13px sans-serif}
.grid{display:flex;gap:20px;padding:20px}
.zz{width:220px;background:#fff;border:1px solid #ddd;padding:8px}
.zz img{display:block;background:#8ab}
.zz .t{font-size:12px;margin-top:6px}
</style></head><body>
<div class="grid" id="g"></div>
<script>
var SIZES=[[180,200],[200,260],[160,180],[210,240]];
var g=document.getElementById('g');
SIZES.forEach(function(s,i){
  var d=document.createElement('div');d.className='zz';
  d.innerHTML='<img style="width:'+s[0]+'px;height:'+s[1]+'px" '+
    'src="https://blocked.test/c'+i+'.jpg">'+
    '<div class="t">商品标题'+i+'</div><div>佣金 '+(10+i)+'% 赚¥1</div>';
  g.appendChild(d);
});
window.__ready=1;
</script></body></html>
"""


def png_size(b):
    """从 PNG 头读尺寸。"""
    if not b or b[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", b[16:24])
    return w, h


async def main():
    from playwright.async_api import async_playwright

    from core.buyin import BuyinClient

    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await b.new_context(viewport={"width": 1600, "height": 900})
        page = await ctx.new_page()
        await page.route("**/blocked.test/**", lambda r: r.abort())   # 逼它走截图
        await page.set_content(MOCK, wait_until="load")
        await page.wait_for_function("() => window.__ready === 1")

        logs = []
        c = BuyinClient(page, ctx, lambda m: (logs.append(str(m)), print("    " + str(m)))[1])
        boxes = await c._card_boxes()
        print("  卡片数: %d" % len(boxes))
        assert len(boxes) >= 4, "应有 4 张卡片"

        # 元素真实尺寸（按出现顺序）
        real = await page.evaluate(
            """() => [...document.querySelectorAll('.zz img')].map(
                 (e) => [Math.round(e.getBoundingClientRect().width),
                         Math.round(e.getBoundingClientRect().height)])""")
        print("  元素真实尺寸: %s" % real)

        ok = 0
        for i, box in enumerate(boxes[:4]):
            raw = await c._shot_card_image(box, page=page)
            got = png_size(raw) if raw else None
            want = tuple(real[i]) if i < len(real) else None
            # 允许 2 像素误差（小数舍入）
            good = (got and want and abs(got[0] - want[0]) <= 2
                    and abs(got[1] - want[1]) <= 2)
            print("  卡片%d 截出来=%s  元素真实=%s  %s"
                  % (i + 1, got, want, "OK" if good else "FAIL"))
            if good:
                ok += 1
        print()
        print("  尺寸吻合 %d/4" % ok)
        assert ok == 4, "四张都要吻合，实际 %d" % ok
        await b.close()
        print()
        print("全部通过 ✅（截的就是那张图本身，不多不少）")


asyncio.run(main())
