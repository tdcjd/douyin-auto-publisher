# -*- coding: utf-8 -*-
"""验证：点击后详情**延迟 2 秒**才弹出，程序会不会等。"""
import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

MOCK = """<!doctype html><html><head><meta charset="utf-8"><style>
body{font:13px/1.5 sans-serif;margin:0;background:#f5f6f8}
.grid{display:flex;gap:14px;padding:20px;flex-wrap:wrap}
.zz{width:220px;background:#fff;border-radius:8px;padding:8px;cursor:pointer}
.zz img{width:100%;height:200px;object-fit:cover;border-radius:6px;background:#ccd}
.ttl{font-size:13px;margin:6px 0 4px;height:36px;overflow:hidden}
.price{color:#f40;font-weight:700}
.comm{color:#666;font-size:12px;margin-top:3px}
#mask{display:none;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:50}
#mask.on{display:block}
#dlg{display:none;position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);
  width:560px;background:#fff;border-radius:12px;padding:16px;z-index:60}
#dlg.on{display:block}
#big{width:520px;height:420px;object-fit:cover;border-radius:8px;background:#dde}
#btn{margin-top:12px;padding:8px 18px;background:#fe2c55;color:#fff;border:0;
  border-radius:6px;cursor:pointer}
</style></head><body>
<div class="grid" id="grid"></div>
<div id="mask"></div>
<div id="dlg" role="dialog">
  <img id="big" src="">
  <div id="dtitle"></div>
  <div id="dlink" style="color:#1677ff;font-size:12px;word-break:break-all;margin-top:8px"></div>
  <button id="btn">复制链接</button>
</div>
<script>
var DATA = [
  {t:'奥符曼男童加绒套装', c:20, e:'9.9', p:49.9, s:'2,251', u:'https://buyin.jinritemai.com/x?commodity_id=111'},
  {t:'儿童三防冲锋套装', c:50, e:'64.4', p:128.8, s:'2,092', u:'https://buyin.jinritemai.com/x?commodity_id=222'},
  {t:'男女童秋冬加绒套装', c:13, e:'12.9', p:99.9, s:'7,338', u:'https://buyin.jinritemai.com/x?commodity_id=333'},
];
var grid = document.getElementById('grid');
DATA.forEach(function (d, i) {
  var card = document.createElement('div');
  card.className = 'zz';
  card.innerHTML =
    '<img src="https://p3-aio.ecombdimg.com/list' + i + '.jpg">' +
    '<div class="ttl">' + d.t + '</div>' +
    '<div class="price">到手价 ¥' + d.p + ' <span style="font-size:11px;color:#888">月销 ' + d.s + '</span></div>' +
    '<div class="comm">佣金 ' + d.c + '% 赚¥' + d.e + '</div>';
  card.onclick = function (ev) {
    if (ev.target.id === 'btn') return;
    var idx = i;
    // ★ 故意延迟 2 秒才弹详情 —— 模拟真实加载
    setTimeout(function () {
      document.getElementById('mask').classList.add('on');
      document.getElementById('dlg').classList.add('on');
      document.getElementById('big').src =
        'https://p3-aio.ecombdimg.com/detail' + idx + '_big.jpg';
      document.getElementById('dtitle').textContent = DATA[idx].t;
      document.getElementById('btn').onclick = function () {
        window.__copied = DATA[idx].u;
        try { navigator.clipboard.writeText(DATA[idx].u); } catch (e) {}
      };
    }, 2000);
  };
  grid.appendChild(card);
});
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') {
    document.getElementById('mask').classList.remove('on');
    document.getElementById('dlg').classList.remove('on');
  }
});
window.__ready = 1;
</script></body></html>
"""


async def main():
    from playwright.async_api import async_playwright

    from core import picks as picks_store
    from core.buyin import BuyinClient

    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        ctx = await b.new_context(viewport={"width": 1400, "height": 900},
                                  permissions=["clipboard-read", "clipboard-write"])
        page = await ctx.new_page()
        await page.set_content(MOCK, wait_until="load")
        await page.wait_for_function("() => window.__ready === 1", timeout=8000)

        logs = []

        def log(m):
            logs.append(str(m))
            print("    " + str(m))

        client = BuyinClient(page, ctx, log)
        items = await client._collect_cards(10)
        print("  抓到 %d 个商品" % len(items))
        assert len(items) >= 3, "应该抓到 3 个"

        n = await client._attach_positions(items)
        print("  贴上坐标: %d 个" % n)

        print()
        print("=== 逐个点开（详情延迟 2 秒才弹）===")
        import time as _t

        t0 = _t.time()
        ok = await client.capture_products(items, limit=3)
        el = _t.time() - t0
        print("  耗时 %.1f 秒，成功 %d 个" % (el, ok))

        got_img = [x for x in items if x.get("image_url")]
        got_url = [x for x in items if (x.get("url") or "").startswith("http")]
        print("  拿到图: %d/%d" % (len(got_img), len(items)))
        print("  拿到链接: %d/%d" % (len(got_url), len(items)))
        for x in items:
            print("    %-20s 图=%-22s 链接=%s"
                  % ((x.get("title") or "")[:18], x.get("image_url") or "(无)",
                     (x.get("url") or "(无)")[:52]))

        assert got_img, "应该至少截到图"
        assert got_url, "应该至少拿到链接"
        # 关键：应该等了（每个至少 2 秒 + 截图时间）
        assert el > 5, "耗时 %.1f 秒太短，说明没等详情（详情要 2 秒才弹）" % el
        print()
        print("  耗时 %.1f 秒 > 5 秒 -> 说明真的等了详情 ✅" % el)
        assert len(got_url) >= 3, "3 个都该拿到链接"

        # 检查是不是截的"详情大图"而不是列表卡片
        first = got_img[0]["image_url"]
        f = picks_store.IMG_DIR / first
        print("  抽查 %s: %d 字节" % (f.name, f.stat().st_size))
        assert f.stat().st_size > 1000, "图太小，可能是空白"

        await b.close()

        # 清理
        for x in items:
            nm = x.get("image_url") or ""
            if nm.endswith(".png"):
                try:
                    (picks_store.IMG_DIR / nm).unlink()
                except Exception:
                    pass
        print()
        print("全部通过 ✅（已清理测试图）")


asyncio.run(main())
