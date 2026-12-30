# -*- coding: utf-8 -*-
"""
删除按钮（批次胶囊上的小 ✕）三主题对比度自检。

⚠ 两个必须注意的点（之前在这两个坑上误报过）：
  ① 背景色是半透明的（var(--soft) 之类），**必须逐层 alpha 合成**，
     不能把 rgba(...) 直接当背景色，否则会算出 1.2 这种假失败。
  ② 量文字要用对属性：普通元素是 innerText，<input> 是 .value。
     这里量的是 ✕（span），用 innerText 没问题。
"""
import asyncio
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = ROOT / "data" / "tmp" / "pwtemp"
_TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(_TMP)
os.environ["TMP"] = str(_TMP)
os.environ["TMPDIR"] = str(_TMP)

PASS, FAIL = [], []


def ok(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print("  %s %s%s" % ("[OK]  " if cond else "[FAIL]", name,
                         ("  " + str(extra)) if extra else ""))


# 在页面里跑的：逐层合成背景 + 算对比度
JS = r"""
() => {
  const parse = (c) => {
    const m = String(c).match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map((x) => parseFloat(x.trim()));
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
  };
  const over = (fg, bg) => ({
    r: fg.r * fg.a + bg.r * (1 - fg.a),
    g: fg.g * fg.a + bg.g * (1 - fg.a),
    b: fg.b * fg.a + bg.b * (1 - fg.a),
    a: 1,
  });
  // 从元素往上逐层合成，得到"真实背景色"
  const bgOf = (el) => {
    let stack = [];
    let n = el;
    while (n && n !== document.documentElement.parentNode) {
      const c = parse(getComputedStyle(n).backgroundColor);
      if (c && c.a > 0) stack.push(c);
      n = n.parentElement;
    }
    stack.push({r: 255, g: 255, b: 255, a: 1});   // 兜底
    let base = stack[stack.length - 1];
    for (let i = stack.length - 2; i >= 0; i--) base = over(stack[i], base);
    return base;
  };
  const lum = (c) => {
    const f = (v) => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
  };
  const ratio = (a, b) => {
    const l1 = lum(a), l2 = lum(b);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };
  const out = [];
  document.querySelectorAll('#pickSets .pick-set-x').forEach((el, i) => {
    const st = getComputedStyle(el);
    const fg = parse(st.color);
    const bg = bgOf(el);
    // 文字大小：小于 18.66px 粗体 / 24px 普通 都算"正文"，要求 4.5
    const size = parseFloat(st.fontSize);
    const bold = (parseInt(st.fontWeight, 10) || 400) >= 700;
    const large = size >= 24 || (bold && size >= 18.66);
    out.push({
      idx: i,
      text: (el.innerText || '').trim(),
      fg: st.color, bg: 'rgb(' + Math.round(bg.r) + ',' + Math.round(bg.g) + ','
          + Math.round(bg.b) + ')',
      size: size, bold: bold, large: large,
      ratio: Math.round(ratio(fg, bg) * 100) / 100,
      need: large ? 3.0 : 4.5,
      selected: !!(el.closest('.pick-set') || {}).className
                && el.closest('.pick-set').className.indexOf('on') >= 0,
    });
  });
  return out;
}
"""


async def main():
    from playwright.async_api import async_playwright

    # 先确认服务在（要拿真实的 /api/picks 数据；没有批次就没有 ✕ 可量）
    import json
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:5000/api/picks", timeout=8) as r:
            d = json.loads(r.read().decode())
    except Exception as exc:
        print("  服务没起或拿不到 /api/picks：%s" % exc)
        return 1
    print("  后端现有 %d 个批次" % len(d.get("sets") or []))

    async with async_playwright() as pw:
        # ★ 有头模式：headless 用的滚动条/渲染跟真实浏览器不一样，
        #   之前就在这上面吃过亏（量出来的宽度不代表用户看到的）
        b = await pw.chromium.launch(channel="chrome", headless=False)
        ctx = await b.new_context(viewport={"width": 1440, "height": 1000})
        page = await ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        await page.goto("http://127.0.0.1:5000/", wait_until="domcontentloaded")
        await asyncio.sleep(3)
        await page.click('[data-view="picks"]')
        await asyncio.sleep(1.5)

        # 造几条批次出来（用假数据路由，免得动真实数据）
        sets = [
            {"id": "A_1", "prompt": "童装", "count": 24, "source": "manual",
             "sort_by": "", "created_at": "2026-10-15 10:43:48", "account": "百应A"},
            {"id": "B_2", "prompt": "女童秋装", "count": 20, "source": "manual",
             "sort_by": "sales", "created_at": "2026-10-15 09:00:00", "account": "百应A"},
        ]

        async def rp(route):
            await route.fulfill(status=200, content_type="application/json",
                                body=json.dumps({"ok": True, "sets": sets,
                                                 "set": dict(sets[0], items=[]),
                                                 "accounts": [], "schedule": {}}))

        await page.route("**/api/picks", rp)
        await page.evaluate("() => window.PICKS && window.PICKS.reload()")
        await asyncio.sleep(1.5)

        n = await page.locator("#pickSets .pick-set-x").count()
        ok("页面上有 ✕ 可以量", n > 0, "n=%d" % n)

        print()
        print("  %-8s %-9s %-22s %-22s %-7s %s"
              % ("主题", "选中的", "前景色", "合成后的背景", "对比度", "需要"))
        print("  " + "-" * 82)
        worst = 99.0
        bad = []
        for theme in ("dark", "light", "sepia"):
            await page.evaluate(
                "(t) => document.documentElement.setAttribute('data-theme', t)", theme)
            await asyncio.sleep(0.6)
            rows = await page.evaluate(JS)
            for r in rows:
                mark = "OK" if r["ratio"] >= r["need"] else "不达标"
                if r["ratio"] < r["need"]:
                    bad.append("%s/%s=%.2f" % (theme, r["text"], r["ratio"]))
                worst = min(worst, r["ratio"])
                print("  %-8s %-9s %-22s %-22s %-7.2f %.1f  %s"
                      % (theme, "是" if r["selected"] else "否", r["fg"], r["bg"],
                         r["ratio"], r["need"], mark))
        ok("三主题下 ✕ 的对比度全部达标", not bad, bad or "worst=%.2f" % worst)

        # ---- 验证自检本身有效：故意塞一个低对比度的 ✕ ----
        print()
        print("  验证自检本身有效（故意塞低对比度）…")
        await page.evaluate("""() => {
          const st = document.createElement('style');
          st.id = '__bad';
          st.textContent = '#pickSets .pick-set-x { color: #dbe4ef !important;'
                         + ' background: #ffffff !important; }';
          document.head.appendChild(st);
          // 让它的父级也是白底，确保合成出来就是白的
          document.querySelectorAll('#pickSets .pick-set').forEach((p) => {
            p.style.background = '#ffffff';
          });
        }""")
        await asyncio.sleep(0.6)
        rows = await page.evaluate(JS)
        caught = [r for r in rows if r["ratio"] < r["need"]]
        ok("自检能抓到故意塞的低对比度", bool(caught),
           [round(r["ratio"], 2) for r in rows])
        await page.evaluate(
            "() => { const e = document.getElementById('__bad'); if (e) e.remove(); }")
        await page.screenshot(path=str(ROOT / "data" / "tmp" / "picks_del"
                                       / "contrast_check.png"))

        ok("整页 0 个 JS 报错", not errs, errs[:3])
        await b.close()

    print()
    print("=" * 68)
    print("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  -", f)
    print("=" * 68)
    return 1 if FAIL else 0


sys.exit(asyncio.run(main()))
