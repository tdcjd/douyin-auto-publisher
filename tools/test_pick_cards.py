# -*- coding: utf-8 -*-
"""模拟真实选品页（照用户截图的结构，class 名故意写成对不上的），
验证「文字特征法」能抓到商品，以及「点图片拿链接」能拿到链接。"""
import asyncio
import pathlib
import sys

# 这个脚本在 tools/ 下，项目根在上一层
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

MOCK = """<!doctype html><html><head><meta charset="utf-8"><style>
body{font:13px/1.5 sans-serif;margin:0;background:#f5f6f8}
.grid{display:flex;gap:14px;padding:20px;flex-wrap:wrap}
/* ⚠ class 名故意用真实页面里那种猜不到的，证明不靠 class 也能抓到 */
.xx9a{width:196px;background:#fff;border-radius:8px;padding:8px;cursor:pointer}
.xx9a img{width:100%;height:180px;object-fit:cover;border-radius:6px;background:#ddd}
.ttl{font-size:13px;color:#222;margin:6px 0 4px;height:36px;overflow:hidden}
.tagline span{display:inline-block;font-size:11px;color:#c00;background:#fff0f0;
  border-radius:3px;padding:0 4px;margin-right:4px}
.price{color:#f40;font-weight:700;font-size:15px;margin-top:5px}
.price em{font-style:normal;font-size:11px;color:#888;font-weight:400}
.comm{color:#666;font-size:12px;margin-top:3px}
.comm b{color:#f40}
.buy{float:right;background:#fe2c55;color:#fff;border:0;border-radius:4px;
  padding:3px 10px;font-size:12px;cursor:pointer}
.foot{clear:both;color:#999;font-size:11px;margin-top:6px;padding-top:6px;
  border-top:1px solid #f0f0f0}
#detail{display:none;position:fixed;right:0;top:0;width:420px;height:100%;
  background:#fff;box-shadow:-4px 0 20px rgba(0,0,0,.15);padding:16px}
#detail.on{display:block}
#detail h3{margin:0 0 10px}
#detail .link{color:#1677ff;word-break:break-all;font-size:12px}
</style></head><body>

<div class="grid" id="grid"></div>

<div id="detail">
  <h3>商品详情</h3>
  <div>预估佣金 <b>20%</b></div>
  <div class="link" id="dlink"></div>
  <button id="btnCopy" style="margin-top:12px;padding:6px 14px;background:#fe2c55;
    color:#fff;border:0;border-radius:4px;cursor:pointer">复制链接</button>
</div>

<script>
var DATA = [
  {t:'奥符曼衣服男童加绒套...', c:20, e:'9.9', p:49.9, s:'2,251',
   u:'https://buyin.jinritemai.com/dashboard/merch-picking?commodity_id=111'},
  {t:'儿童【三防加绒冲锋套装...', c:50, e:'64.4', p:128.8, s:'2,092',
   u:'https://buyin.jinritemai.com/dashboard/merch-picking?commodity_id=222'},
  {t:'男女童秋冬加绒套装2026新...', c:13, e:'12.9', p:99.9, s:'7,338',
   u:'https://buyin.jinritemai.com/dashboard/merch-picking?commodity_id=333'},
  {t:'男女童秋冬款加绒三件...', c:21, e:'27.2', p:129.9, s:'4,640',
   u:''},   // 这个故意不给链接，测「点图片去拿」
  {t:'男童春秋休闲韩版卫衣套装2...', c:15, e:'10.4', p:69.9, s:'8,571',
   u:''},
];
var grid = document.getElementById('grid');
DATA.forEach(function (d, i) {
  var card = document.createElement('div');
  card.className = 'xx9a';
  card.setAttribute('data-i', i);
  card.innerHTML =
    '<img src="https://p3-aio.ecombdimg.com/demo' + i + '.jpg">' +
    '<div class="ttl">' + (d.u
        ? '<a href="' + d.u + '" style="color:#222;text-decoration:none">' + d.t + '</a>'
        : d.t) + '</div>' +
    '<div class="tagline"><span>高结算率</span><span>流量扶持</span><span>消费券</span></div>' +
    '<div class="price">到手价 ¥' + d.p + ' <em>月销 ' + d.s + '</em></div>' +
    '<div class="comm">佣金 ' + d.c + '% <b>赚¥' + d.e + '</b>' +
      '<button class="buy">加选品车</button></div>' +
    '<div class="foot">' + (i % 2 ? '小熊熊童装供应链 77分' : 'JG原创设计童装 86分') + '</div>';
  card.addEventListener('click', function (ev) {
    if (ev.target.className === 'buy') return;
    var det = document.getElementById('detail');
    det.classList.add('on');
    document.getElementById('dlink').textContent =
      d.u || ('https://buyin.jinritemai.com/dashboard/merch-picking?commodity_id=' + (900 + i));
    document.getElementById('btnCopy').onclick = function () {
      var txt = document.getElementById('dlink').textContent;
      try { navigator.clipboard.writeText(txt); } catch (e) {}
      window.__copied = txt;
    };
  });
  grid.appendChild(card);
});
document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape') document.getElementById('detail').classList.remove('on');
});
window.__ready = 1;
</script></body></html>
"""


