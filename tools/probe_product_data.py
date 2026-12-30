# -*- coding: utf-8 -*-
"""
探页面：打开一个真实商品决策页，把"教程要看的数据"在页面上到底以什么形式存在摸清楚。

只探测、不改任何代码。
"""
import asyncio
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = ROOT / "data" / "tmp" / "pwtemp"
TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = os.environ["TMP"] = os.environ["TMPDIR"] = str(TMP)

URL = ("https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting"
       "?commodity_id=3838806570037281072&commodity_location=1&id=3838806570037281")

DUMP_JS = r"""
() => {
  const out = {url: location.href, title: document.title};

  // ① 页面上的全部文字（用来找"已售/带货人数/好评率"这些）
  const body = document.body ? (document.body.innerText || '') : '';
  out.textLen = body.length;
  out.textSnips = [];
  const keys = ['已售', '销量', '带货人数', '好评率', '佣金', '到手价',
                '浏览量', '出单', '转化率', '下单', '带货数据', '总销量'];
  keys.forEach((k) => {
    const i = body.indexOf(k);
    if (i >= 0) out.textSnips.push(k + ' -> ' + body.slice(i, i + 60).replace(/\s+/g, ' '));
  });

  // ② canvas / svg（曲线图很可能是这两种之一）
  out.canvas = [...document.querySelectorAll('canvas')].map((c) => {
    const r = c.getBoundingClientRect();
    return {w: Math.round(r.width), h: Math.round(r.height),
            cls: (c.className || '').toString().slice(0, 60)};
  });
  out.svg = [...document.querySelectorAll('svg')].slice(0, 12).map((s) => {
    const r = s.getBoundingClientRect();
    return {w: Math.round(r.width), h: Math.round(r.height),
            cls: (s.getAttribute('class') || '').slice(0, 60),
            paths: s.querySelectorAll('path, polyline').length};
  });

  // ③ echarts / 图表容器（百应可能用图表库）
  out.chartish = [...document.querySelectorAll(
      '[class*="chart" i],[class*="_chart"],[id*="chart" i],[class*="echart" i]'
    )].slice(0, 12).map((e) => {
      const r = e.getBoundingClientRect();
      return {tag: e.tagName, cls: (e.className || '').toString().slice(0, 70),
              w: Math.round(r.width), h: Math.round(r.height)};
    });

  // ④ 页面里的日期文本（曲线图的横轴通常是一串日期）
  const ds = body.match(/\d{2}-\d{2}|\d{1,2}\/\d{1,2}|\d{4}-\d{2}-\d{2}/g) || [];
  out.dateLike = [...new Set(ds)].slice(0, 12);

  // ⑤ 表格类数字块（带货数据那几个格子）
  out.numberCells = [];
  document.querySelectorAll('div,span,li').forEach((el) => {
    if (el.querySelector('div,span,li')) return;
    const t = (el.innerText || '').trim();
    if (!t || t.length > 24) return;
    if (!/^[\d,.]+[万亿%+%~]*$/.test(t)) return;
    const r = el.getBoundingClientRect();
    if (r.width < 10 || r.height < 8) return;
    if (out.numberCells.length < 40) {
      out.numberCells.push({t: t, x: Math.round(r.left), y: Math.round(r.top)});
    }
  });

  return out;
}
"""


async def main():
    from core import browser as bm
    from core import store

    accs = store.list_accounts() or []
    print("  账号:", [(a.get("id"), a.get("role"), a.get("display_name")) for a in accs][:6])
    pick = None
    for a in accs:
        if (a.get("role") or "") == "buyin":
            pick = a
            break
    if pick is None and accs:
        pick = accs[0]
    if pick is None:
        print("  [X] 没有账号，探不了")
        return
    print("  用账号:", pick.get("id"), pick.get("display_name"))

    mgr = bm.BrowserManager()
    ctx, page = await mgr.open_context(pick["id"])
    print("  浏览器打开了")
    try:
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(8)

        for round_no in (1, 2):
            print()
            print("=== 第 %d 轮探测 ===" % round_no)
            try:
                info = await page.evaluate(DUMP_JS)
            except Exception as exc:
                print("  探测失败:", str(exc)[:200])
                return

            print("  地址:", (info.get("url") or "")[:110])
            print("  标题:", (info.get("title") or "")[:70])
            print("  页面文字长度:", info.get("textLen"))
            print()
            print("  --- 关键字段命中 ---")
            for s in (info.get("textSnips") or []):
                print("   ", s[:100])
            print()
            print("  --- canvas（曲线图？）---")
            for c in (info.get("canvas") or []):
                print("   ", c)
            print("  --- svg ---")
            for s in (info.get("svg") or [])[:8]:
                print("   ", s)
            print("  --- 图表容器 ---")
            for c in (info.get("chartish") or []):
                print("   ", c)
            print("  --- 日期文本 ---")
            print("   ", (info.get("dateLike") or [])[:12])
            print("  --- 数字块（前 20）---")
            for n in (info.get("numberCells") or [])[:20]:
                print("   ", n)

            if round_no == 1:
                # 第二轮：点一下"带货数据"标签再探一次（数据可能在另一个 tab 里）
                try:
                    tab = page.locator('text=带货数据').first
                    if await tab.count():
                        await tab.click(timeout=4000)
                        print()
                        print("  （点了一下「带货数据」标签，等 4 秒再探）")
                        await asyncio.sleep(4)
                except Exception as exc:
                    print("  点标签失败:", str(exc)[:100])

        # 存一份完整 HTML 备查
        try:
            out = ROOT / "data" / "tmp" / "probe_product.html"
            out.write_text(await page.content(), encoding="utf-8")
            print()
            print("  完整 HTML 已存:", out)
        except Exception:
            pass
    finally:
        try:
            await mgr.close_context(pick["id"])
        except Exception:
            pass


asyncio.run(main())
