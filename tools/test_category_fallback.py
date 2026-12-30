# -*- coding: utf-8 -*-
r"""
类目回退的**浏览器实测**（模拟百应的类目界面，不需要登录态）。

跑法：  .venv\Scripts\python.exe tools\test_category_fallback.py

⚠ 每个用例必须用**全新页面** —— 同一个页面反复 set_content 时
  Chromium 不会重新执行 <script>，onclick 全是空的，会让你误以为产品有 bug
  （我在这上面浪费了很久）。
"""
import asyncio
import pathlib
import sys

# 这个脚本在 tools/ 下，项目根在上一层
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

MOCK = """<!doctype html><html><head><meta charset="utf-8"><style>
body{font:14px/1.6 sans-serif;margin:0}
#row{display:flex;gap:8px;padding:12px;border-bottom:1px solid #eee}
#row .cat{padding:4px 10px;border:1px solid #ddd;border-radius:14px;cursor:pointer}
#pop{position:absolute;top:60px;left:20px;display:none}
#pop.on{display:block}
.col{position:absolute;background:#fff;border:1px solid #ddd;border-radius:8px;padding:6px 0;min-width:120px}
.col div{padding:6px 16px;cursor:pointer;white-space:nowrap}
#c1{left:20px;top:60px}
#c2{left:170px;top:60px}
#sel{padding:10px 20px;color:#c00}
#cards{padding:20px;display:flex;gap:12px;flex-wrap:wrap}
.card{width:150px;height:120px;border:1px solid #eee;border-radius:8px;padding:8px}
</style></head><body>
<div id="row">
  <span class="cat">全部</span>
  <span class="cat" id="topwear">智能家居</span>
  <span class="cat" id="topcloth">服饰内衣</span>
  <span class="cat" id="topfresh">生鲜</span>
</div>
<div id="pop">
  <div class="col" id="c1"><div>不限</div><div id="m-cloth">服装</div></div>
  <div class="col" id="c2">
    <div>儿童配饰</div><div>内衣裤袜</div><div>功能性运动服</div>
    <div>奢品服饰</div><div id="l-women">女装</div>
    <div id="l-men">男装</div><div id="l-kid">童装</div>
  </div>
</div>
<div id="sel">已筛选：<span id="seltext">（还没筛）</span></div>
<div id="cards"></div>
<script>
var pop = document.getElementById('pop');
var sel = document.getElementById('seltext');
document.getElementById('topcloth').onclick = function () {
  pop.classList.add('on');
  window.__popOpened = (window.__popOpened || 0) + 1;
};
function pick(name) {
  sel.textContent = '服饰内衣-服装-' + name;
  window.__picked = name;
  var box = document.getElementById('cards');
  box.innerHTML = '';
  for (var i = 1; i <= 5; i++) {
    var d = document.createElement('div');
    d.className = 'card';
    d.innerHTML = '<b>' + name + ' 商品' + i + '</b><br>佣金 20%<br>月销 ' + (i*100);
    box.appendChild(d);
  }
  pop.classList.remove('on');
}
document.getElementById('m-cloth').onclick = function () { window.__midClicked = 1; };
document.getElementById('l-women').onclick = function () { pick('女装'); };
document.getElementById('l-men').onclick = function () { pick('男装'); };
document.getElementById('l-kid').onclick = function () { pick('童装'); };
var others = ['儿童配饰','内衣裤袜','功能性运动服','奢品服饰'];
Array.prototype.forEach.call(document.querySelectorAll('#c2 div'), function (el, i) {
  if (others[i]) el.onclick = function () { pick(others[i]); };
});
window.__ready = 1;
</script></body></html>
"""


async def main():
    from playwright.async_api import async_playwright

    from core.buyin import BuyinClient

    async with async_playwright() as pw:
        b = await pw.chromium.launch(channel="chrome", headless=True)
        results = []

        for kw, want in (("女童秋装", "女装"), ("男士夹克", "男装"),
                         ("宝宝连体衣", "童装"), ("瑜伽裤", "功能性运动服")):
            # ★ 每个用例一个**全新页面**（同一个页面反复 set_content 时脚本不重跑）
            page = await b.new_page(viewport={"width": 1200, "height": 800})
            await page.set_content(MOCK, wait_until="load")
            try:
                await page.wait_for_function("() => window.__ready === 1", timeout=8000)
            except Exception:
                print("  ⚠ 模拟页脚本没跑起来，跳过")
                await page.close()
                continue

            logs = []

            def log(m, logs=logs):
                logs.append(str(m))

            client = BuyinClient(page, None, log)

            async def fake_cards(n=24, page=page):
                cnt = await page.locator("#cards .card").count()
                if not cnt:
                    return []
                return [{"title": "商品%d" % i, "commission_rate": 20,
                         "sales_num": i * 100, "price": 39 + i} for i in range(1, cnt + 1)]

            client._collect_cards = fake_cards

            items = await client._browse_by_category(kw)
            picked = await page.evaluate("() => window.__picked || ''")
            opened = await page.evaluate("() => window.__popOpened || 0")
            sel_text = await page.inner_text("#seltext")
            ok = (picked == want) and items
            results.append((kw, want, picked, len(items), opened, ok))

            print("=== 「%s」 期望「%s」 ===" % (kw, want))
            print("    弹窗打开次数:", opened, "| 页面上的已筛选:", sel_text)
            print("    最终选中:", picked or "(没选)")
            print("    抓到商品:", len(items))
            print("    %s" % ("✅ 通过" if ok else "❌ 失败"))
            if not ok:
                for x in logs:
                    print("      ", x)
            print()
            await page.close()

        print("=" * 50)
        print("汇总：")
        for kw, want, picked, n, opened, ok in results:
            print("  %-8s 期望%-12s 实得%-12s 商品%d  %s"
                  % (kw, want, picked or "(无)", n, "OK" if ok else "FAIL"))
        passed = sum(1 for x in results if x[5])
        print("  通过 %d/%d" % (passed, len(results)))
        await b.close()


asyncio.run(main())