async def main():
    from playwright.async_api import async_playwright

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

        print("=== ① _collect_cards（先按 class 找，找不到就用文字特征）===")
        items = await client._collect_cards(10)
        print("  抓到 %d 个" % len(items))
        for x in items:
            print("    %-22s 佣金%s%% 赚¥%s 到手¥%s 月销%s 链接=%s"
                  % ((x.get("title") or "")[:20], x.get("commission_rate"),
                     x.get("commission_amount"), x.get("price"),
                     x.get("sales") or x.get("sales_num"),
                     "有" if (x.get("url") or "").startswith("http") else "无"))
        assert len(items) >= 5, "应该抓到 5 个商品"
        print("  ✅ 抓到 %d 个（class 名对不上也能抓到）" % len(items))

        print()
        print("=== ② 解析对不对 ===")
        a = items[0]
        assert a["commission_rate"] == 20.0, "佣金率：%r" % a["commission_rate"]
        assert a["commission_amount"] == 9.9, "佣金金额：%r" % a["commission_amount"]
        assert a["price"] == 49.9, "到手价：%r" % a["price"]
        assert a["sales_num"] == 2251.0, "月销：%r" % a["sales_num"]
        print("  ✅ 佣金率/佣金金额/到手价/月销 都解析对了")

        print()
        print("=== ③ 已经有链接的直接用 ===")
        has = [x for x in items if (x.get("url") or "").startswith("http")]
        print("  自带链接的:", len(has), "个")
        assert has, "前 3 个应该自带链接"

        print()
        print("=== ④ 没链接的 -> 点图片去拿 ===")
        n = await client.fill_links(items, max_items=3)
        print("  补到 %d 个链接" % n)
        after = [x for x in items if (x.get("url") or "").startswith("http")]
        print("  现在有链接的:", len(after), "个 / 共", len(items))
        for x in items:
            u = x.get("url") or ""
            print("    %-22s %s" % ((x.get("title") or "")[:20], u[:70] or "(无)"))
        assert len(after) > len(has), "应该有新的链接被补上"
        print("  ✅ 点图片拿到了链接")

        print()
        print("=== ⑤ 剪贴板里真的是那个链接吗 ===")
        copied = await page.evaluate("() => window.__copied || ''")
        print("  页面上记录的最后一次复制:", copied[:80])
        assert copied.startswith("http"), "复制按钮应该把链接写进剪贴板"
        print("  ✅ 复制的是商品链接")

        await b.close()
        print()
        print("全部通过 ✅")


asyncio.run(main())
