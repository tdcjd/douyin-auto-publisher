# -*- coding: utf-8 -*-
"""第 4 项：逐主题检查对比度，找出"看不清"的元素

对 6 套主题 × 6 个页面，遍历可见文字元素，算 前景/背景 对比度，
把 < 3.0 的（看图困难）按选择器归类输出。
"""
import asyncio
import os
import sys

sys.path.insert(0, ".")
for k in ("TMPDIR", "TMP", "TEMP"):
    os.environ[k] = os.path.join(os.getcwd(), "data", "tmp")

from playwright.async_api import async_playwright

THEMES = ["dark", "light", "sepia", "midnight", "forest", "sakura"]
VIEWS = ["chat", "accounts", "pickcart", "reviews", "qianchuan", "settings"]

JS = r"""
() => {
  const lum = (c) => {
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const p = m[1].split(',').map(Number);
    const a = p.length > 3 ? p[3] : 1;
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return {L: 0.2126 * f(p[0]) + 0.7152 * f(p[1]) + 0.0722 * f(p[2]), a: a};
  };
  const bgOf = (el) => {
    let n = el;
    while (n && n !== document.documentElement) {
      const st = getComputedStyle(n);
      if (st.backgroundColor && !/rgba\(0, 0, 0, 0\)|transparent/.test(st.backgroundColor)) {
        const b = lum(st.backgroundColor);
        if (b && b.a > 0.5) return b.L;
      }
      n = n.parentElement;
    }
    const b = getComputedStyle(document.body).backgroundColor;
    const v = lum(b);
    return v ? v.L : 0;
  };
  const out = [];
  const seen = new Set();
  document.querySelectorAll('body *').forEach((el) => {
    if (!el.childNodes.length) return;
    const direct = [...el.childNodes].some(
      (n) => n.nodeType === 3 && n.textContent.trim().length > 1);
    if (!direct) return;
    const r = el.getBoundingClientRect();
    if (r.width < 6 || r.height < 6) return;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none') return;
    if (parseFloat(st.opacity || '1') < 0.3) return;
    const fg = lum(st.color);
    if (!fg) return;
    const bg = bgOf(el);
    const L1 = Math.max(fg.L, bg), L2 = Math.min(fg.L, bg);
    const ratio = (L1 + 0.05) / (L2 + 0.05);
    if (ratio < 3.0) {
      const cls = (el.className && String(el.className).split(' ')[0]) || el.tagName.toLowerCase();
      const key = cls + '|' + Math.round(ratio * 10);
      if (seen.has(key)) return;
      seen.add(key);
      out.push({cls: cls.slice(0, 42), ratio: Math.round(ratio * 100) / 100,
                color: st.color, sample: (el.innerText || '').trim().slice(0, 18)});
    }
  });
  return out.sort((a, b) => a.ratio - b.ratio).slice(0, 14);
}
"""


async def main():
    with open("data/tmp/contrast.txt", "w", encoding="utf-8") as f:
        def w(m):
            f.write(str(m) + "\n")

        async with async_playwright() as pw:
            br = await pw.chromium.launch(headless=True)
            pg = await br.new_page(viewport={"width": 1500, "height": 1000})
            await pg.goto("http://127.0.0.1:5000/", wait_until="domcontentloaded", timeout=45000)
            await asyncio.sleep(4)
            for th in THEMES:
                await pg.evaluate("(t) => { document.documentElement.setAttribute('data-theme', t === 'dark' ? '' : t); }", th)
                await asyncio.sleep(1.2)
                for v in VIEWS:
                    try:
                        await pg.evaluate("(v) => window.switchView(v)", v)
                    except Exception:
                        continue
                    await asyncio.sleep(1.6)
                    try:
                        bad = await pg.evaluate(JS)
                    except Exception as exc:
                        w("%s/%s 取数失败 %s" % (th, v, exc))
                        continue
                    if bad:
                        w("%-9s %-10s %d 处对比度低：" % (th, v, len(bad)))
                        for b in bad[:6]:
                            w("      %-34s ratio=%-5s color=%-20s 「%s」"
                              % (b["cls"], b["ratio"], b["color"], b["sample"]))
            await br.close()


asyncio.run(main())
print(open("data/tmp/contrast.txt", encoding="utf-8").read())
