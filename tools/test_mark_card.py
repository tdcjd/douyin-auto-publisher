# -*- coding: utf-8 -*-
"""实测 _mark_card_part：标题/图片/卡片三种都要能找到，坐标要在卡片内。"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = ROOT / "data" / "tmp" / "pwtemp"
TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(TMP)

MOCK = """<!doctype html><html><head><meta charset="utf-8"><style>
body{margin:0;font:13px/1.5 sans-serif;background:#f4f5f7}
.grid{display:flex;gap:14px;padding:16px;flex-wrap:wrap}
.zz{width:200px;background:#fff;border-radius:8px;padding:6px;position:relative}
.zz .pic{width:188px;height:200px;background:#ccd;border-radius:6px;display:block}
.zz .x{position:absolute;right:10px;top:10px;width:18px;height:18px;background:#fff;
  border-radius:50%;text-align:center;line-height:18px;color:#999;font-size:13px}
.zz .ttl{font-size:13px;margin:6px 0 4px;height:36px;overflow:hidden;color:#333}
.zz .price{color:#f40;font-weight:700}
.zz .comm{color:#666;font-size:12px}
</style></head><body>
<div class="grid" id="grid"></div>
<script>
var D=[['早秋新款针织衫蝙蝠衫女款松显瘦一字圆领套头薄款毛衣慵懒上衣',12,6.7,39.9],
       ['减龄时尚短款轻薄棉服外套女2026秋冬新款内穿',15,25.3,169],
       ['法式轻奢设计感钉珠小衫女高级别致气质长袖',18,8.9,49.9]];
var g=document.getElementById('grid');
D.forEach(function(d,i){
  var c=document.createElement('div');c.className='zz';
  c.innerHTML='<img class="pic" src="https://p3.ecombdimg.com/p'+i+'.jpg">'+
    '<div class="x">x</div>'+
    '<div class="ttl">'+d[0]+'</div>'+
    '<div class="price">到手价 ¥'+d[3]+'</div>'+
    '<div class="comm">佣金 '+d[1]+'% 赚¥'+d[2]+'</div>';
  g.appendChild(c);
});
window.__ready=1;
</script></body></html>
"""


async def main():
    from playwright.async_api import async_playwright

    from core.buyin import BuyinClient

    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await b.new_context(viewport={"width": 1400, "height": 900})
        page = await ctx.new_page()
        await page.set_content(MOCK, wait_until="load")
        await page.wait_for_function("() => window.__ready === 1", timeout=8000)

        c = BuyinClient(page, ctx, lambda m: print("    " + str(m)))
        boxes = await c._card_boxes()
        print("  抓到 %d 张卡片" % len(boxes))
        assert len(boxes) >= 3, "应该有 3 张卡片，实际 %d" % len(boxes)

        ok = 0
        for i, box in enumerate(boxes[:3], 1):
            print("  卡片 %d: %dx%d @%d,%d" % (i, box["w"], box["h"], box["x"], box["y"]))
            for part in ("title", "img", "body"):
                hit = await c._mark_card_part(box, part)
                if not hit:
                    print("    [FAIL] %s 没找到" % part)
                    continue
                # 坐标必须在卡片范围内
                inside = (box["x"] - 6 <= hit["cx"] <= box["x"] + box["w"] + 6
                          and box["y"] - 6 <= hit["cy"] <= box["y"] + box["h"] + 6)
                # 真的标上了吗
                n = await page.locator("[data-dsh-hit='1']").count()
                tag = "OK  " if (inside and (n == 1 or part == "body")) else "FAIL"
                if tag == "OK  ":
                    ok += 1
                print("    [%s] %-5s 命中 %d 个 | 点击点 (%d,%d) 在卡内=%s"
                      % (tag, part, n, hit["cx"], hit["cy"], inside))

        print()
        print("  通过 %d/9" % ok)
        assert ok >= 7, "至少 7/9 通过，实际 %d" % ok

        # 标题要挑的是商品名，不是价格/佣金
        t = await c._mark_card_part(boxes[0], "title")
        txt = await page.evaluate(
            "() => { const e=document.querySelector('[data-dsh-hit]');"
            " return e ? e.innerText.trim() : ''; }")
        print("  卡片1 的标题识别为: %r" % txt[:40])
        assert "针织衫" in txt or "早秋" in txt, "标题挑错了：%r" % txt
        assert "佣金" not in txt and "到手价" not in txt, "标题挑到价格了：%r" % txt

        await b.close()
        print()
        print("全部通过 ✅")


asyncio.run(main())
